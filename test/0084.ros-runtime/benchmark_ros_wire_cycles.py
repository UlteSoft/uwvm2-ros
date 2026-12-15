"""Compare the same robot-state Wasm on a single Intel hybrid core.

Run under taskset, once per core and repetition. The samples inside a guest
use its thread CPU clock. The perf counters include VM startup and compilation.
Use benchmark_ros_memories.py for the separate Wasmtime kernel comparison.
"""

import argparse
import csv
import json
import os
import statistics
import struct
import subprocess
from pathlib import Path

import benchmark_ros_memories as workload

EVENTS = ("cycles", "instructions", "ref-cycles")
BATCHES = 9


def perf_counts(cmd, log, pmu):
    events = ",".join(event + ":u" for event in EVENTS)
    output = subprocess.check_output(
        ["perf", "stat", "-x,", "-e", events, "-o", log, "--", *cmd],
        env=dict(os.environ, LC_ALL="C"),
        timeout=180,
    )
    counters = {}
    for row in csv.reader(log.read_text().splitlines()):
        if len(row) < 5 or not row[2].startswith(f"cpu_{pmu}/"):
            continue
        event = row[2].split("/")[1]
        if event in counters or float(row[4]) < 99.0:
            raise ValueError(f"duplicate or multiplexed PMU event in {log}")
        counters[event] = int(row[0])
    if set(counters) != set(EVENTS) or min(counters.values()) <= 0:
        raise ValueError(f"missing PMU counts in {log}")
    return output, counters


def sample(binary, guest, log, pmu, count):
    cmd = workload.run_command(binary, guest, thread_clock=True)
    output, counters = perf_counts(cmd, log, pmu)
    batches = struct.unpack(f"<{BATCHES}Q", output)
    if not min(batches):
        raise ValueError("missing thread clock measurement")
    return {
        **counters,
        "samples_ns": batches,
        "thread_ns": statistics.median(batches) / count,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vm", action="append", required=True, metavar="NAME=PATH")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--frame", type=Path, required=True, help="encoded WRJ1 frame for the full case"
    )
    parser.add_argument("--pmu", choices=("core", "atom"), required=True)
    parser.add_argument(
        "--only",
        action="append",
        metavar="CASE",
        help="select an exact case name, repeatable",
    )
    parser.add_argument(
        "--rotate", type=int, default=0, help="rotate order between repetitions"
    )
    args = parser.parse_args()
    workload.verify_gate()
    affinity = os.sched_getaffinity(0)
    if len(affinity) != 1:
        parser.error("pin this process to one CPU with taskset")
    output = args.output.resolve()
    if not output.is_relative_to(Path(__file__).resolve().parents[2] / ".tmp"):
        parser.error("choose a new output directory under the project's .tmp")
    binaries = {}
    for entry in args.vm:
        name, sep, filename = entry.partition("=")
        if not sep or not filename or not name or name in binaries:
            parser.error("each VM requires a distinct name and a file")
        binaries[name] = Path(filename).resolve(strict=True)
    if len(binaries) < 2:
        parser.error("supply at least two VMs")
    order = list(binaries)
    first = args.rotate % len(order)
    order = order[first:] + order[:first]
    order += order[::-1]
    hashes = {name: workload.sha(path) for name, path in binaries.items()}
    empty = workload.MAGIC.to_bytes(8, "little") + bytes(16)
    frames = {"full": args.frame.read_bytes(), "short": empty}
    selected = set(args.only or [])
    if selected:
        cases = {
            f"{s}-wire{i}-{m}" for s in frames for i in (0, 1) for m in workload.CASES
        }
        if selected - cases:
            parser.error(f"unknown cases {sorted(selected - cases)}")
    output.mkdir(parents=True)
    for label, frame in frames.items():
        for index in (1, 0):
            for layout, memory in workload.CASES.items():
                case = f"{label}-wire{index}-{layout}"
                if selected and case not in selected:
                    continue
                guest = output / (case + ".wasm")
                count = workload.build(
                    guest, memory, index, "wire", BATCHES, 6, frame, thread_clock=True
                )
                results = {name: [] for name in binaries}
                for i, name in enumerate(order):
                    log = output / f"{case}-{i}.stat"
                    results[name].append(
                        sample(binaries[name], guest, log, args.pmu, count)
                    )
                row = {
                    "name": case,
                    "cpu": next(iter(affinity)),
                    "pmu": args.pmu,
                    "wasm": workload.sha(guest),
                    "vm": hashes,
                    "order": order,
                    "ops": count,
                    "frame": len(frame),
                    "results": results,
                }
                print(json.dumps(row), flush=True)
    if hashes != {name: workload.sha(path) for name, path in binaries.items()}:
        raise RuntimeError("VM binary changed during measurement")


if __name__ == "__main__":
    main()
