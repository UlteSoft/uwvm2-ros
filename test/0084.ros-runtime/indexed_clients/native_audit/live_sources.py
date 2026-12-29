"""Compare the archived hashes against the current source tree without importing the SDK."""

import os
from pathlib import Path

from evidence import ROOT, SDK, check, guard
from verify import load, sha


def current():
    guard()
    archive = ROOT / "archive"
    pins = load(archive / "inputs.json")
    roots = {"runners": Path(__file__).resolve().parent, "vm": Path(os.environ["I"]), "sdk": SDK}
    roots["runtime"] = Path(os.environ["I"]).parent
    roots["scene"] = Path(os.environ["V"]) / "src/uwvm2/imported/ros/scene"
    roots["deployer"] = Path(os.environ.get("DEPLOYER", SDK.parent / "wros-deployer"))
    paths = set()

    def match(root, rel, digest):
        path = (root / rel).resolve()
        check(path.is_relative_to(root.resolve()) and path.is_file() and sha(path) == digest, rel)
        paths.add(path)

    for name, root in roots.items():
        for rel, h in pins[name].items():
            match(root, rel, h)
    for case in load(archive / "languages.json.gz"):
        root = SDK / "include/u2rosv2/platform" / case["platform"]
        for rel, h in case["bindings"].items():
            match(root, rel, h)
    for arch, h in pins["executables"]["vm"].items():
        match(Path(os.environ["Z"]), "build/paired/" + arch + "/uwvm2-ros", h)
    if (archive / "state-limits.json.gz").is_file():
        from limit_inputs import inputs

        for path, h in inputs(load(archive / "state-limits.json.gz"), Path(os.environ["Z"])):
            check(path.is_file() and sha(path) == h, path)
            paths.add(path.resolve())
    print(len(paths), "live input files match the archived SHA-256 values")


if __name__ == "__main__":
    current()
