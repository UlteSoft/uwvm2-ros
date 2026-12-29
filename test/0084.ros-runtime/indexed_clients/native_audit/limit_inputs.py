"""Resolve optional secondary VM build and typed compiler inputs for a live check."""

import os
from pathlib import Path

from verify import ARCHES

BASE = Path(os.environ["V"]) / ".tmp/field-observation-1216"
BUILD = Path(os.environ.get("LIMIT_VMS", BASE / "paired-1217/release"))
CC = Path(os.environ.get("TYPED_CLANG", BASE / "bulk-fix/cc5/clang"))
SYSROOT = Path(os.environ.get("LIMIT_SYSROOT", BASE / "sysroot"))
TRIPLES = {"aarch64": "aarch64-linux-gnu", "armhf": "arm-linux-gnueabihf", "arm": "arm-linux-gnueabi"}


def inputs(data, z):
    for arch in ARCHES:
        yield BUILD / arch / "uwvm2-ros", data["vm"][arch]
    yield CC, data["clang"]
    yield z / "rust-target/share/toolchains/portable/bin/wasm-ld", data["linker"]
    yield z / "bin/packagecc", data["wrapper"]
    for arch, files in data["dependencies"].items():
        for file, h in files.items():
            yield SYSROOT / arch / "usr/lib" / TRIPLES[arch] / file, h
