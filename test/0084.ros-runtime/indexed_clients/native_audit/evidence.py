"""Shared helpers for the offline native comparison. Run inside the test sandbox."""

import csv
import hashlib
import json
import os
from pathlib import Path

ROOT = Path.cwd()
SDK = Path(os.environ["SDK"]).resolve()
SITE = SDK / "platform"
BASE = Path(os.environ["D"])
SOURCE = ROOT / "upstream"
OUT = ROOT / "results"


def check(condition, detail):
    if not condition:
        raise AssertionError(detail)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def names(platform, all_names=False):
    with (BASE / "native-methods.csv").open() as stream:
        return [
            r["catalog_name"]
            for r in csv.DictReader(stream)
            if r["platform"] == platform and (all_names or r["vendor_sdk_offline"] == "UNTESTED")
        ]


def output(platform, results):
    check(set(results) == set(names(platform)), platform)
    target = OUT / (platform + ".json")
    target.write_text(json.dumps(results, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    from collections import Counter

    print(platform, len(results), Counter(r["level"] for r in results.values()))


def workspace_guard():
    import subprocess

    group = Path(os.environ["CG"])
    check(
        group.name == "wrosvendor.slice"
        and (group / "memory.max").read_text().strip() == str(64 << 30)
        and (group / "memory.swap.max").read_text().strip() == "0",
        "64 GiB gate",
    )
    check(
        subprocess.check_output(["findmnt", "-n", "-T", str(ROOT), "-o", "FSTYPE"], text=True).strip()
        == "ext4",
        "disk-backed tests",
    )
    check(Path("/proc/self/cgroup").read_text().find("/wrosvendor.slice/") >= 0, "existing slice")
    check(os.environ["TMPDIR"].startswith(os.environ["V"] + "/.tmp/"), "temporary storage")
    check(ROOT.is_relative_to(Path(os.environ["V"]) / ".tmp"), "disk workspace")
    OUT.mkdir(exist_ok=True)


def guard():
    workspace_guard()
    check({p.name for p in Path("/dev").iterdir()} <= {"shm", "null", "urandom"}, "device isolation")
    check(
        [row.split(":")[0].strip() for row in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"],
        "network isolation",
    )
    check(not os.access("/tmp", os.W_OK) and not os.access("/dev/shm", os.W_OK), "temporary mounts")
