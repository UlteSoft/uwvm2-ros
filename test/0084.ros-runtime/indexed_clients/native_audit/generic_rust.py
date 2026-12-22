"""Stage the SDK's generic Rust selection independently of per-robot wrappers."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from evidence import ROOT, SDK, guard


def stage():
    guard()
    sys.path.insert(0, str(SDK / "src/compilers/rust"))
    import stage_sdk

    manifest = json.loads((SDK / "bin/packages/linux-x86_64/manifest.json").read_text())
    dest = ROOT / "generic-rust"
    dest.mkdir()
    installer = stage_sdk.installer
    for path, (metadata, targets) in installer.native_packages(
        manifest, manifest["selections"]["rust"]["artifacts"], "wrrs"
    ).items():
        binary = dest / metadata["member"]
        installer.unpack_executable(SDK / path, metadata, binary)
        for rel in targets:
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if target != binary:
                os.link(binary, target)
    stage_sdk.stage(dest, "generic")
    for lib in ("lib/rust", "lib"):
        rel = Path(lib) / "wasm32-wasip1/core3.0-noeh-nomte"
        shutil.copytree(SDK / rel, dest / rel, dirs_exist_ok=True)
    subprocess.run(
        [
            sys.executable,
            "-IB",
            dest / "src/compilers/rust/bundle.py",
            "--sdk",
            dest,
            "--target",
            "wasm32",
            "--no-eh",
            "--no-mte",
        ],
        check=True,
    )


if __name__ == "__main__":
    stage()
