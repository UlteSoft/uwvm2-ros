"""Stage only the unaffected receipts for a five-architecture partial rerun."""

import os
import shutil
import sys
from pathlib import Path

from evidence import ROOT, check, guard
from verify import load, selected_case, verify_selected


def stage(old):
    dest = ROOT / "memory-checkpoints"
    dest.mkdir()
    copied = 0
    for group in old.iterdir():
        check(group.is_dir() and not group.is_symlink(), group)
        files = list(group.glob("*.json"))
        check(len(files) in (212, 332), group)
        for path in files:
            argv = load(path)["argv"]
            (arch,) = [Path(a).parent.name for a in argv if a.endswith("/uwvm2-ros")]
            target = arch + ("-arm-mte" if len(files) == 332 else "-software")
            if selected_case(target, argv[-1]):
                continue
            folder = dest / group.name
            folder.mkdir(exist_ok=True)
            shutil.copyfile(path, folder / path.name)
            copied += 1
    check(copied == 920, "partial rerun requires a complete 1392-case baseline")
    print("Staged", copied, "receipts for reuse")


def reports(base):
    return {p.parent.name: load(p) for p in (base / "memory").glob("*/results.json")}


if __name__ == "__main__":
    guard()
    old = Path(os.environ["MEMORY_REUSE"]).resolve(strict=True)
    check(
        old.name == "memory-checkpoints"
        and old.is_relative_to(Path(os.environ["Z"]).resolve())
        and old.parent != ROOT
        and not any(p.is_symlink() for p in old.rglob("*")),
        old,
    )
    if sys.argv[1:] == ["--verify"]:
        verify_selected(reports(old.parent), reports(ROOT))
        print("Verified 472 re-executions and 920 revalidated checkpoints")
    else:
        stage(old)
