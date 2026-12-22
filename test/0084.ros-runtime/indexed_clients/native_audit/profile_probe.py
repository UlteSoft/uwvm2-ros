"""Read the five real profile results, with identical queries across versions."""

import json
import os
import struct
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evidence import ROOT, SDK, check, guard
from run_ros_sdk_matrix import flags
from run_scene_vm import sha, verify_gate

KEYS = ("version", "profile", "profile_count", "wire_type_count", "official_record_count")
PERMISSIONS = "--wasip1-single-create main --wasip1-single-enable main --wasip1-single-noinherit-system-environment main --wasip1-single-interface main fd_write allow --wasip1-single-grant main stdout.write".split()


def program(text, full):
    out = ['(func (export "_start")']
    declarations = []
    for i, key in enumerate(KEYS):
        decl = f'(func (export "robot_{key}")'
        check(text.count(decl) == 1, decl)
        named = f'(func $checked_{key} (export "robot_{key}")'
        text = text.replace(decl, named)
        (line,) = [s for s in text.splitlines() if named in s]
        declarations.append(line)
        out.append(f"(i32.store (i64.const {512 + i * 4}) (call $checked_{key}))")
    out.extend(
        [
            "(i32.store (i64.const 448) (i32.const 512))",
            "(i32.store (i64.const 452) (i32.const 20))",
            "(if (call $write (i32.const 1) (i32.const 448) (i32.const 1) (i32.const 456)) (then unreachable))",
            "(if (i32.ne (i32.load (i64.const 456)) (i32.const 20)) (then unreachable))",
            ")",
            ")",
        ]
    )
    writer = '(import "wasi_snapshot_preview1" "fd_write" (func $write (param i32 i32 i32 i32)(result i32)))'
    if full:
        check(text.endswith(")"), "incomplete module")
        start = text[:-1].replace("(module", "(module\n" + writer, 1)
    else:
        # Preserve all SDK imports, the original memory declaration, and
        # exactly the same exported SDK functions as in the full module.
        head = [
            s for s in text.splitlines() if s.strip().startswith(("(import ", '(memory (export "memory")'))
        ]
        start = "\n".join(["(module", writer, *head, *declarations])
    return "\n".join([start, *out])


def build(item):
    platform, entry = item
    src = SDK / "include/u2rosv2/platform" / platform / "wat/robot.wat"
    folder = ROOT / "profiles" / platform
    folder.mkdir(parents=True, exist_ok=True)
    text = src.read_text().rstrip()
    for full in (True, False):
        name = "full" if full else "query"
        path = folder / (name + ".wasm")
        code = program(text, full)
        subprocess.run(
            ["wat2wasm", "--enable-memory64", "-", "-o", path], input=code.encode(), check=True, timeout=120
        )
    return sha(src)


def measure(job):
    vm, platform, item, profile, source, full = job
    verify_gate()
    folder = ROOT / "profiles" / platform
    kind = "full" if full else "query"
    binary = folder / (kind + ".wasm")
    expect = dict(
        version=profile["version"],
        profile=profile["id"] if item["has_profile"] else 0,
        profile_count=len(item["profiles"]),
        wire_type_count=len(item["wire_types"]),
        official_record_count=item["official_api"]["total_records"],
    )
    module = item["extension_module"]
    row = dict(
        platform=platform,
        profile=profile,
        source=source,
        expected=expect,
        sha256=sha(binary),
        runs={},
        values={},
        elapsed_ns={},
    )
    for mode in ("int", "aot"):
        argv = flags(module, binary, mode)
        cmd = [
            vm,
            *argv[:-2],
            "--ros-scene",
            "robot",
            "platform_extension.version",
            module,
            profile["name"],
            *PERMISSIONS,
            *argv[-2:],
        ]
        start = time.monotonic_ns()
        proc = subprocess.run(cmd, cwd=folder, timeout=500, capture_output=True)
        row["elapsed_ns"][mode] = time.monotonic_ns() - start
        check(
            proc.returncode == 0 and len(proc.stdout) == 20,
            (platform, profile, mode, proc.returncode, proc.stderr[-550:]),
        )
        got = dict(zip(KEYS, struct.unpack("<5I", proc.stdout)))
        check(got == expect, (platform, mode, got, expect))
        row["runs"][mode] = proc.returncode
        row["values"][mode] = got
    return row


def run():
    guard()
    root = ROOT / "profiles"
    root.mkdir(exist_ok=True)
    vm = Path(os.environ["Z"]) / "build/paired/x86_64/uwvm2-ros"
    manifest = SDK / "src/platform/platform_contracts.json"
    start = sha(vm)
    contract = sha(manifest)
    registry = json.loads(manifest.read_bytes())["platforms"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        sources = dict(zip(registry, pool.map(build, registry.items())))
        jobs = [(vm, p, e, k, sources[p], False) for p, e in registry.items() for k in e["profiles"]]
        controls = [(vm, p, e, e["profiles"][0], sources[p], True) for p, e in registry.items()]
        # Run both the complete module and the smaller query on the same
        # first profile of each platform. Keep times out of method receipts.
        samples = list(pool.map(measure, controls))
        print("full modules", len(samples), flush=True)
        rows = []
        for r in pool.map(measure, jobs):
            rows.append(r)
            if len(rows) % 100 == 0:
                print("profiles", len(rows), flush=True)
    check(start == sha(vm) and contract == sha(manifest), "inputs changed")
    (root / "results.json").write_text(
        json.dumps(dict(vm=start, contract=contract, rows=rows, controls=samples, failed=[])) + "\n"
    )
    print(len(rows), len(samples))


if __name__ == "__main__":
    run()
