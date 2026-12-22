"""Ensure local recovery preserves all results and only executes invalidated cases."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from evidence import ROOT, check, digest, guard


def exercise():
    guard()
    checkpoints = ROOT / "memory-checkpoints"
    runtime = Path(os.environ["Z"]) / "build/paired/x86_64/uwvm2-ros"
    script = Path(os.environ["RT"]) / "run_ros_memory_types.py"
    temp = ROOT / "resume-test"
    temp.mkdir()
    trial = temp / "checkpoints"
    # Never damage working receipts when testing retries. Other
    # revisions in the same directory may legitimately have the same name.
    shutil.copytree(checkpoints, trial)

    def results(folder):
        data = json.loads((folder / "results.json").read_bytes())
        rerun = []
        for row in data["cases"]:
            if not row.pop("reused"):
                rerun.append([row["file"], row["mode"]])
        check(len(data["cases"]) == 212 and data["complete"] is True, "resume baseline")
        return rerun, digest(json.dumps(data, sort_keys=True).encode())

    _, baseline = results(ROOT / "memory/x86_64-software")

    def run(name):
        dest = temp / name
        with (temp / (name + ".log")).open("w") as log:
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    script,
                    "--runtime",
                    runtime,
                    "--output",
                    dest,
                    "--checkpoint-dir",
                    trial,
                    "--jobs",
                    "2",
                    "--runtime-timeout",
                    "1600",
                ],
                stdout=log,
                stderr=log,
                check=True,
            )
        new, root = results(dest)
        check(root == baseline, (name, "changed result"))
        return new

    unchanged = run("unchanged")
    check(not unchanged, "no-op resume")
    for record in trial.glob("*/limits-0-0-0.wasm.int.json"):
        if str(runtime.resolve()) not in json.loads(record.read_bytes())["argv"]:
            continue
        record.write_text("{")
        for offset in (8, 16):
            path = record.with_name(f"limits-0-0-{offset}.wasm.int.json")
            saved = json.loads(path.read_bytes())
            if offset == 8:
                saved["argv"][2] = "changed"
            else:
                saved["status"] = 42
            path.write_text(json.dumps(saved))
    recovered = run("recovered")
    check(recovered == [[f"limits-0-0-{i}.wasm", "int"] for i in (0, 8, 16)], "wrong replays")
    (ROOT / "resume.json").write_text(
        json.dumps(dict(reference=baseline, unchanged=unchanged, recovered=recovered)) + "\n"
    )
    print("resume tested", len(unchanged), len(recovered))


if __name__ == "__main__":
    exercise()
