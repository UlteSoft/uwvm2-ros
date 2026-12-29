"""Restore each distinct missing frontend/ABI combination and rebuild an ABB example.

Use a scratch directory and a read-only, network-free checkout of the kit.
Do not expose the old compiler installation to these builds. The only
compiler commands are from the seven fixed SDK drivers named below.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

from verify_industrial_deployment import require, sha
from verify_guest_toolchains import read_csv


NAMES = {"rust": ("wrrs", "main.rs"), "swift": ("wrswift.py", "main.swift"),
         "ada": ("wrada.py", "main.adb"), "moonbit": ("wrmoonbit.py", "."),
         "csharp": ("wrcs.py", "Program.cs"), "fsharp": ("wrfs.py", "Program.fs"),
         "visual-basic": ("wrvb.py", "Program.vb")}


def check(args, row):
    lang, deployment = row["language"], row["deployment_host"]
    arch = deployment.removeprefix("linux-")
    require(lang in NAMES and arch in ("i686", "arm", "armhf", "aarch64"), "invalid prebuilt selection")
    folder = args.output / lang / arch
    folder.mkdir(parents=True)
    home = folder / "home"
    home.mkdir()
    env = dict(os.environ, PATH="/usr/bin:" + os.environ["PATH"], HOME=str(home), XDG_CACHE_HOME=str(home),
               DOTNET_CLI_HOME=str(home), DOTNET_EnableDiagnostics="0", DOTNET_CLI_TELEMETRY_OPTOUT="1",
               DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1", DOTNET_CLI_USE_MSBUILD_SERVER="0",
               DOTNET_NOLOGO="1", MSBUILDDISABLENODEREUSE="1", TMPDIR=str(folder), TMP=str(folder), TEMP=str(folder))
    with tempfile.TemporaryDirectory(dir=folder) as work, (folder / "build.log").open("x") as log:
        prefix = Path(work) / "installed"
        subprocess.run([sys.executable, "-B", args.sdk / "install/prebuilt.py", "install", args.pack, "--sha256",
                        args.sha256, "--platform", "abb", "--language", lang, "--deployment-host", deployment,
                        "--output", prefix], cwd=folder, stdout=log, stderr=subprocess.STDOUT, env=env, check=True)
        package = prefix / "abb" / lang / "binary"
        require(sha(package / "selection.json") == row["compiler_selection_sha256"], "restored compiler")
        if lang != "rust":
            require(sha(prefix / "abb/c/binary/selection.json") == row["c_compiler_selection_sha256"],
                    "restored companion C toolchain")
        source = package / "examples/abb" / lang
        compiler, file = NAMES[lang]
        dotnet = lang in ("csharp", "fsharp", "visual-basic")
        eh = "--eh" if dotnet else "--no-eh"
        command = [package / "bin" / compiler, "--platform", "abb", "--target", "wasm32", "--no-mte", eh]
        if lang == "ada":
            command.extend(["--main", source / file])
        if lang == "swift":
            command.extend(["--c-source", source / "main.c"])
        if lang == "rust":
            command.append("--reactor")
        wasm = folder / "guest.wasm"
        subprocess.run(command + ["-o", wasm, source / file], cwd=folder, env=env, stdout=log,
                       stderr=subprocess.STDOUT, check=True)
        kit, = (prefix / "deployment").iterdir()
        vm = kit / "bin/uwvm2-ros"
        require(sha(vm) == row["vm_sha256"], "restored VM mismatch")
        libs = "LD_LIBRARY_PATH=" + str(kit / "libexec/uwvm2-ros/lib")
        argv = ["/usr/bin/env", libs]
        if arch != "i686":
            emulator = shutil.which("qemu-aarch64" if arch == "aarch64" else "qemu-arm")
            require(emulator is not None, "missing target emulator")
            argv = [emulator, "-L", str((args.sysroots / arch).resolve(strict=True)), "-E", libs]
        runner = folder / "runner"
        runner.write_text('#!/bin/sh\nexec ' + shlex.join(argv + [str(vm)]) + ' "$@"\n')
        runner.chmod(0o700)
        run = [sys.executable, "-B", package / "tools/xmake/run_guest.py", wasm, "--workdir", folder,
               "--engine", "int", "--core", "3.0", "--no-mte", "--no-memory64", "--no-threads", eh,
               "--query", "platform-extension"]
        if lang != "rust":
            run.extend(["--query", ("dotnet" if dotnet else lang) + "-runtime"])
        subprocess.run(run, cwd=folder, env=dict(env, WROS_VM=str(runner)), stdout=log,
                       stderr=subprocess.STDOUT, check=True)
        runner.unlink()
        return dict(language=lang, target=deployment, platform="abb", wasm=sha(wasm), vm=sha(vm),
                    compiler=sha(package / "selection.json"), same_wasm=sha(wasm) == row["wasm32_sha256"], exit_code=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sdk", "matrix", "pack", "output", "sysroots"):
        parser.add_argument("--" + name, required=True, type=lambda x: Path(x).absolute())
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    rows = read_csv(args.matrix)
    cases = [r for r in rows if r["platform"] == "abb"]
    require(len(cases) == len({(r["language"], r["deployment_host"]) for r in rows}) == 20 and
            {(r["language"], r["deployment_host"]) for r in cases} ==
            {(r["language"], r["deployment_host"]) for r in rows}, "incomplete set of ABI combinations")
    args.output.mkdir()
    with (args.output / "rebuild.jsonl").open("x") as report, ThreadPoolExecutor(args.jobs) as pool:
        for result in pool.map(lambda r: check(args, r), cases):
            print(json.dumps(result), file=report, flush=True)
            print(result["language"], result["target"], result["same_wasm"], flush=True)
