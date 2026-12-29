#!/usr/bin/env python3
"""Verify that a nested call cannot borrow memory indices or rights from its parent."""
import argparse
import json
from pathlib import Path
import subprocess

from run_ros_memory_types import CHECK, IMPORTS, MAGIC, call, command, sha, verify_gate
from run_scene_all_import_denials import ROOT, denied_guest, exposure


def suite(folder, wide=False):
    def compile_module(label, wat):
        path = folder / (label + ".wasm")
        src = path.with_suffix(".wat")
        src.write_text(wat)
        subprocess.run(["wat2wasm", "--enable-memory64", "--enable-multi-memory",
                        "--debug-names", src, "-o", path], check=True)
        return path.name

    if wide:
        # Sparse reservation on a 64-bit host. Keep a private 32-bit memory 0.
        offset = 1 << 32
        wat = f'''(module {IMPORTS}
        (memory 1)(memory i64 65537 65537)
        {CHECK}
        (func (export "_start")
        (i64.store 1 (i64.const {offset}) (i64.const {MAGIC}))
        (i64.store 1 (i64.const {offset+8}) (i64.const 45))
        {call("encode",1,offset,offset+64,offset+32)}
        {call("decode",1,offset+64,offset+128,offset+40)}
        (call $check (i64.eq (i64.load 1 (i64.const {offset+136})) (i64.const 45)))
        (call $check (i64.eq (i64.load 1 (i64.const {offset+40})) (i64.const 24)))
        (call $check (i64.eqz (i64.load 1 (i64.const 40))))
        (call $check (i64.eqz (i64.load 1 (i64.const 136))))
        {call("encode",1,offset,offset+65520,offset+32,22)}
        {call("encode",0,offset,64,32,22)}
        ))'''
        path = compile_module("sparse", wat)
        budget = str(5 << 30)
        yield "sparse", ["--wasm-set-resource-limit", "runtime", "memory-single-bytes", budget,
                         "--wasm-set-resource-limit", "runtime", "memory-live-bytes", budget,
                         "--wasm-policy-global", "init.allocation-bytes", budget,
                         "--wasm-set-resource-limit", "initializer", "allocation-bytes", budget,
                         *command(dict(file=path, libraries=[]))]

    # Main sees one re-exported allocation twice, followed by its own local
    # memory. Neither the provider's other export nor the relay's private
    # memory is reachable by indexing past the end of the main module.
    pool = compile_module("pool", '''(module
      (memory (export "hidden") 1)
      (memory (export "data") i64 1 2))''')
    relay = compile_module("relay", '''(module
      (import "pool" "data" (memory i64 1 2))
      (memory 1)
      (export "reexport" (memory 0)))''')
    alias = compile_module("alias", f'''(module {IMPORTS}
      (import "relay" "reexport" (memory i64 1 2))
      (import "pool" "data" (memory i64 1 2))
      (memory 1)
      {CHECK}
      (func (export "_start")
        (i64.store 2 (i32.const 32) (i64.const -1))
        (i64.store 0 (i64.const 0) (i64.const {MAGIC}))
        (i64.store 0 (i64.const 8) (i64.const 57))
        {call("encode",1,0,64,32)}
        {call("decode",0,64,128,40)}
        (call $check (i64.eq (i64.load 1 (i64.const 136)) (i64.const 57)))
        {call("encode",3,0,64,32,22)}
        {call("encode",4294967295,0,64,32,22)}
        (call $check (i64.eq (i64.load 2 (i32.const 32)) (i64.const -1)))
        {call("encode",0,0,65536,48,22)}
        (call $check (i64.eq (memory.grow 1 (i64.const 1)) (i64.const 1)))
        {call("encode",0,0,65536,48)}
        {call("decode",1,65536,256,56)}
        (call $check (i64.eq (i64.load 0 (i64.const 264)) (i64.const 57)))
        (i64.store 2 (i32.const 0) (i64.const {MAGIC}))
        (i64.store 2 (i32.const 8) (i64.const 71))
        {call("encode",2,0,64,32)}
        {call("decode",2,64,128,40)}
        (call $check (i64.eq (i64.load 2 (i32.const 136)) (i64.const 71)))
        (call $check (i64.eq (i64.load 0 (i64.const 136)) (i64.const 57)))))''')
    yield "alias", command(dict(file=alias, libraries=[(pool, "pool"), (relay, "relay")]))

    # Both modules have the same extension rights. The parent's second memory
    # contains a valid message, making accidental forwarding observable.
    child = compile_module("peer", f'''(module {IMPORTS} (memory 1) {CHECK}
        (func (export "probe")
          (i64.store (i32.const 0) (i64.const {MAGIC}))
          {call("encode", 0, 0, 64, 32)}
          {call("encode", 1, 0, 64, 32, 22)}
          {call("decode", 0xffffffff, 0, 64, 32, 22)}))''')
    parent = compile_module("parent", f'''(module {IMPORTS}
        (import "peer" "probe" (func $probe))
        (memory 1)(memory i64 1) {CHECK}
        (func (export "_start")
          (i64.store 1 (i64.const 0) (i64.const {MAGIC}))
          {call("encode", 1, 0, 64, 32)}
          (i64.store 1 (i64.const 32) (i64.const -1))
          (i64.store 1 (i64.const 64) (i64.const -1))
          (call $probe)
          (call $check (i64.eq (i64.load 1 (i64.const 32)) (i64.const -1)))
          (call $check (i64.eq (i64.load 1 (i64.const 64)) (i64.const -1)))
          {call("encode", 1, 0, 64, 32)}))''')
    flags = command(dict(file=parent, libraries=[]))
    yield "sibling", [*flags[:-2], "--ros-scene-bind", "robot", "peer",
                      "--wasm-preload-library", child, "peer", *flags[-2:]]

    # Reuse the existing catalogue-wide denial guest. A permitted parent
    # invokes the denied module with ordinary and poisoned operands.
    catalogue = json.loads((ROOT/"tools/ros_scene/interface-catalogue.json").read_text())
    rows = [row for row in catalogue["operations"] if row["implementation"] == "registered_local"]
    parent = compile_module("authorized", '''(module
        (import "uwvm_ros_v2" "abi" (func $abi (result i32)))
        (import "peer" "verify_denied" (func $verify))
        (func (export "_start")
          call $abi i32.const 2 i32.ne if unreachable end
          call $verify call $abi i32.const 2 i32.ne if unreachable end))''')
    for bits in (32, 64):
        name = f"denied-{bits}"
        child = compile_module(name, denied_guest(rows, bits, 1, "verify_denied"))
        yield name, ["--runtime-compile-threads", "1", "--runtime-llvm-jit-cache-path", "disable",
                     "--wasm-set-main-module-name", "main", *exposure(rows, "deny", "peer"),
                     "--ros-scene-create", "parent", "--ros-scene-bind", "parent", "main",
                     "--ros-scene-interface", "parent", "abi", "allow",
                     "--wasm-preload-library", child, "peer", "--run", parent]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--wide", action="store_true", help="verify real offsets above 4 GiB on a 64-bit host")
    args = parser.parse_args()
    verify_gate()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for name, flags in suite(out, args.wide):
        for mode in ("int", "aot"):
            args_list = ["--runtime-"+mode, *flags]
            result = subprocess.run([args.runtime.resolve(), *args_list], cwd=out, capture_output=True, timeout=90)
            (out/f"{name}-{mode}.log").write_bytes(result.stdout+result.stderr)
            results.append(dict(name=name, mode=mode, argv=args_list, status=result.returncode))
            print(name, mode, result.returncode)
    report = dict(vm=sha(args.runtime), cases=results)
    (out/"results.json").write_text(json.dumps(report, indent=2)+"\n")
    if any(r["status"] for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
