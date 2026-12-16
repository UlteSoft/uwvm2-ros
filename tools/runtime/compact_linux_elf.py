#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Produce a smaller unsigned Linux ELF for subsequent signing and approval.

Keep the original for debugging. Bind its digest, the objcopy binary, the
loader-visible bytes and the compact image in a new receipt. A signed ELF
needs its own final digest and receipt after the signing step.
"""
import argparse
import mmap
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

from install import MAXIMUM_IMAGE, digest, new_json, require
from split_linux_debug import Elf, sha, snapshot

LINUX_SIGNATURE = b"~Module signature appended~\n"


def fingerprint(path):
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as image:
        require(image[-len(LINUX_SIGNATURE):] != LINUX_SIGNATURE, "Compact before signing Linux ELF files")
        elf = Elf(image)
        # Keep any link to an existing separate symbol file byte-for-byte.
        link = elf.sections.get(b".gnu_debuglink")
        return elf.fingerprint(), elf.region(*link) if link else None


def compact(image, expected, tool, output):
    """Work on a pinned copy. Publish a fresh output directory's receipt last."""
    require(sys.platform == "linux", "This packaging profile is Linux-only")
    expected = digest(expected)
    tool = tool.resolve(strict=True)
    tool_sha = sha(tool)
    output.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        stage = Path(scratch)
        original = stage / "source.elf"
        size = snapshot(image, expected, original)
        before = fingerprint(original)
        executable = stage / "compact.elf"
        subprocess.run([tool, "--strip-unneeded", original, executable], check=True)
        require(sha(tool) == tool_sha and sha(original) == expected, "Packaging inputs changed")
        length = executable.stat().st_size
        require(0 < length <= size and length <= MAXIMUM_IMAGE, "Compact ELF exceeds the installation limit")
        require(fingerprint(executable) == before, "ELF loader-visible bytes or debug link changed")
        receipt = {
            "format": "uwvm2-ros-unsigned-compact-elf-v1",
            "original": {"sha256": expected, "bytes": size},
            "artifact": {"sha256": sha(executable), "bytes": length},
            "objcopy_sha256": tool_sha, "loaded_elf_sha256": before[0],
        }
        executable.chmod(0o755)
        os.link(executable, output / "compact.elf")
        new_json(output / "compact-receipt.json", receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="approved input digest")
    parser.add_argument("--objcopy", type=Path, required=True, help="trusted objcopy for the target ABI")
    parser.add_argument("--output", type=Path, required=True, help="new private output directory")
    args = parser.parse_args()
    compact(args.image, args.sha256, args.objcopy, args.output)
    print(args.output / "compact-receipt.json")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, struct.error, subprocess.SubprocessError) as error:
        sys.exit("ELF packaging refused: " + str(error))
