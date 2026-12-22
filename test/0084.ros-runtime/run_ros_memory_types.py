#!/usr/bin/env python3
"""Exercise the actual ROS record carrier on mixed memories and WASI workers.

Use software tags by default or force the Arm MTE backend on supported Linux.
All addresses use the immediate calling module's memory index space.
"""
import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor
import re
from dataclasses import dataclass
import json
from pathlib import Path
import struct
import subprocess

from run_scene_memtag import read_uleb, uleb
from run_scene_vm import verify_gate, sha

NS = "uwvm_ros_v2.platform_extension.robot_state.v1"
PROFILE = "tesla-optimus-site-full@1.0.0"
PID, TYPE = 3985133563, 2554271266
MAGIC = int.from_bytes(struct.pack("<4sI", b"WRJ1", PID), "little")
IMPORTS = "".join(f'(import "{NS}" "wire.{op}" (func ${op} '
                  '(param i64 i32 i64 i64 i64 i64 i64)(result i32)))\n' for op in ("encode", "decode"))
CHECK = '(func $check (param i32) (if (i32.eqz (local.get 0)) (then unreachable)))\n'


@dataclass(frozen=True)
class Memory:
    width: int
    ignored: int = 0
    tagged: bool = False
    shared: bool = False
    custom: bool = False

    @property
    def size(self):
        return min(65536, 1 << (self.width - self.ignored))

    @property
    def tag_shift(self):
        return self.width - 4

    @property
    def metadata(self):
        ignored = ((1 << self.ignored) - 1) << (self.width - self.ignored)
        return ignored & ~(15 << self.tag_shift) if self.tagged else ignored

    def wat(self, index, exported=False):
        export = f'(export "m{index}") ' if exported else ''
        return f'(memory {export}i{self.width} 1 1' + (' shared)' if self.shared else ')')

    def binary(self, standard=False):
        flags = 1 | (4 if self.width == 64 else 0) | (2 if self.shared else 0)
        if standard:
            return bytes([flags, 1, 1])
        flags |= (8 if self.custom else 0) | (16 if self.ignored else 0) | (32 if self.tagged else 0)
        pages = uleb(self.size if self.custom else 1)
        return bytes([flags]) + (bytes([self.ignored]) if self.ignored else b"") + pages * 2 + (
            b"\0" if self.custom else b"")


def compile_guest(path, wat, memories, imported=False):
    """WABT only writes standard limits. Rebuild the typed memory declarations, never code."""
    src = path.with_suffix(".wat")
    src.write_text(wat)
    subprocess.run(["wat2wasm", "--enable-memory64", "--enable-threads", "--enable-multi-memory",
                    "--debug-names", src, "-o", path], check=True)
    data = path.read_bytes()
    out = bytearray(data[:8])
    at, updated = 8, 0
    while at < len(data):
        kind = data[at]
        size, start = read_uleb(data, at + 1)
        body = data[start:start + size]
        at = start + size
        if kind == 5 or (kind == 2 and imported):
            group = memories[:imported] if kind == 2 else memories[imported:]
            # All memory imports follow all function imports.
            def limits(standard):
                return b"".join(((b"\x04pool" + uleb(len(f"m{i}")) + f"m{i}".encode() + b"\x02")
                                 if kind == 2 else b"") + m.binary(standard) for i, m in enumerate(group))
            orig = limits(True)
            if not body.endswith(orig):
                raise ValueError("unexpected memory declarations")
            body = body[:-len(orig)] + limits(False)
            updated += 1
        out += bytes([kind]) + uleb(len(body)) + body
    if updated != (2 if 0 < imported < len(memories) else 1) or at != len(data):
        raise ValueError("invalid Wasm sections")
    path.write_bytes(out)


def call(op, index, source, target, length, expected=0, capacity=24, size=24):
    return (f'(call $check (i32.eq (call ${op} (i64.const {TYPE}) (i32.const {index}) '
            f'(i64.const {source}) (i64.const {size}) (i64.const {target}) (i64.const {capacity}) '
            f'(i64.const {length})) (i32.const {expected})))\n')


def record(index, mem, fault=None):
    off, end = mem.metadata, mem.size
    ptr = lambda pos: f"(i{mem.width}.const {pos})"
    store = lambda pos, v: f"(i64.store {index} {ptr(pos)} (i64.const {v}))\n"
    expect = lambda pos, v: f"(call $check (i64.eq (i64.load {index} {ptr(pos)}) (i64.const {v})))\n"
    if end < 32:
        # Even the smallest valid frame plus length word cannot fit.
        return call("encode", index, off, off, off, 22, 0)
    s = store(0, MAGIC) + store(8, index + 1) + store(16, 0)
    if end == 32:
        return s + call("encode", index, off, 0, off + 24, 90, 0) + expect(24, 24)
    out, length = end - 24, 24
    s += store(length, -1) + store(out, -1)
    if fault:
        bad = 11 << mem.tag_shift
        args = [off, off + out, off + length]
        args[("input", "output", "length").index(fault)] |= bad
        return s + call("encode", index, *args, 22)
    if mem.width == 32:
        s += call("encode", index, (1 << 32) + off, out, length, 22)
    if not mem.ignored:
        s += call("decode", index, 1 << (mem.width - 1), out, length, 22)
    # Raw pointer representations can differ and still physically overlap.
    s += call("encode", index, off, 0, length, 22)
    s += call("encode", index, off, out, off + out + 1, 22)
    s += call("encode", index, off, out + 1, length, 22)
    s += call("decode", index, off, out, end - 7, 22)
    s += expect(out, -1) + expect(length, -1) + expect(0, MAGIC)
    s += call("encode", index, off, off + out, off + length)
    s += expect(out, MAGIC) + expect(out + 8, index + 1) + expect(length, 24)
    s += store(0, -1) + call("decode", index, off + out, off, off + length)
    s += expect(0, MAGIC) + expect(8, index + 1) + expect(16, 0)
    return s


def atomic_tail(index, memory):
    """Atomic operations on the last aligned word of the selected shared memory."""
    last = memory.size - 8
    p = f"(i{memory.width}.const {memory.metadata + last})"
    byte = f"(i{memory.width}.const {memory.metadata + last + 7})"
    # Keep each marker distinct until every memory has been visited. This
    # catches an access silently falling back to a sibling with the same width.
    seed = (0x11223344 << 32) | index
    end = (0x12223344 << 32) | (index + 17)
    body = f"""
      (i64.atomic.store {index} {p} (i64.const {seed}))
      (call $check (i64.eq (i64.atomic.rmw.add {index} {p} (i64.const 1)) (i64.const {seed})))
      (call $check (i32.eq (i32.atomic.rmw.cmpxchg {index} {p} (i32.const {index+1})
        (i32.const {index+17})) (i32.const {index+1})))
      (call $check (i32.eq (i32.atomic.rmw8.add_u {index} {byte} (i32.const 1)) (i32.const 17)))
    """
    # Re-read using the normalized address and a different transfer width.
    verify = f"""
      (call $check (i32.eq (i32.atomic.load {index} (i{memory.width}.const {last})) (i32.const {index+17})))
      (call $check (i64.eq (i64.atomic.load {index} {p}) (i64.const {end})))
    """
    return body, verify


def snapshot_checks(index, mem):
    """Exercise the stack snapshot limit on both sides with valid WRJ1 frames."""
    names = b"".join(bytes([95]) + f"joint_{i:02d}".encode().ljust(95, b"x") for i in range(21))
    offset = mem.metadata
    ty = f"i{mem.width}"
    addr = lambda pos: f"({ty}.const {pos})"
    store = lambda pos: f"(i64.store {index} {addr(pos)} (i64.const -1))\n"
    expect = lambda pos, n: f"(call $check (i64.eq (i64.load {index} {addr(pos)}) (i64.const {n})))\n"
    data, checks = [], []
    for i, n in enumerate((2047, 2048, 2049)):
        frame = b"f" * (n - 24 - len(names))
        payload = struct.pack("<QQ4H", MAGIC, index + 1, 21, 0, len(frame), 0) + frame + names
        src = 256 + i * 8192
        out, word = src + n, src + 2 * n
        assert len(payload) == n and word + 8 <= mem.size
        literal = "".join(f"\\{b:02x}" for b in payload)
        data.append(f'(data (memory {index}) {addr(src)} "{literal}")')
        checks.append(store(out) + store(word))
        # Raw addresses with different ignored bits can overlap by just one byte.
        checks.append(call("encode", index, offset + src, out - 1, word, expected=22, capacity=n, size=n))
        checks.append(call("decode", index, offset + src, out, offset + word - 1, expected=22, capacity=n, size=n))
        checks.append(expect(out, -1) + expect(word, -1))
        checks.append(call("encode", index, offset + src, offset + out, offset + word, expected=90, capacity=n - 1, size=n))
        checks.append(expect(out, -1) + expect(word, n) + store(word))
        checks.append(call("decode", index, offset + src, offset + out, offset + word, capacity=n, size=n))
        checks.append(expect(word, n))
        checks.append(f"""(local.set $p {addr(n)})
        (loop $compare
          (local.set $p ({ty}.sub (local.get $p) {addr(1)}))
          (call $check (i32.eq (i32.load8_u {index} offset={src} (local.get $p))
                               (i32.load8_u {index} offset={out} (local.get $p))))
          (br_if $compare ({ty}.ne (local.get $p) {addr(0)})))""")
    fn = f'(func $snapshot{index} (local $p {ty})\n' + "".join(checks) + ')'
    return "".join(data) + fn, f'(call $snapshot{index})\n'


def make_case(folder, name, memories, imported=False, fault=None, *, snapshots=False):
    providers = []
    if imported:
        # A final memory exists in this provider but is not imported by main.
        pool = [*memories, Memory(64)]
        owner = folder / (name + "-pool.wasm")
        seed = "".join(f"\\{b:02x}" for b in struct.pack("<QQQ", MAGIC, 1, 0))
        other = f'(data (memory {len(memories)}) (i64.const 0) "{seed}")'
        compile_guest(owner, "(module " + "".join(m.wat(i, True) for i, m in enumerate(pool)) + other + ")", pool)
        providers.append([owner.name, "pool"])
        decl = "".join(f'(import "pool" "m{i}" {m.wat(i)})\n' for i, m in enumerate(memories))
    else:
        decl = "".join(m.wat(i) for i, m in enumerate(memories))
    body = "".join(record(i, m, fault if i == len(memories)-1 else None) for i, m in enumerate(memories))
    if snapshots:
        for i, m in enumerate(memories):
            declarations, check = snapshot_checks(i, m)
            decl += declarations
            body += check
    body += call("encode", len(memories), 0, 64, 32, 22)
    body += call("decode", 0xffffffff, 0, 64, 32, 22)
    for i, m in enumerate(memories):
        if m.size >= 32:
            body += f"(call $check (i64.eq (i64.load {i} (i{m.width}.const 8)) (i64.const {i+1})))\n"
    if not fault:
        tails = [atomic_tail(i, m) for i, m in enumerate(memories) if m.shared and m.size >= 8]
        body += "".join(op for op, _ in tails) + "".join(check for _, check in tails)
    file = folder / (name + ".wasm")
    compile_guest(file, '(module\n' + IMPORTS + decl + CHECK + '(func (export "_start")\n' + body + '))',
                  memories, len(memories) if imported else 0)
    return dict(file=file.name, libraries=providers, memories=[vars(m) for m in memories],
                expect=122 if fault else 0, fault=fault)


def cases(folder):
    for shared in (False, True):
        for tagged in (False, True):
            # Mix widths and ignored-bit counts in the same module. Custom
            # one-byte pages are needed when fewer than 16 address bits remain.
            layouts = [Memory(w, n, tagged, shared, w-n < 16) for w in (32, 64)
                       for n in range(4 if tagged else 0, w)]
            for first in range(0, len(layouts), 8):
                yield make_case(folder, f"limits-{int(shared)}-{int(tagged)}-{first}", layouts[first:first+8])
    mixed = [Memory(32), Memory(64, shared=True), Memory(32, 5), Memory(64, 16, True, True),
             Memory(32, 4, True), Memory(64, 11), Memory(32, custom=True), Memory(64, custom=True)]
    for imported in (False, True):
        yield make_case(folder, "mixed-" + str(int(imported)), mixed, imported, snapshots=True)
        # One shared tagged owner plus private siblings can retain the JIT
        # reader, regardless of index. A second shared owner must not reuse it.
        small = Memory(32, 7, True, True)
        wide = Memory(64, 16, True, True)
        for index, layout in enumerate(([Memory(32), wide], [Memory(64), small],
                                        [wide, Memory(32)], [small, wide, Memory(64)])):
            yield make_case(folder, f"lease-{int(imported)}-{index}", layout, imported)
        for w in (32, 64):
            for fault in ("input", "output", "length"):
                yield make_case(folder, f"tag-{int(imported)}-{w}-{fault}",
                                [Memory(96-w), Memory(w, 4 if w == 32 else 16, True, imported)], imported, fault)


class ArmMemory(Memory):
    @property
    def tag_shift(self):
        # In the direct layout bits 59:56 carry the logical tag. The upper
        # nibble remains ordinary ignored metadata and must not affect it.
        return self.width - (8 if self.ignored >= 8 else 4)


def arm_mte_cases(folder, *, workers_only=False):
    if not workers_only:
        for imported in (False, True):
            for shared in (False, True):
                for width in (32, 64):
                    for adm in (4, 7, 8, 16):
                        tagged = ArmMemory(width, adm, True, shared, adm == 16)
                        name = f"arm-{int(imported)}-{int(shared)}-{width}-{adm}"
                        for fault in (None, "input", "output", "length"):
                            yield make_case(folder, f"{name}-{fault or 'ok'}", [Memory(96-width), tagged],
                                            imported, fault, snapshots=fault is None)
        yield from atomic_faults(folder, ArmMemory)
    for width in (32, 64):
        for adm in (4, 7, 8, 16):
            for second, shared in ((False, True), (True, True), (True, False)):
                yield workers(folder, ArmMemory(width, adm, True, shared), second)


def command(case, backend="software"):
    result = ["--runtime-compile-threads", "1", "--runtime-llvm-jit-cache-path", "disable",
              "--wasm-policy-global", "parser.threads", "on",
              "--wasm-policy-global", "parser.custom-page-sizes", "on",
              "--wasm-policy-global", "runtime.memtag-backend", backend,
              "--runtime-memtag-mode", "sync", "--debug-fault-action", "exit",
              "--wasm-set-main-module-name", "main", "--ros-scene-create", "robot",
              "--ros-scene-bind", "robot", "main", "--ros-scene", "robot", "platform_extension", NS, "enable",
              "--ros-scene", "robot", "platform_extension.version", NS, PROFILE]
    for path, module in case["libraries"]:
        result += ["--wasm-preload-library", path, module]
    return result + (thread_flags() if "calls" in case else []) + ["--run", case["file"]]


def workers(folder, mem, second, calls=64):
    """Both worker lifetimes overlap. Slot ownership transfers only at atomic barriers."""
    main = Memory(32, shared=True) if second else mem
    idx = int(second)
    name = f"workers-{mem.width}-{mem.ignored}-{int(mem.tagged)}-{idx}-{int(mem.shared)}"
    owner = folder / (name + "-pool.wasm")
    compile_guest(owner, f"(module {main.wat(0, True)})", [main])
    # The bootstrap import is the one shared by separate WASI instances.
    # A locally defined secondary is instantiated independently in each child.
    word = f"i{main.width}"
    addr = lambda n: f"({word}.const {n})"
    widen = lambda x: x if mem.width == 64 else f"(i32.wrap_i64 {x})"
    at = lambda n: f"(i64.add (local.get $offset) (i64.const {n}))"
    raw = lambda n: f"(i64.or {at(n)} (i64.const {mem.metadata}))"
    def invoke(fn, src, dst):
        return (f"(call $check (i32.eqz (call ${fn} (i64.const {TYPE}) (i32.const {idx}) {raw(src)} "
                f"(i64.const 24) {raw(dst)} (i64.const 24) {raw(72)})))")
    def store(n, value):
        return f"(i64.store {idx} {widen(at(n))} {value})"
    def verify(n, value):
        return f"(call $check (i64.eq (i64.load {idx} {widen(at(n))}) {value}))"
    def arrive(p):
        return f"""(drop (i32.atomic.rmw.add {addr(p)} (i32.const 1)))
         (drop (memory.atomic.notify {addr(p)} (i32.const 2)))"""
    def wait(p, goal):
        return f"(call $wait {addr(p)} (i32.const {goal}))"
    # AOT can compile a child after the other child has already arrived.
    # Wait for an actual notification, with the per-process deadline as the
    # only timer. The compare-and-wait handles notification before enqueue.
    code = f'''(module
    {IMPORTS}
    (import "wasi" "thread-spawn" (func $spawn (param i32) (result i32)))
    (import "wasi_snapshot_preview1" "proc_exit" (func $exit (param i32)))
    (import "pool" "m0" {main.wat(0)})
    {mem.wat(1) if second else ""}
    (export "memory" (memory 0))
    {CHECK}
    (func $wait (param $p {word}) (param $goal i32) (local $seen i32)
      (loop $retry
        (local.set $seen (i32.atomic.load (local.get $p)))
        (if (i32.eq (local.get $seen) (local.get $goal)) (then return))
        (call $check (i32.lt_u (local.get $seen) (local.get $goal)))
        (drop (memory.atomic.wait32 (local.get $p) (local.get $seen) (i64.const -1)))
        (br $retry)))
    (func (export "wasi_thread_start") (param $tid i32) (param $arg i32)
      (local $offset i64) (local $tick i64) (local $value i64)
      (local.set $offset (i64.add (i64.const 1024) (i64.shl (i64.extend_i32_u (local.get $arg)) (i64.const 8))))
      {arrive(0)} {wait(4, 1)}
      (loop $repeat
        (local.set $tick (i64.add (local.get $tick) (i64.const 1)))
        (local.set $value (i64.add (local.get $offset) (local.get $tick)))
        {store(0, f"(i64.const {MAGIC})")} {store(8, "(local.get $value)")} {store(16, "(i64.const 0)")}
        {invoke("encode",0,24)} {verify(72,"(i64.const 24)")} {verify(32,"(local.get $value)")}
        {invoke("decode",24,48)} {verify(48,f"(i64.const {MAGIC})")} {verify(56,"(local.get $value)")}
        (drop (i32.atomic.rmw.add {addr(12)} (i32.const 1)))
        (br_if $repeat (i64.lt_u (local.get $tick) (i64.const {calls}))))
      {arrive(8)})
    (func (export "_start") (local $a i32) (local $b i32)
      (local.set $a (call $spawn (i32.const 0)))
      (local.set $b (call $spawn (i32.const 1)))
      (call $check (i32.gt_s (local.get $a) (i32.const 0)))
      (call $check (i32.gt_s (local.get $b) (i32.const 0)))
      (call $check (i32.ne (local.get $a) (local.get $b)))
      {wait(0,2)}
      (i32.atomic.store {addr(4)} (i32.const 1))
      (drop (memory.atomic.notify {addr(4)} (i32.const 2)))
      {wait(8,2)}
      (call $check (i32.eq (i32.atomic.load {addr(12)}) (i32.const {2*calls})))
      (call $exit (i32.const 37)) unreachable))'''
    file = folder / (name + ".wasm")
    compile_guest(file, code, [main] if not second else [main, mem], True)
    return dict(file=file.name, libraries=[[owner.name, "pool"]], expect=37, fault=None,
                memories=[vars(main)] + ([vars(mem)] if second else []), calls=4*calls)

def thread_flags():
    return ["--wasi-threads", "3", "3", "1048576", "16777216", "67108864", "131072",
            "--wasip1-single-create", "main", "--wasip1-single-enable", "main",
            "--wasip1-single-interface", "main", "proc_exit", "allow",
            "--wasip1-single-grant", "main", "proc-exit", "--wasithread-single-create", "main",
            "--wasithread-single-enable", "main", "--wasithread-single-interface", "main", "thread-spawn", "allow"]


def atomic_faults(folder, memory_type=Memory):
    # First acquire a reader on memory 1. Neither a stale lease nor truncation
    # to the native pointer width can authorize the second access.
    for width, ignored in [(32, 7), (64, 16)]:
        mem = memory_type(width, ignored, True, True)
        layout = [Memory(32), mem]
        faults = [("unaligned", 1), ("bounds", mem.size), ("tag", 3 << mem.tag_shift)]
        if width == 64:
            faults.append(("high", 1 << 32))
        for fault, offset in faults:
            for operation in ("load", "store"):
                name = f"atomic-{width}-{operation}-{fault}"
                pointer = f"(i{width}.const {offset | mem.metadata})"
                access = (f"(drop (i64.atomic.load 1 {pointer}))" if operation == "load"
                          else f"(i64.atomic.store 1 {pointer} (i64.const 91))")
                wat = f"""(module {layout[0].wat(0)} {mem.wat(1)}
                  (func (export "_start")
                    (drop (i32.atomic.rmw.add 1 (i{width}.const 16) (i32.const 1)))
                    {access}))"""
                file = folder / (name + ".wasm")
                compile_guest(file, wat, layout)
                yield dict(file=file.name, libraries=[], memories=[vars(m) for m in layout],
                           expect=122 if fault == "tag" else 121, fault=fault)


def suite(folder, *, workers_only=False):
    if not workers_only:
        yield from cases(folder)
        yield from atomic_faults(folder)
    for width in (32, 64):
        for n, tagged in [(0, False), (7, False), (4, True), (12 if width == 32 else 16, True)]:
            for second, shared in [(False, True), (True, True), (True, False)]:
                yield workers(folder, Memory(width, n, tagged, shared), second)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backend", choices=("software", "arm-mte"), default="software")
    parser.add_argument("--qemu-user", type=Path, help="Linux user-mode QEMU executable")
    parser.add_argument("--qemu-prefix", type=Path, help="target loader and libraries for QEMU -L")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--runtime-timeout", type=int, help="seconds per engine, including compilation")
    parser.add_argument("--checkpoint-dir", type=Path, help="reuse successful cases from a trusted local run with identical inputs")
    parser.add_argument("--workers-only", action="store_true", help="run only the WASI multi-threaded cases")
    args = parser.parse_args()
    verify_gate()
    if args.jobs < 1 or bool(args.qemu_user) != bool(args.qemu_prefix):
        parser.error("use positive --jobs and supply both QEMU arguments together")
    if args.runtime_timeout is not None and args.runtime_timeout < 1:
        parser.error("--runtime-timeout must be positive")
    timeout = args.runtime_timeout or (1200 if args.qemu_user else 120)
    runtime, out = args.runtime.resolve(), args.output.resolve()
    runner = []
    emulator = None
    if args.qemu_user:
        qemu = args.qemu_user.resolve(strict=True)
        runner = [qemu, "-L", args.qemu_prefix.resolve(strict=True), "-cpu", "max"]
        emulator = dict(mode="linux-user", cpu="max", binary=sha(qemu))
        if args.backend == "arm-mte":
            # Query the guest loader, not Python's x86 auxiliary vector. The VM
            # must additionally observe synchronous MTE faults below.
            probe = subprocess.run([*runner, "-E", "LD_SHOW_AUXV=1", runtime, "--version"],
                                   capture_output=True, timeout=120, check=True)
            aux = probe.stdout + probe.stderr
            caps = re.search(rb"(?m)^AT_HWCAP2:\s+(0x[0-9a-fA-F]+)\s*$", aux)
            if (not re.search(rb"(?m)^AT_PLATFORM:\s+aarch64\s*$", aux) or not caps
                    or not int(caps[1], 16) & (1 << 18)):
                parser.error("QEMU guest must report AArch64 HWCAP2_MTE")
            emulator["hwcap2"] = caps[1].decode()
    elif args.backend == "arm-mte":
        import ctypes
        import platform
        # Linux arm64 AT_HWCAP2 / HWCAP2_MTE. This checks guest capabilities.
        # Record separately whether Linux itself ran on metal or in a VM.
        if (platform.system() != "Linux" or platform.machine() != "aarch64"
                or not (ctypes.CDLL(None).getauxval(26) & (1 << 18))):
            parser.error("--backend arm-mte requires Linux AArch64 with HWCAP2_MTE")
    out.mkdir(parents=True, exist_ok=False)
    report = dict(runtime=sha(runtime), source=sha(__file__), backend=args.backend, cases=[], complete=False)
    generate = arm_mte_cases if args.backend == "arm-mte" else suite
    if emulator:
        report["emulator"] = emulator
    cases = list(generate(out, workers_only=args.workers_only))
    if args.workers_only:
        report["subset"] = "workers"
    files = {case["file"] for case in cases}
    if not files or len(files) != len(cases):
        raise ValueError("duplicate or empty memory test corpus")
    for case in cases:
        files.update(name for name, _ in case["libraries"])
    digests = {name: sha(out / name) for name in sorted(files)}
    report["inputs"] = digests
    report["runtime_timeout"] = timeout

    checkpoints = args.checkpoint_dir
    if checkpoints:
        # Rebuild the corpus on every run. A different VM, runner, backend,
        # QEMU, library or guest image gets its own set of receipts.
        identity = dict(report, prefix=str(args.qemu_prefix), runner=list(map(str, runner)))
        token = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        checkpoints = checkpoints.resolve() / token
        checkpoints.mkdir(parents=True, exist_ok=True)

    def execute(case):
        results = []
        for mode in ("int", "aot"):
            verify_gate()
            argv = [*runner, runtime, "--runtime-" + mode, *command(case, args.backend)]
            checkpoint = checkpoints / (case["file"] + "." + mode + ".json") if checkpoints else None
            cached = None
            if checkpoint and checkpoint.is_file():
                try:
                    saved = json.loads(checkpoint.read_bytes())
                    if (saved["argv"] == list(map(str, argv)) and saved["status"] == case["expect"]
                            and type(saved["status"]) is int and isinstance(saved["stderr"], str)):
                        cached = subprocess.CompletedProcess(argv, saved["status"], stderr=saved["stderr"].encode())
                except (KeyError, ValueError, TypeError):
                    pass
            try:
                run = cached or subprocess.run(argv, cwd=out, timeout=timeout, capture_output=True)
            except subprocess.TimeoutExpired:
                results.append(dict(**case, mode=mode, sha256=digests[case["file"]], status=None, passed=False,
                                    diagnostic=f"VM execution timed out after {timeout}s"))
                continue
            error = run.stderr.decode(errors="replace")
            passed = run.returncode == case["expect"]
            if case["expect"] == 122:
                if args.backend == "arm-mte" and case["fault"] == "tag":
                    # A direct atomic instruction faults synchronously in the
                    # kernel. The host interface emits a separate diagnostic.
                    passed &= "Reason: synchronous hardware memory tag mismatch\n" in error
                    passed &= "Memory index: 1\n" in error
                else:
                    passed &= "Memory tag mismatch in memory 1" in error
                passed &= "[crash] memory-protection" in error and "Exit status: 122" in error
            elif case["expect"] == 121:
                reason = ("unaligned atomic memory access" if case["fault"] == "unaligned"
                          else "memory access out of bounds")
                passed &= reason in error and "Exit status: 121" in error
            row = dict(**case, mode=mode, sha256=digests[case["file"]], status=run.returncode, passed=passed)
            if not passed:
                row["diagnostic"] = error[:1500]
                if checkpoint and cached:
                    checkpoint.unlink()
            elif checkpoint and not cached:
                # Keep the diagnostic so tag, alignment and bounds checks run
                # again when resuming. Never cache a failure or a timeout.
                temp = checkpoint.with_suffix(".partial")
                temp.write_text(json.dumps(dict(argv=list(map(str, argv)), status=run.returncode, stderr=error)))
                temp.replace(checkpoint)
            if checkpoint:
                row["reused"] = cached is not None
            results.append(row)
        return results

    with ThreadPoolExecutor(args.jobs) as pool:
        for pair in pool.map(execute, cases):
            report["cases"].extend(pair)
            print(pair[0]["file"], *(r["status"] for r in pair),
                  "PASS" if all(r["passed"] for r in pair) else "FAIL", flush=True)
    failed = [row for row in report["cases"] if not row["passed"]]
    report["complete"] = (not failed and report["runtime"] == sha(runtime) and report["source"] == sha(__file__)
                          and (not emulator or emulator["binary"] == sha(qemu))
                          and all(sha(out / name) == digest for name, digest in digests.items()))
    (out/"results.json").write_text(json.dumps(report, indent=2) + "\n")
    if failed:
        first = failed[0]
        raise RuntimeError((len(failed), first["file"], first["mode"], first["status"], first["diagnostic"]))
    if not report["complete"]:
        raise RuntimeError("inputs changed")
    print(len(report["cases"]), "PASS")


if __name__ == "__main__":
    main()
