#!/usr/bin/env python3
"""Check language-neutral SDK memory declarations with real VM calls."""
import argparse
import json
from pathlib import Path
import struct
import subprocess
import sys

from run_ros_memory_types import CHECK, IMPORTS, MAGIC, call, command, sha, verify_gate


def suite(folder, sdk):
    tool = sdk / "tools/secondary_memories.py"
    data = folder/"request.bin"
    data.write_bytes(struct.pack("<QQQ", MAGIC, 53, 0))
    specs = [(32, 0, 0, 16, 1, 2), (64, 0, 0, 0, 256, 512),
             (32, 4, 3, 16, 1, 1), (64, 16, 1, 16, 1, 2)]

    def compile_guest(label, wat):
        wasm = folder/(label + ".wasm")
        src = wasm.with_suffix(".wat")
        src.write_text(wat)
        subprocess.run(["wat2wasm", "--enable-memory64", "--enable-multi-memory", src, "-o", wasm],
                       check=True)
        return wasm

    def add(guest, dest, geometry, init, valid=True):
        args = [sys.executable, tool, guest, "-o", dest]
        for row in geometry:
            args.extend(["--secondary-memory", *map(str, row)])
        for idx, offset in init:
            args.extend(["--init", str(idx), str(offset), data])
        result = subprocess.run(args, capture_output=True, timeout=30)
        if valid and result.returncode:
            raise RuntimeError(result.stderr.decode())
        if not valid and (result.returncode != 2 or dest.exists() or b"error:" not in result.stderr):
            raise AssertionError((args, result.returncode, result.stderr))

    for bits in (32, 64):
        for imported in (False, True):
            label = f"postlink-{bits}-{int(imported)}"
            decl = f"(memory i{bits} 1 1)"
            libraries = []
            if imported:
                pool = compile_guest("pool-" + label, f'(module {decl} (export "heap" (memory 0)))')
                decl = f'(import "pool" "heap" {decl})'
                libraries.append((pool.name, "pool"))
            # The original frontend does not need any multi-memory instructions.
            # A passive segment exercises data-count maintenance. A memory-0
            # canary catches accidental fallback even for imported WASI heaps.
            body = ""
            for i in range(1, len(specs) + 1):
                body += call("encode", i, 64, 128, 96)
                body += call("decode", i, 128, 160, 104)
                body += call("encode", i, 160, 192, 112)
            body += call("encode", len(specs) + 1, 64, 128, 96, 22)
            body += call("encode", 1, 2**32 + 64, 128, 96, 22)
            body += call("encode", 2, 64, 240, 96, 22)
            guest = compile_guest(label + "-in", f'''(module {IMPORTS} {decl} {CHECK}
              (export "memory" (memory 0))
              (data $passive "x")
              (func (export "_start")
                (data.drop $passive)
                (i64.store (i{bits}.const 96) (i64.const -1))
                {body}
                (call $check (i64.eq (i64.load (i{bits}.const 96)) (i64.const -1)))))''')
            target = folder/(label+".wasm")
            if target.exists():
                target.unlink()
            add(guest, target, specs, [(i, 64) for i in range(1, len(specs)+1)])
            invalid = folder/(label+"-invalid.wasm")
            for spec, init in [([(32, 0, 1, 16, 1, 2)], []), ([(64, 16, 4, 16, 1, 2)], []),
                               ([(64, 16, 0, 4, 1, 2)], []), ([(32, 4, 0, 16, 1, 65536)], []),
                               (specs, [(0, 64)]), (specs, [(5, 64)]), (specs, [(2, 233)])]:
                add(guest, invalid, spec, init, False)
            add(target, invalid, specs, [], False)
            yield label, command(dict(file=target.name, libraries=libraries))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("runtime", "output", "sdk"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    verify_gate()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for name, flags in suite(out, args.sdk.resolve()):
        for mode in ("int", "aot"):
            cmd = ["--runtime-" + mode, *flags]
            result = subprocess.run([args.runtime.resolve(), *cmd], cwd=out, capture_output=True, timeout=90)
            (out/f"{name}-{mode}.log").write_bytes(result.stdout+result.stderr)
            results.append(dict(name=name, mode=mode, argv=cmd, status=result.returncode))
            print(name, mode, result.returncode, flush=True)
    (out/"results.json").write_text(json.dumps(dict(vm=sha(args.runtime), cases=results), indent=2)+"\n")
    if any(r["status"] for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
