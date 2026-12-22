"""Stage pinned source files without importing drivers. Verification works without a network."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evidence import SOURCE, check, digest, guard, workspace_guard

manifest = json.loads(Path(__file__).with_name("sources.json").read_bytes())


def fetch(spec):
    data = subprocess.check_output(["curl", "-fsSL", "--proto", "=https", "--max-time", "300", spec["url"]])
    check(digest(data) == spec["sha256"], spec["url"])
    return data


def fingerprint(base):
    h = hashlib.sha256()
    for f in sorted(base.rglob("*")):
        if f.is_file() and f.name != "receipt.json":
            h.update((digest(f.read_bytes()) + " " + str(f.relative_to(base)) + "\n").encode())
    return h.hexdigest()


def stage(pair):
    name, spec = pair
    root = SOURCE / name
    if fingerprint(root) == spec["tree"]:
        return
    data = fetch(spec)

    def save(path, read):
        rel = Path(path)
        check(not rel.is_absolute() and ".." not in rel.parts, path)
        if rel.suffix not in (".py", ".h", ".hpp", ".cpp", ".hh", ".proto", ".cc", ".inc", ".in"):
            return
        if name.startswith(("body", "ai-", "mujoco")) and rel.suffix != ".py":
            return
        file = root / rel
        check(file.resolve().is_relative_to(root.resolve()), file)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(read())

    if data.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(data)) as files:
            for item in files.namelist():
                save(item, lambda: files.read(item))
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as files:
            for item in files:
                if item.isfile():
                    save(item.name.split("/", 1)[-1], lambda: files.extractfile(item).read())
    check(fingerprint(root) == spec["tree"], root)


def verify():
    for name, spec in manifest["archives"].items():
        check(fingerprint(SOURCE / name) == spec["tree"], name)
    for name, spec in manifest["common"].items():
        check(digest((SOURCE / name).read_bytes()) == spec["sha256"], name)
    for name, want in manifest["pymycobot"].items():
        check(digest((Path(os.environ["Z"]) / "vendor-deps/pymycobot" / name).read_bytes()) == want, name)


if __name__ == "__main__":
    if "--fetch" in sys.argv:
        workspace_guard()
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(stage, manifest["archives"].items()))
        for name, spec in manifest["common"].items():
            dest = SOURCE / name
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(fetch(spec))
    else:
        guard()
    verify()
