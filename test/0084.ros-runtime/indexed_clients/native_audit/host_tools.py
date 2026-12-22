"""Choose exactly one VM build and its matching target libraries for a host run."""

import os
import json
from pathlib import Path

from evidence import check
from verify import sha, ARCHES
from limit_inputs import BUILD, SYSROOT, TRIPLES


def host_tools(arch, release):
    check(arch in ARCHES, arch)
    root = Path(os.environ["Z"])
    tools = root / "tools/usr"
    if release:
        vm = BUILD / arch / "uwvm2-ros"
        expected = sha(vm)  # cross-checked independently against state-limits by report.py
        sysroot = SYSROOT / arch
    else:
        vm = root / "build/paired" / arch / "uwvm2-ros"
        expected = json.loads((root / "integrity/pins.json").read_bytes())[str(vm.relative_to(root))]
        sysroot = tools / TRIPLES[arch] if arch in TRIPLES else None
    check(sha(vm) == expected, arch)
    prefix = []
    if arch in TRIPLES:
        prefix = [
            tools / "bin" / ("qemu-aarch64" if arch == "aarch64" else "qemu-arm"),
            "-L",
            sysroot,
            "-cpu",
            "max",
        ]
    return vm, expected, prefix
