"""Compare the fixed historical VM and the selected release on identical guest bytes."""

import json
import os
import subprocess
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from core_timing import cpus
from evidence import ROOT, guard, check
from limit_inputs import BUILD
from verify import sha, load, wire_comparisons


def run():
    guard()
    z = Path(os.environ["Z"])
    before = z / "build/paired/x86_64/uwvm2-ros"
    current = BUILD / "x86_64/uwvm2-ros"
    ids = {"before": sha(before), "vm": sha(current)}
    check(
        ids["before"] == load(z / "integrity/pins.json")["build/paired/x86_64/uwvm2-ros"]
        and ids["before"] != ids["vm"],
        "VM pair",
    )
    folder = ROOT / "wire-compare"
    folder.mkdir()
    groups = {k: cpus(Path("/sys/devices/cpu_" + k + "/cpus")) for k in ("core", "atom")}
    if not all(groups.values()):
        groups = dict(host=sorted(os.sched_getaffinity(0)))

    def measure(kind):
        cpu = groups[kind][-1]
        out = folder / kind
        out.mkdir()
        command = [
            "taskset",
            "-c",
            str(cpu),
            sys.executable,
            "-B",
            Path(os.environ["RT"]) / "benchmark_ros_memories.py",
            "--runtime",
            current,
            "--before",
            before,
            "--output",
            out,
            "--batches",
            "11",
            "--rounds",
            "3",
            "--thread-clock",
            "--only",
        ]

        def sample(cases, filename):
            rows = []
            with (out / filename).open("w") as log:
                subprocess.run([*command, *sorted(cases)], cwd=out, stdout=log, check=True)
            for line in (out / filename).read_text().splitlines():
                row = json.loads(line)
                check(row["wasm"] == sha(out / (row["case"] + ".wasm")), row["case"])
                rows.append(row)
            check(len(rows) == len(cases) and {r["case"] for r in rows} == cases, kind)
            return rows

        rows = sample(wire_comparisons(), "raw.jsonl")
        slower = {
            r["case"]
            for r in rows
            if r["case"].startswith("wire") and r["median_ns"]["vm"] > r["median_ns"]["before"]
        }
        if slower:
            sample(slower, "followup.jsonl")
        return dict(cpu=cpu, rows=rows)

    with ThreadPoolExecutor(len(groups)) as pool:
        results = dict(zip(groups, pool.map(measure, groups)))
    check(ids == {"before": sha(before), "vm": sha(current)}, "changed build")
    (folder / "results.json").write_text(json.dumps(dict(**ids, groups=results), sort_keys=True))
    print("Compared identical memory probes on", list(groups), len(wire_comparisons()), "per CPU")


if __name__ == "__main__":
    run()
