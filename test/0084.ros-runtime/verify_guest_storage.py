"""Check ordinary and direct reads of closed guest disks and their input binaries.

This Linux-only lab check does not mount an image, evict caches, or change
system settings. Run it after the guests have terminated. A matching pair of
hashes attests only to these reads. It cannot certify the storage device.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

from verify_industrial_deployment import HOSTS, require, sha


def direct(path):
    h = hashlib.sha256()
    n = 0
    with subprocess.Popen(["dd", "if=" + str(path), "iflag=direct", "bs=4M", "status=none"],
                          stdout=subprocess.PIPE) as proc:
        for chunk in iter(lambda: proc.stdout.read(1 << 20), b""):
            n += len(chunk)
            h.update(chunk)
        require(proc.wait() == 0 and n == path.stat().st_size, f"direct read failed for {path}")
    return h.hexdigest()


def metadata(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def verify(root, name):
    path = root / name
    require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()),
            f"unexpected lab file {name}")
    before = metadata(path)
    ordinary = sha(path)
    bypass = direct(path)
    require(before == metadata(path), f"concurrent change in {name}")
    require(ordinary == bypass, f"read mismatch in {name}: {ordinary} vs {bypass}")
    return dict(path=name.as_posix(), size=before[2], sha256=ordinary)


def inventory():
    for host in HOSTS:
        for binary in ("uwvm2-ros", "state-driver"):
            yield Path("host", host, binary)
        yield Path("policy-deploy", host, "wros-deployer")
        for batch in ("current1", "current2", "current3", "current75", "pair2"):
            if batch == "pair2" and host in ("x86_64", "i686"):
                continue
            for i in range(3 if batch in ("pair2", "current75") else 1):
                yield Path(batch, host, f"final-fleet-{i}", "signed.ext4")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    rows = []
    for name in inventory():
        rows.append(verify(args.lab / "work", name))
        print(len(rows), name, flush=True)
    require(len(rows) == len({r['path'] for r in rows}) == 54, "incomplete storage review")
    args.output.write_text(json.dumps(rows, indent=2) + "\n")
