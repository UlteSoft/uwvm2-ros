"""Reduce an earlier indexed run to exact process results for matching guest binaries."""

import json
import os
import re
import sys
from pathlib import Path

from evidence import ROOT, check, digest, guard
from verify import load, sha


def collect(folder):
    guard()
    z = Path(os.environ["Z"])
    check(folder.resolve().is_relative_to(z.resolve()), "comparison directory")
    vm = z / "build/paired/x86_64/uwvm2-ros"
    rows = []
    for r in load(folder / "results.json"):
        name, target, lang = r["case"]
        path = folder / (name + "-" + target + "." + lang)
        log = Path(str(path) + ".log").read_bytes()
        wasm = sha(Path(str(path) + ".wasm"))
        exits = list(map(int, re.findall(rb"Exit status: (\d+)", log)))
        assertion = b"llvm::APInt::APInt" in log and b"Value is not an N-bit unsigned value" in log
        if "failed" in r:
            check(r["failed"][:2] == [str(vm), "--runtime-aot"] and len(exits) == 1 and assertion, name)
            exits.append(r["code"])
        else:
            check(r["sha256"] == wasm and len(exits) == 2 and not assertion, name)
        rows.append(
            dict(
                case=r["case"],
                int=exits[0],
                aot=exits[1],
                sha256=wasm,
                log=digest(log),
                llvm_assertion=assertion,
            )
        )
    check(len(rows) == 72, "prior bulk cases")
    (ROOT / "prior-bulk.json").write_text(json.dumps(dict(vm=sha(vm), rows=rows), sort_keys=True) + "\n")


if __name__ == "__main__":
    collect(Path(sys.argv[1]))
