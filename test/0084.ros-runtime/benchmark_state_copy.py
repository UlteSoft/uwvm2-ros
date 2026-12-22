#!/usr/bin/env python3
"""Compare identical SDK transfers under UWVM AOT and Wasmtime on Linux.

Use the same freestanding compiler wrapper as robot_state_abi.py. Pin the
process to a core before launching. Each pair measures a large and a small
workload. Subtracting their process CPU times approximates the loop cost.
Optionally compare a baseline build in the same balanced trial, using exactly
the same VM flags. No score is used as a correctness gate.
"""
import argparse
import json
from itertools import permutations
from pathlib import Path
import resource
import statistics
import subprocess
import time

from run_scene_vm import sha, verify_gate


def cpu_time_ns():
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    return round((child.ru_utime + child.ru_stime) * 1e9)


def execute(command, path, digest):
    cpu, start = cpu_time_ns(), time.monotonic_ns()
    result = subprocess.run([*command, path], capture_output=True, timeout=120)
    wall, used = time.monotonic_ns() - start, cpu_time_ns() - cpu
    if result.returncode or b"[crash]" in result.stderr or sha(path) != digest:
        raise RuntimeError(path, result.returncode, result.stderr[-800:])
    return dict(cpu=used, wall=wall, sha=digest)


def build(args, primary, width, layout, count, path):
    source = Path(__file__).with_suffix(".c")
    extra = {"atomic": ["-matomics", "-DSHARED"], "page1": ["-DPAGE1"], "plain": []}
    subprocess.run([args.compiler, primary, "-x", "c", "-mmultimemory", *extra[layout],
                    f"-DROUNDS={count}", f"-DWIDTH={width}", "-I", args.sdk / "platform/robot_state",
                    source, "-o", path], check=True, timeout=120)
    return path, sha(path)


def compare(args, engines, results, primary, width, layout):
    case = f"{primary}-{width}-{layout}"
    small, large = (128, 65536) if layout == "atomic" else (1024, 4194304)
    modules = {n: build(args, primary, width, layout, n, args.output / f"{case}-{n}.wasm")
               for n in (small, large)}
    deltas = {name: [] for name in engines}
    orders = tuple(permutations(engines))
    for rep in range(args.pairs):
        # Balance both engine order and input order independently.
        for name in orders[rep % len(orders)]:
            times = {}
            order = (small, large) if rep % 4 in (0, 3) else (large, small)
            for n in order:
                row = execute(engines[name], *modules[n])
                times[n] = row["cpu"]
                print(json.dumps(dict(case=case, rep=rep, engine=name, n=n, **row)), file=results, flush=True)
            deltas[name].append(times[large] - times[small])
    median = {name: statistics.median(values) for name, values in deltas.items()}
    def ratio(other):
        return median["uwvm"] / median[other] if min(median["uwvm"], median[other]) > 0 else None

    result = dict(case=case, rounds=large-small, median_delta_cpu_ns=median, uwvm_over_wasmtime=ratio("wasmtime"))
    if "baseline" in engines:
        result["uwvm_over_baseline"] = ratio("baseline")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("compiler", "vm", "wasmtime", "sdk", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--pairs", type=int)
    parser.add_argument("--baseline-vm", type=Path, help="alternate an earlier VM build with the same flags")
    args = parser.parse_args()
    verify_gate()
    # Each of the six three-engine permutations must see both input orders.
    block = 12 if args.baseline_vm else 4
    if args.pairs is None:
        args.pairs = 12 if args.baseline_vm else 8
    if args.pairs < block or args.pairs % block:
        parser.error(f"--pairs must be a positive multiple of {block} for balanced ordering")
    args.output.mkdir(parents=True, exist_ok=False)
    engines = {
        "uwvm": [args.vm, "--runtime-aot", "--log-verbose", "--runtime-compile-threads", "1",
                 "--runtime-llvm-jit-cache-path", "disable", "--wasm-policy-global", "runtime.llvm.policy",
                 "fast-compile", "--wasm-policy-global", "parser.threads", "on", "--wasm-policy-global",
                 "parser.custom-page-sizes", "on", "--wasm-policy-global", "runtime.memtag-backend", "software",
                 "--runtime-memtag-mode", "sync", "--debug-fault-action", "exit", "--run"],
        "wasmtime": [args.wasmtime, "run", "-C", "cache=n", "-C", "parallel-compilation=n",
                     "-W", "multi-memory=y", "-W", "memory64=y", "-W", "threads=y",
                     "-W", "shared-memory=y", "-W", "custom-page-sizes=y"],
    }
    if args.baseline_vm:
        engines["baseline"] = [args.baseline_vm, *engines["uwvm"][1:]]
    report = dict(pairs=args.pairs, bytes_per_copy=543, copies_per_round=2,
                  commands={k: list(map(str, cmd)) for k, cmd in engines.items()},
                  sha256={k: sha(cmd[0]) for k, cmd in engines.items()},
                  wasmtime=subprocess.check_output([args.wasmtime, "--version"], text=True).strip(), cases=[])
    with (args.output / "measurements.jsonl").open("x") as results:
        for primary in ("wasm32", "wasm64"):
            for width in (32, 64):
                for layout in ("plain", "page1", "atomic"):
                    report["cases"].append(compare(args, engines, results, primary, width, layout))
    (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
