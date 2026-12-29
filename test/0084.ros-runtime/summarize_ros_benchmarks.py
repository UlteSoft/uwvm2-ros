"""Summarize paired JSONL output of benchmark_ros_memories.py, retaining all repeats.

Run once per host, frame and clock. The first log defines the case set. A repeat
may increase the number of batches or sweeps, but must use the same engines.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median


def summarize(paths):
    cases = {}
    logs = []
    clock = None
    for index, path in enumerate(paths):
        seen = set()
        raw = path.read_bytes()
        logs.append(dict(file=path.name, sha256=hashlib.sha256(raw).hexdigest()))
        for line in raw.splitlines():
            row = json.loads(line)
            key = row["case"]
            if key in seen or (index and key not in cases):
                raise ValueError(f"duplicate or unknown {key} in {path}")
            seen.add(key)
            source = row.get("clock", "monotonic")
            if clock is not None and clock != source:
                raise ValueError("cannot combine CPU and elapsed times")
            clock = source
            ns = row["ns"]
            rounds = row["rounds"]
            if rounds < 1 or "vm" not in ns or "before" not in ns:
                raise ValueError(f"missing paired measurements for {key}")
            n = len(ns["vm"])
            if (not n or n % (rounds * 2) or any(len(v) != n or
                    not all(math.isfinite(t) and t > 0 for t in v) for v in ns.values())):
                raise ValueError(f"invalid forward/reverse pairs for {key}")
            case = cases.setdefault(key, dict(frame_bytes=row["frame_bytes"],
                                               samples={k: [] for k in ns}, inputs=[]))
            if case["frame_bytes"] != row["frame_bytes"] or case["samples"].keys() != ns.keys():
                raise ValueError(f"frame size or engine mismatch for {key}")
            case["inputs"].append(dict(log=index, wasm=row["wasm"], ops=row["ops"],
                                       rounds=rounds, batches=n // (rounds * 2)))
            size = n // rounds
            for engine, samples in ns.items():
                case["samples"][engine].extend(median(samples[i:i+size]) for i in range(0, n, size))
        if not seen:
            raise ValueError(f"empty log {path}")
    for case in cases.values():
        samples = case.pop("samples")
        case["round_medians_ns"] = samples
        case["median_ns"] = {engine: round(median(rows), 5) for engine, rows in samples.items()}
        case["median_paired_ratio"] = {
            engine: round(median(x/y for x, y in zip(samples["vm"], rows)), 5)
            for engine, rows in samples.items() if engine != "vm"}
    return dict(clock=clock, logs=logs, cases=cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    config = parser.parse_args()
    report = summarize(config.logs)
    config.output.write_text(json.dumps(report, separators=(",", ":")) + "\n")
    for engine in ("before", "wasmtime"):
        ratios = {k: v["median_paired_ratio"][engine] for k, v in report["cases"].items()
                  if engine in v["median_paired_ratio"]}
        if ratios:
            print(engine, len(ratios), "median", round(median(ratios.values()), 4),
                  "max", max(ratios.values()), max(ratios, key=ratios.get))
