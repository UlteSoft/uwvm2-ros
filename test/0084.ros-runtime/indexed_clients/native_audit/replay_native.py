"""Independent rerun of the existing 36 compiled platform carriers on each available CPU."""

import concurrent.futures
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from evidence import ROOT, SDK, check, guard
from host_tools import host_tools
from run_ros_sdk_matrix import flags
from run_scene_vm import sha, verify_gate

guard()
verify_gate()
workspace = Path(os.environ["Z"])
artifacts = workspace / "build"
src = artifacts / "carriers-input"
catalog = json.loads((SDK / "src/platform/platform_contracts.json").read_bytes())["platforms"]
manifest = json.loads((src / "manifest.json").read_bytes())
targets = {"arm": "arm-linux-gnueabi", "armhf": "arm-linux-gnueabihf", "aarch64": "aarch64-linux-gnu"}
for item, h in manifest.items():
    check(sha(src / item) == h, item)
plans = {}
for line in (src / "argv").read_text().splitlines():
    key, rc, *args = shlex.split(line)
    platform, engine = key[9:].rsplit("-", 1)
    check(
        rc == "0"
        and args == flags(catalog[platform]["extension_module"], f"carriers-{platform}.wasm", engine),
        key,
    )
    check((platform, engine) not in plans, key)
    plans[platform, engine] = args
check(set(plans) == {(p, e) for p in catalog for e in ("int", "aot")}, "platform set")


def host(arch):
    vm, expected, runner = host_tools(arch, "--release" in sys.argv)
    folder = ROOT / "hosts" / arch
    folder.mkdir(exist_ok=True, parents=True)

    def run(task):
        (p, e), args = task
        wd = folder / (p + "-" + e)
        wd.mkdir(exist_ok=True)
        path = src / args[-1]
        check(sha(path) == manifest[path.name], path)
        proc = subprocess.run([*runner, vm, *args[:-1], path], cwd=wd, capture_output=True, timeout=1800)
        check(proc.returncode == 0 and not proc.stdout, (arch, p, e, proc.returncode, proc.stderr[-320:]))
        print(arch, p, e, flush=True)
        return dict(platform=p, engine=e, wasm=sha(path), exit_code=proc.returncode)

    # QEMU JITs are isolated per case. Bound parallel memory use under the parent slice.
    with concurrent.futures.ThreadPoolExecutor(4 if runner else 1) as pool:
        runs = list(pool.map(run, plans.items()))

    check(sha(vm) == expected, arch)
    (folder / "report.json").write_text(
        json.dumps(dict(host=arch, vm=expected, qemu=sha(runner[0]) if runner else None, runs=runs))
    )


with concurrent.futures.ThreadPoolExecutor(5) as pool:
    list(pool.map(host, [a for a in sys.argv[1:] if a != "--release"] or ["x86_64", "i686", *targets]))
