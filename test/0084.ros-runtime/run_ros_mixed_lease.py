#!/usr/bin/env python3
"""Alternate a shared tagged memory and private scalars in real Wasm.

Keep the loop in one Wasm function so the compiler must reason about live
reader leases on the back edge. Tag writers, calls and growth must be able
to make progress. A bad private access must trap before a later bad tag.
"""
from pathlib import Path
import argparse
import json
import subprocess

from run_ros_memory_types import CHECK, command, sha, verify_gate
from run_scene_memtag import add_private_instructions, read_uleb, uleb


def tag_second_owner(data, width):
    pos = 8
    while pos < len(data):
        size, start = read_uleb(data, pos + 1)
        if data[pos] == 5:
            # The last declared memory is shared with limits [1, 2].
            # Rebuild only those limits, leaving the first two intact.
            section = data[start:start + size]
            flags = 7 if width == 64 else 3
            if section[0] != 3 or section[-3:] != bytes([flags, 1, 2]):
                raise ValueError("unexpected memory section")
            section = section[:-3] + bytes([flags | 0x30, 16 if width == 64 else 4, 1, 2])
            return data[:pos + 1] + uleb(len(section)) + section + data[start + size:]
        pos = start + size
    raise ValueError("missing memory section")


def guest(folder, shared, private, kind):
    path = folder / f"lease-{shared}-{private}-{kind}.wasm"
    slot = "(i32.shl (i32.and (local.get $n) (i32.const 1023)) (i32.const 2))"

    def address(bits, base):
        delta = slot if bits == 32 else f"(i64.extend_i32_u {slot})"
        return f"(i{bits}.add (i{bits}.const {base}) {delta})"

    def update(idx, ptr, step):
        return f"(i32.store {idx} {ptr} (i32.add (i32.load {idx} {ptr}) (i32.const {step})))"

    tagged = 3 << (shared - 4)
    place = address(shared, tagged)
    # Even a non-zero constant displacement at the final valid word must work.
    plain = address(private, 65536 - 4096)
    tail = f"""
      (call $check (i32.eq (i32.load 0 (i{private}.const 65532)) (i32.const 12)))
      (call $check (i32.eq (i32.load 1 (i{shared}.const {tagged+4092})) (i32.const 4)))"""
    # The last instructions before the next boundary are a successful
    # shared load and a nontrapping private scalar, with no helper in between.
    tail += f"""
      (drop (i32.load 1 (i{shared}.const {tagged})))
      (i32.store 0 (i{private}.const 0) (i32.const 71))"""
    bad = f"(drop (i32.load 1 (i{shared}.const 0)))"
    status = 0
    if kind == "retag":
        # Calling a tag writer on the very same owner while holding its reader
        # would deadlock. Check that subsequent loads see the new tag.
        tail += f"""
          (call $tag (i{shared}.const 0) (i{shared}.const 4096))
          (call $check (i32.eq (i32.load 1 (i{shared}.const 4092)) (i32.const 4)))"""
    elif kind == "grow":
        tail += f"""
          (call $check (i{private}.eq (memory.grow 0 (i{private}.const 1)) (i{private}.const 1)))
          (i32.store 0 (i{private}.const 131068) (i32.const 42))
          (call $check (i{shared}.eq (memory.grow 1 (i{shared}.const 1)) (i{shared}.const 1)))
          (i32.store 1 (i{shared}.const 131068) (i32.const 82))
          (call $check (i32.eq (i32.load 0 (i{private}.const 131068)) (i32.const 42)))
          (call $check (i32.eq (i32.load 1 (i{shared}.const 131068)) (i32.const 82)))"""
    elif kind == "tag":
        tail += bad
        status = 122
    elif kind == "second-tag":
        # A different shared memory gets its own authority and shadow.
        # The first owner's tag for this offset must never admit the second.
        tail += f"(drop (i32.load 2 (i{shared}.const {tagged})))"
        status = 122
    elif kind in ("bounds-load", "bounds-store", "high"):
        # At n=1023 the final 4-byte access straddles the end by one byte.
        # A high address aliases a valid offset only if incorrectly truncated.
        ptr = address(private, 65536 - 4096 + (2**32 if kind == "high" else 1))
        action = (f"(i32.store 0 {ptr} (i32.const 123))" if kind == "bounds-store"
                  else f"(drop (i32.load 0 {ptr}))")
        tail = f"(local.set $n (i32.const 1023)) {update(1, place, 1)} {action} {bad}"
        status = 121
    else:
        raise ValueError(kind)
    wat = f"""(module
      (memory i{private} 1 2)
      (memory i{shared} 1 2 shared)
      {f"(memory i{shared} 1 2 shared)" if kind == "second-tag" else ""}
      {CHECK}
      (func $tag (param i{shared} i{shared}) unreachable)
      (func $status (result i{shared}) unreachable)
      (func (export "_start") (local $n i32)
        (call $tag (i{shared}.const {tagged}) (i{shared}.const 4096))
        (local.set $n (i32.const 4096))
        (loop $loop
          (local.set $n (i32.sub (local.get $n) (i32.const 1)))
          {update(1, place, 1)}
          {update(0, plain, 3)}
          (br_if $loop (local.get $n)))
        {tail}))"""
    src = path.with_suffix(".wat")
    src.write_text(wat)
    subprocess.run(["wat2wasm", "--enable-memory64", "--enable-multi-memory",
                    "--enable-threads", src, "-o", path], check=True)
    data = add_private_instructions(path.read_bytes(), 1, 1)
    if kind == "second-tag":
        data = tag_second_owner(data, shared)
    path.write_bytes(data)
    return dict(file=path.name, expect=status, sha256=sha(path), fault=kind, libraries=[])


def suite(folder):
    for shared in (32, 64):
        for private in (32, 64):
            for kind in ("retag", "grow", "tag", "second-tag", "bounds-load", "bounds-store", "high"):
                if kind != "high" or private == 64:
                    yield guest(folder, shared, private, kind)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    verify_gate()
    vm = args.runtime.resolve()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    runtime = sha(vm)
    for case in suite(out):
        for mode in ("int", "aot"):
            p = subprocess.run([vm, "--runtime-" + mode, *command(case)], cwd=out,
                               capture_output=True, timeout=60)
            text = p.stderr.decode(errors="replace")
            rc = case["expect"]
            ok = p.returncode == rc and not p.stdout
            if rc == 122:
                index = 2 if case["fault"] == "second-tag" else 1
                ok &= f"Memory tag mismatch in memory {index}" in text and "Exit status: 122" in text
            elif rc == 121:
                ok &= "memory access out of bounds" in text and "Exit status: 121" in text
            else:
                ok &= "[crash]" not in text
            if not ok:
                raise RuntimeError((case["file"], mode, p.returncode, text[:1200]))
            rows.append(dict(**case, mode=mode, status=p.returncode))
    if runtime != sha(vm):
        raise RuntimeError("VM changed while running")
    (out / "results.json").write_text(json.dumps(dict(runtime=runtime, cases=rows), indent=2) + "\n")
    print(len(rows), "PASS")


if __name__ == "__main__":
    main()
