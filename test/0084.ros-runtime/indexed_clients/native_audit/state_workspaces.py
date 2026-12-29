"""Exercise the full SDK state_workspace_guest.c on all hosts, including QEMU MTE."""

import itertools
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evidence import ROOT, SDK, check, guard
from run_ros_memory_types import command
from verify import load, sha

Z = Path(os.environ["Z"])
RUNTIME = Path(os.environ["RT"])
TARGETS = {"aarch64": "aarch64-linux-gnu", "armhf": "arm-linux-gnueabihf", "arm": "arm-linux-gnueabi"}


def compile_run(arch):
    subprocess.run(
        [
            sys.executable,
            "-B",
            RUNTIME / "run_ros_indexed_sdk.py",
            "--sdk",
            SDK,
            "--runtime",
            Z / "build/paired" / arch / "uwvm2-ros",
            "--compiler",
            Z / "bin/packagecc",
            "--output",
            ROOT / ("work-" + arch),
            "--state-workspaces",
            "--jobs",
            "4",
        ],
        check=True,
    )


def collect(reuse_local=False):
    guard()
    pins = load(Z / "integrity/pins.json")

    def runtime(arch):
        vm = Z / "build/paired" / arch / "uwvm2-ros"
        check(pins[str(vm.relative_to(Z))] == sha(vm), arch)
        return vm

    vms = {arch: runtime(arch) for arch in ["x86_64", "i686", *TARGETS]}
    if not reuse_local:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(compile_run, ("x86_64", "i686")))
    primary = load(ROOT / "work-x86_64/results.json")
    check(len(primary) == 6 and primary == load(ROOT / "work-i686/results.json"), "native builds differ")
    output = []

    def record(arch, backend, entry, mode, status):
        _, target, lang = entry["case"]
        return dict(
            arch=arch,
            backend=backend,
            target=target,
            lang=lang,
            engine=mode,
            status=status,
            wasm=entry["sha256"],
        )

    for arch in ("x86_64", "i686"):
        for entry in primary:
            stem = "-".join(entry["case"][:2]) + "." + entry["case"][2]
            folder = ROOT / ("work-" + arch)
            check((folder / stem).read_bytes() == (RUNTIME / "state_workspace_guest.c").read_bytes(), stem)
            check(
                entry["code"] == 0
                and "failed" not in entry
                and sha(folder / (stem + ".wasm")) == entry["sha256"],
                stem,
            )
            for mode in ("int", "aot"):
                output.append(record(arch, "software", entry, mode, 0))

    def emulator(arch):
        return Z / "tools/usr/bin" / ("qemu-aarch64" if arch == "aarch64" else "qemu-arm")

    def measure(task):
        (arch, backend), entry = task
        folder = ROOT / ("work-" + arch + "-" + backend)
        folder.mkdir(exist_ok=True)
        _, target, lang = entry["case"]
        guest = ROOT / f"work-x86_64/robot_state-{target}.{lang}.wasm"
        check(sha(guest) == entry["sha256"], guest)
        rows = []
        for mode in ("int", "aot"):
            options = ["--wasm-policy-global", "runtime.llvm.policy", "debug"] if mode == "aot" else []
            argv = [
                emulator(arch),
                "-L",
                Z / "tools/usr" / TARGETS[arch],
                "-cpu",
                "max",
                vms[arch],
                "--runtime-" + mode,
                *options,
                *command(dict(file=guest, libraries=[]), backend),
            ]
            run = subprocess.run(argv, cwd=folder, capture_output=True, timeout=1500)
            print(arch, backend, target, lang, mode, run.returncode, flush=True)
            check(run.returncode == 0, (arch, backend, target, lang, mode, run.stderr[-420:]))
            rows.append(record(arch, backend, entry, mode, run.returncode))
        return rows

    backends = [(a, "software") for a in TARGETS] + [("aarch64", "arm-mte")]
    with ThreadPoolExecutor(max_workers=16) as pool:
        for rows in pool.map(measure, itertools.product(backends, primary)):
            output.extend(rows)
    result = dict(
        vm={a: sha(p) for a, p in vms.items()},
        qemu={a: sha(emulator(a)) for a in TARGETS},
        qemu_aot="debug",
        source=sha(RUNTIME / "state_workspace_guest.c"),
        compiler=sha(Z / "bin/packagecc"),
        rows=output,
    )
    (ROOT / "state-workspaces.json").write_text(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    collect()
