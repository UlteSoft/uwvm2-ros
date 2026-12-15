"""Compile a fresh SDK guest, execute it under both VM engines and record hashes."""

import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import run_ros_indexed_rust as rust
import run_ros_indexed_sdk as cc
from relay import EXPECTED, MODULE, invoke, platform_cases
from run_ros_memory_types import command
from run_ros_sdk_matrix import flags
from run_scene_vm import sha

HERE = Path(__file__).resolve().parent
LAYOUTS = {
    "narrow": (32, 0, 0, 16, 1, 1),
    "wide": (64, 0, 2, 0, 65536, 65536),
    "tagged": (64, 16, 3, 0, 65536, 65536),
}
LANGUAGES = ("wat", "go", "as", "zig", "c", "c++", "rust")


def go_flags(sdk, binary, engine, module=MODULE):
    # Go needs WASIp1 at memory 0. Keep the SDK payload separately in memory 1.
    sys.path.insert(0, str(sdk / "src/compilers/cc/policy"))
    try:
        from imports import inspect
    finally:
        sys.path.pop(0)
    args = command({"file": binary, "libraries": []})
    args = [
        "--runtime-" + engine,
        *args[: args.index("--ros-scene")],
        "--ros-scene",
        "robot",
        "platform_extension",
        module,
        "enable",
        "--ros-scene-interface",
        "robot",
        "clock.read",
        "allow",
        "--wasip1-single-create",
        "main",
        "--wasip1-single-enable",
        "main",
        "--wasip1-single-grant",
        "main",
        "proc-exit",
    ]
    for item in inspect(binary.read_bytes()):
        if item["module"] == "wasi_snapshot_preview1":
            args += ["--wasip1-single-interface", "main", item["name"], "allow"]
    for grant in ("monotonic-clock", "stderr.write", "random", "args", "environ", "monotonic-timer"):
        args += ["--wasip1-single-grant", "main", grant]
    return args + ["--run", binary]


def run(lang, d, sdk, env, vm, relay, go_frontend="standard", entry=None):
    root = sdk / "include/u2rosv2"
    name = entry["platform"] if entry else "abb"
    module = entry["extension_module"] if entry else MODULE
    platform = root / "platform" / name
    results = []

    def execute(*args, timeout=300):
        with (d / "build.log").open("a") as log:
            print(*args, file=log, flush=True)
            subprocess.run(
                list(map(str, args)),
                cwd=d,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=True,
            )

    def replay(binary):
        for mode in ("int", "aot"):
            if lang == "wat":
                for words, want in zip(platform_cases(entry), EXPECTED):
                    actual = invoke(vm, binary, mode, words, module)
                    if actual != want:
                        raise ValueError((mode, words, want, actual))
            else:
                args = go_flags(sdk, binary, mode, module) if lang == "go" else flags(module, binary, mode)
                execute(vm, *args)
            results.append({"file": binary.name, "engine": mode, "sha256": sha(binary)})
            print(lang, binary.name, mode, "PASS", flush=True)

    def with_secondary(binary):
        for layout, limits in LAYOUTS.items():
            target = d / (binary.stem + "-" + layout + ".wasm")
            execute(
                sys.executable,
                sdk / "tools/secondary_memories.py",
                binary,
                "-o",
                target,
                "--secondary-memory",
                *limits,
                "--init",
                1,
                64,
                "data.bin",
            )
            replay(target)

    def stage(filename):
        code = (HERE / filename).read_text()
        if entry:
            sample = entry["wire_sample"]
            key = sample["type_id"]
            size = len(bytes.fromhex(sample["guest_hex"]))
            wire = len(bytes.fromhex(sample["wire_hex"]))
            code = code.replace("/abb/robot", f"/{name}/robot")
            for memory in (1, 2):
                code = code.replace(f"(1, {memory}, 64, 12,", f"({key}, {memory}, 64, {size},")
            code = code.replace("(1, 1, 1024, 12,", f"({key}, 1, 1024, {wire},")
        (d / filename).write_text(code)

    payload = (
        bytes.fromhex(entry["wire_sample"]["guest_hex"]) if entry else struct.pack("<fff", 1.0, 2.0, 3.0)
    )
    (d / "data.bin").write_bytes(payload)
    if lang == "wat":
        replay(relay)
    elif lang == "go":
        (d / "go.mod").write_text("module github.com/UlteSoft/uwvm2-ros-sdk-v2\n\ngo 1.25\n")
        for part in ("robot", "observation"):
            shutil.copytree(platform / "go" / part, d / name / part)
        shutil.copytree(
            root / "universal/go", d / "ros", dirs_exist_ok=True, ignore=shutil.ignore_patterns("go.mod")
        )
        stage("probe.go")
        env.update(
            GOOS="wasip1",
            GOARCH="wasm",
            GOTOOLCHAIN="local",
            GOTELEMETRY="off",
            GOMAXPROCS="2",
            GOPATH=str(d / "gopath"),
            GOCACHE=str(d / "cache"),
            GOTMPDIR=env["TMPDIR"],
        )
        if go_frontend in ("standard", "both"):
            execute("go", "build", "-trimpath", "-o", "probe.wasm", ".")
            with_secondary(d / "probe.wasm")
        if go_frontend in ("tinygo", "both"):
            # Keep the staged Go source and imports identical. The wrgo
            # workspace uses its packaged Go 1.24.2 toolchain.
            env.pop("GOOS")
            env.pop("GOARCH")
            src = d / "tiny"
            for part in {name, "ros"}:
                shutil.copytree(d / part, src / part)
            shutil.copyfile(d / "probe.go", src / "probe.go")
            (src / "go.mod").write_text((d / "go.mod").read_text().replace("go 1.25", "go 1.24.2"))
            for target in ("wasm32", "wasm64", "wasm64_adm16"):
                binary = d / (target + ".wasm")
                execute(env["WRGO"], "--tinygo", src, "--target", target, "--no-eh", "-o", binary)
                with_secondary(binary)
    elif lang == "zig":
        stage("probe.zig")
        shutil.copyfile(platform / "zig/robot.zig", d / "robot.zig")
        for name in ("clock.zig", "capability.zig"):
            shutil.copyfile(root / "universal/zig/domains" / name, d / name)
        env.update(ZIG_LOCAL_CACHE_DIR=str(d / "cache"), ZIG_GLOBAL_CACHE_DIR=str(d / "global-cache"))
        for width in (32, 64):
            binary = d / f"zig{width}.wasm"
            execute(
                env.get("ZIG", "zig"),
                "build-exe",
                "probe.zig",
                "-target",
                f"wasm{width}-freestanding",
                "-O",
                "ReleaseSmall",
                "-fno-entry",
                "-rdynamic",
                "-femit-bin=" + str(binary),
            )
            with_secondary(binary)
    elif lang == "as":
        src = sdk / "src/compilers/as"
        (d / "uwrosv2").mkdir()
        shutil.copyfile(platform / "as/robot.ts", d / "uwrosv2/robot.ts")
        stage("input.ts")
        shutil.copyfile(src / "compile.mjs", d / "compile.mjs")
        (d / "node_modules").symlink_to(src / "compiler", target_is_directory=True)
        for width in (32, 64):
            binary = d / f"as{width}.wasm"
            execute(
                "node",
                "--preserve-symlinks",
                "compile.mjs",
                "--address-bits",
                width,
                *(["--memory64"] if width == 64 else []),
            )
            (d / "result.wasm").rename(binary)
            with_secondary(binary)
    else:
        entry = (
            entry
            or json.loads((sdk / "src/platform/platform_contracts.json").read_text())["platforms"]["abb"]
        )
        for target in ("wasm32", "wasm64", "wasm64_adm16"):
            if lang == "rust":
                src = d / (target + ".rs")
                src.write_text(rust.source(entry["wire_sample"]))
                opts = [item for row in rust.MEMORIES for item in ("--secondary-memory", *row)]
                binary = src.with_suffix(".wasm")
                execute(
                    env["WRRS"],
                    "--platform",
                    name,
                    "--no-eh",
                    "--target",
                    target,
                    "--mte" if "_adm" in target else "--no-mte",
                    "--reactor",
                    *opts,
                    src,
                    "-o",
                    binary,
                )
                replay(binary)
            else:
                for shared in (False, True):
                    src = d / (target + ("-shared." if shared else "-private.") + lang)
                    src.write_text(cc.source(entry, lang == "c++", shared))
                    binary = src.with_suffix(".wasm")
                    opts = ["-fno-exceptions", "-fno-rtti", "-I", platform / "c++"] if lang == "c++" else []
                    if shared:
                        opts.append("-matomics")
                    sysroot = sdk / "include/sysroot/c"
                    execute(
                        env["GUEST_CC"],
                        target,
                        "-x",
                        lang,
                        "-mmultimemory",
                        "-madm",
                        "-mmte",
                        *opts,
                        "-I",
                        platform / "c",
                        "-I",
                        sdk / "platform/robot_state",
                        "-isystem",
                        sysroot,
                        "-isystem",
                        sysroot / "config" / ("mte" if "_adm" in target else "nomte"),
                        src,
                        "-o",
                        binary,
                    )
                    replay(binary)
    return results
