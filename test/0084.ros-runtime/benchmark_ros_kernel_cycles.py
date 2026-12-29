"""Measure the incremental CPU cost of verified Wasm memory operations.

Use taskset on one Intel hybrid CPU. For each engine run two sweep counts,
then reverse both orders. The difference estimates incremental cost independently
of most fixed process startup and compilation costs. It includes one
untimed warm-up batch per process. Cross-runtime runs use monotonic time.
"""

import argparse
import json
import os
from pathlib import Path
import statistics
import struct

import benchmark_ros_memories as workload
from benchmark_ros_wire_cycles import BATCHES, EVENTS, perf_counts


def kernel_cases():
    for layout, memory in workload.CASES.items():
        for kind in ("kernel", "mixed", "atomic32", "atomic64", "rmw32", "rmw64"):
            if kind.startswith(("atomic", "rmw")) and not memory.shared:
                continue
            for index in (0, 1):
                if kind != "mixed" or index:
                    yield f"{kind}{index}-{layout}", (memory, index, kind)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("runtime", "before", "wasmtime", "output"):
        parser.add_argument("--" + arg, type=Path, required=arg in ("runtime", "output"))
    parser.add_argument("--pmu", choices=("core", "atom"), required=True)
    parser.add_argument("--passes", type=int, nargs=2, default=(256, 2048), metavar=("LOW", "HIGH"))
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--only", required=True, nargs="+", metavar="CASE")
    args = parser.parse_args()
    workload.verify_gate()
    affinity = os.sched_getaffinity(0)
    if len(affinity) != 1:
        parser.error("pin this process to one CPU with taskset")
    low, high = args.passes
    if not 0 < low < high or args.rounds <= 0:
        parser.error("use positive rounds and strictly increasing positive sweep counts")
    cases = dict(kernel_cases())
    if len(set(args.only)) != len(args.only) or not cases.keys() >= set(args.only):
        parser.error("specify distinct kernel names from benchmark_ros_memories.py")
    output = args.output.resolve()
    if not output.is_relative_to(Path(__file__).resolve().parents[2] / ".tmp"):
        parser.error("choose a new output directory under the project's .tmp")
    output.mkdir(parents=True)
    for case in args.only:
        memory, index, kind = cases[case]
        binaries = {"vm": args.runtime}
        if args.before:
            binaries["before"] = args.before
        if args.wasmtime and not memory.ignored:
            binaries["wasmtime"] = args.wasmtime
        thread = "wasmtime" not in binaries
        hashes = {k: workload.sha(v) for k, v in binaries.items()}
        guests, ops = {}, {}
        for n in (low, high):
            guests[n] = output / f"{case}-{n}.wasm"
            ops[n] = workload.build(guests[n], memory, index, kind, BATCHES, 1, b"",
                                    passes=n, thread_clock=thread)
        # Each guest performs one warm-up and BATCHES measured calls. The same
        # verification loops run after every batch, independent of sweep count.
        delta = (ops[high] - ops[low]) * (BATCHES + 1)
        order = [(key, n) for key in binaries for n in (low, high)]
        results = []
        for r in range(args.rounds):
            samples = {key: {low: [], high: []} for key in binaries}
            for i, (key, n) in enumerate(order + order[::-1]):
                cmd = workload.run_command(binaries[key], guests[n], key == "wasmtime", thread_clock=thread)
                data, counts = perf_counts(cmd, output / f"{case}-{r}-{i}.stat", args.pmu)
                batches = struct.unpack(f"<{BATCHES}Q", data)
                if not min(batches):
                    raise ValueError("missing timing data")
                samples[key][n].append(dict(counts, ns=statistics.median(batches) / ops[n]))
            per_op = {}
            for key, pair in samples.items():
                def mean(n, event):
                    return statistics.mean(row[event] for row in pair[n])
                per_op[key] = {e: (mean(high, e) - mean(low, e)) / delta for e in EVENTS}
            results.append(dict(order=order, samples=samples, per_op=per_op))
            order = order[2:] + order[:2]
        if hashes != {k: workload.sha(v) for k, v in binaries.items()}:
            raise RuntimeError("binary changed during measurement")
        print(json.dumps(dict(case=case, cpu=next(iter(affinity)), pmu=args.pmu, vm=hashes,
                              wasm={n: workload.sha(p) for n, p in guests.items()},
                              clock="thread" if thread else "monotonic", delta_ops=delta,
                              rounds=results)), flush=True)


if __name__ == "__main__":
    main()
