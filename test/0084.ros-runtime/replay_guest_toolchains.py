"""Repeat the 740 SDK command tests on approved target VMs.

Use only with a trusted, local installation. Signed robot_state deployments
are checked separately by verify_guest_sessions. The runner does not build,
install or approve a VM, start a robot driver, or accept remote inputs.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from verify_guest_toolchains import read_csv
from verify_industrial_deployment import HOSTS, require, sha


def runner(args, directory, target, kit):
    vm = Path(kit["directory"]) / "bin/uwvm2-ros"
    vm.resolve(strict=True).relative_to(args.lab / "work/install")
    require(sha(vm) == kit["runtime_sha256"] == sha(args.lab / "work/host" / target / "uwvm2-ros"),
            f"runtime digest for {target}")
    library = "LD_LIBRARY_PATH=" + str(vm.parents[1] / "libexec/uwvm2-ros/lib")
    if target in ("x86_64", "i686"):
        command = ["/usr/bin/env", library]
    else:
        emulator = shutil.which("qemu-aarch64" if target == "aarch64" else "qemu-arm")
        require(emulator is not None, f"missing emulator for {target}")
        command = [emulator, "-L", str((args.sysroots / target).resolve(strict=True)), "-E", library]
    program = directory / target
    program.write_text('#!/bin/sh\nexec ' + shlex.join(command + [str(vm)]) + ' "$@"\n')
    program.chmod(0o700)
    return program


def run_case(args, row, runners, directory):
    platform, language, host = (row[k] for k in ("platform", "language", "deployment_host"))
    require(all(re.fullmatch("[a-z0-9_-]+", v) for v in (platform, language)), "invalid selection")
    arch = host.removeprefix("linux-")
    selection = args.lab / "work/install/review" / platform / language / "binary"
    source = args.lab / "work/apps" / platform / language / "guest.wasm"
    require(sha(source) == row["wasm32_sha256"] and
            sha(selection / "selection.json") == row["compiler_selection_sha256"], "build identity")
    dotnet = language in ("csharp", "fsharp", "visual-basic")
    queries = []
    if platform != "generic":
        queries.append("platform-extension")
    if language != "rust":
        queries.append(("dotnet" if dotnet else language) + "-runtime")
    elif platform == "generic":
        queries.append("abi")
    folder = directory / platform / language / arch
    folder.mkdir(parents=True)
    command = [sys.executable, "-B", selection / "tools/xmake/run_guest.py", source,
               "--workdir", folder, "--engine", "int", "--core", "3.0", "--no-mte",
               "--no-memory64", "--no-threads", "--eh" if dotnet else "--no-eh"]
    for query in queries:
        command.extend(["--query", query])
    env = dict(os.environ, WROS_VM=str(runners[arch]), TMPDIR=str(folder), TMP=str(folder), TEMP=str(folder))
    output = folder / "vm.log"
    with output.open("xb") as log:
        status = subprocess.run(command, cwd=folder, env=env, stdout=log, stderr=subprocess.STDOUT)
    require(status.returncode == 0, f"{platform}/{language}/{arch} failed, inspect {output}")
    return dict(platform=platform, language=language, host=host, queries=queries,
                vm=row["vm_sha256"], module=row["wasm32_sha256"], log=sha(output), exit_code=status.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("--sysroots", type=Path, required=True)
    parser.add_argument("--matrix", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True, help="new test directory on project disk")
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    args.lab = args.lab.resolve(strict=True)
    args.work = args.work.resolve()
    args.work.relative_to(args.lab)
    args.work.mkdir()
    kits = json.loads((args.lab / "proof/target-kits.json").read_text())
    cases = [r for r in read_csv(args.matrix) if r["platform"] != "robot_state"]
    require(len({(r["platform"], r["language"], r["deployment_host"]) for r in cases}) == len(cases) == 740,
            "expected 740 distinct SDK commands")
    for row in cases:
        require(row["vm_sha256"] == kits[row["deployment_host"]]["runtime_sha256"], "unexpected VM selection")
    with tempfile.TemporaryDirectory(dir=args.work) as launchers:
        runners = {h: runner(args, Path(launchers), h, kits["linux-" + h]) for h in HOSTS}
        with (args.work / "runs.jsonl").open("x") as evidence, ThreadPoolExecutor(args.jobs) as pool:
            for record in pool.map(lambda row: run_case(args, row, runners, args.work), cases):
                print(json.dumps(record, sort_keys=True), file=evidence, flush=True)


if __name__ == "__main__":
    main()
