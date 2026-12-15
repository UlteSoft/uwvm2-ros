#!/usr/bin/env python3
"""Measure locked instructions per iteration on one pinned Intel P-core.

Run with taskset -c CPU. This complements benchmark_ros_memories.py, which
measures paired latency. Require an available lock-load event. Do not treat an
unsupported or multiplexed event as zero. Perf spans the entire user process.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import statistics
import struct
import subprocess

from benchmark_ros_memories import CASES, build, run_command, sha, verify_gate


def measure(vm, path, count, pmu, batches, log):
    events = ["mem_inst_retired.lock_loads", "cycles", "instructions"]
    names = {f"{pmu}/{name}/u": name for name in events}
    result = subprocess.run(["perf", "stat", "-x,", "-e", ",".join(names), "-o", log, "--",
                             *run_command(vm, path, thread_clock=True)], check=True,
                            capture_output=True, timeout=180, env={**os.environ, "LC_ALL": "C"})
    times = struct.unpack(f"<{batches}Q", result.stdout)
    counters = {}
    for row in csv.reader(log.read_text().splitlines()):
        if len(row) >= 5 and row[2] in names:
            if float(row[4]) < 99.9 or row[2] in counters:
                raise RuntimeError(f"unusable event {row[2]} in {log}")
            counters[row[2]] = int(row[0])
    if counters.keys() != names.keys() or min(times) == 0:
        raise RuntimeError(f"incomplete measurement in {log}")
    return dict(sha256=sha(path), operations=count * (batches + 1),
                thread_ns=statistics.median(times) / count,
                counters={names[k]: n for k, n in counters.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("before", "runtime", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--pmu", default="cpu_core", choices=("cpu_core", "cpu"))
    args = parser.parse_args()
    verify_gate()
    affinity = os.sched_getaffinity(0)
    if len(affinity) != 1:
        parser.error("pin this process to one CPU using taskset")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    engines = {"before": args.before.resolve(), "after": args.runtime.resolve()}
    hashes = {k: sha(vm) for k, vm in engines.items()}
    batches = 9
    results = []
    for width in (32, 64):
        for kind, suffix in (("mixed", ""), ("kernel", "-mte"), ("mixed", "-mte")):
            memory = f"{width}-shared{suffix}"
            name = kind + "1-" + memory
            samples = {k: [] for k in engines}
            for passes in (32, 256):
                path = out / f"{name}-{passes}.wasm"
                count = build(path, CASES[memory], True, kind, batches, 1, b"", passes, thread_clock=True)
                # One warm-up and all measured batches execute the same code.
                for k in (("before", "after") if passes == 32 else ("after", "before")):
                    log = out / f"{name}-{k}-{passes}.stat"
                    samples[k].append(measure(engines[k], path, count, args.pmu, batches, log))
                if samples["before"][-1]["sha256"] != samples["after"][-1]["sha256"]:
                    raise RuntimeError("guest changed between runs")
            slope = {}
            for k, (short, long) in samples.items():
                delta = long["operations"] - short["operations"]
                # Keep signed noise around zero. Startup work is not identical.
                slope[k] = {event: (n - short["counters"][event]) / delta
                            for event, n in long["counters"].items()}
            results.append(dict(case=name, per_iteration=slope, samples=samples))
            print(name, *(slope[k]["mem_inst_retired.lock_loads"] for k in engines), flush=True)
    if hashes != {k: sha(vm) for k, vm in engines.items()}:
        raise RuntimeError("VM changed during measurement")
    summary = dict(cpu=next(iter(affinity)), pmu=args.pmu, engines=hashes, cases=results)
    (out / "results.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
