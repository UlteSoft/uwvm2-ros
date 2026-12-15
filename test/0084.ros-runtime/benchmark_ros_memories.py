"""Time identical, verified memory kernels and real wire calls inside a warm guest.

Wasmtime is used only for kernels it can execute. Neither ADM nor the private
WROS imports are emulated. Pass a second WROS binary to compare those paths.
"""
import argparse
import json
from pathlib import Path
import statistics
import struct
import subprocess

from run_ros_memory_types import (Memory, CHECK, IMPORTS, MAGIC, TYPE,
                                  command, compile_guest, sha, verify_gate)

CASES = {
    "32": Memory(32), "64": Memory(64),
    "32-byte": Memory(32, custom=True), "64-byte": Memory(64, custom=True),
    "32-shared": Memory(32, shared=True), "64-shared": Memory(64, shared=True),
    "32-adm7": Memory(32, 7), "32-mte": Memory(32, 7, True),
    "64-adm16": Memory(64, 16), "64-mte": Memory(64, 16, True),
    "32-shared-adm7": Memory(32, 7, shared=True),
    "64-shared-adm16": Memory(64, 16, shared=True),
    "32-shared-mte": Memory(32, 7, True, True),
    "64-shared-mte": Memory(64, 16, True, True),
    "32-shared-byte": Memory(32, shared=True, custom=True),
    "64-shared-byte": Memory(64, shared=True, custom=True),
}
RIGHTS = """--wasip1-single-create main --wasip1-single-enable main
--wasip1-single-noinherit-system-environment main --wasip1-single-interface main clock_time_get allow
--wasip1-single-interface main fd_write allow --wasip1-single-grant main monotonic-clock
--wasip1-single-grant main stdout.write""".split()


def build(path, m, secondary, kind, batches, scale, frame, passes=None, *, thread_clock=False):
    idx = int(secondary)
    mem = ([Memory(32)] if idx else []) + [m]
    main = mem[0].width
    addr = lambda p: f"(i{m.width}.const {m.metadata+p})"
    base = lambda p: f"(i{main}.const {p})"
    load = lambda p: f"(i64.load {idx} {addr(p)})"
    data = ""
    wire = kind == "wire"
    if wire:
        size = len(frame)
        if not 24 <= size <= 16000:
            raise ValueError("invalid WRJ1 benchmark frame size")
        count = scale * (16000 if size == 24 else 4000)
        literal = "".join(f"\\{x:02x}" for x in frame)
        data = f'(data (memory {idx}) (i{m.width}.const 256) "{literal}")'
        op = f"""(call $check (i32.eqz (call $encode (i64.const {TYPE}) (i32.const {idx})
                   (i64.const {m.metadata+256})(i64.const {size})(i64.const {m.metadata+20000})
                   (i64.const {size})(i64.const {m.metadata+128}))))"""
        off = "(i64.extend_i32_u (local.get $j))" if m.width == 64 else "(local.get $j)"
        check = f"""(call $check (i64.eq {load(128)} (i64.const {size})))
        (local.set $j (i32.const 0))
        (loop $verify
          (call $check (i32.eq (i32.load8_u {idx} offset=256 {off}) (i32.load8_u {idx} offset=20000 {off})))
          (br_if $verify (i32.lt_u (local.tee $j (i32.add (local.get $j) (i32.const 1))) (i32.const {size}))))"""
    else:
        atomic = kind.startswith(("rmw", "atomic"))
        width = 64 if kind.endswith("64") else 32
        count = 4096 * (passes or (128 if atomic else 1024)) * scale
        # Touch every slot exactly once per pass. The result check covers both
        # memories and executes outside the measured region, including for RMW.
        step = 3 if width == 64 else 2
        offset32 = f"(i32.add (i32.const 256) (i32.shl (i32.and (local.get $n) (i32.const 4095)) (i32.const {step})))"
        offset = f"(i64.extend_i32_u {offset32})" if m.width == 64 else offset32
        access = f"i{width}" + (".atomic" if atomic else "")
        ptr = "(local.get $p)"
        op = f"(local.set $p (i{m.width}.or {addr(0)} {offset}))"
        if kind.startswith("rmw"):
            op += f"(drop ({access}.rmw.add {idx} {ptr} (i{width}.const 1)))"
        else:
            op += f"({access}.store {idx} {ptr} (i{width}.add ({access}.load {idx} {ptr}) (i{width}.const 1)))"
        expect = f"(i32.mul (i32.add (local.get $i) (i32.const 2)) (i32.const {count//4096}))"
        if width == 64:
            expect = f"(i64.extend_i32_u {expect})"
        proof = f"(call $check (i{width}.eq ({access}.load {idx} {offset}) {expect}))"
        if kind == "mixed":
            # A second, independent update to private memory 0 per iteration.
            op += f"(i32.store 0 {offset32} (i32.add (i32.load 0 {offset32}) (i32.const 3)))"
            proof += f"(call $check (i32.eq (i32.load 0 {offset32}) (i32.mul {expect} (i32.const 3))))"
        check = f"""(local.set $j (i32.const 4096))
        (loop $verify
          (local.set $n (local.tee $j (i32.sub (local.get $j) (i32.const 1))))
          {proof}
          (br_if $verify (local.get $j)))"""
    if count > 0xffffffff or (not wire and (batches+1) * (count//4096) > 0xffffffff):
        raise ValueError("benchmark counter exceeds the i32 range")
    wat = f"""(module
    (import "wasi_snapshot_preview1" "clock_time_get" (func $now (param i32 i64 i32)(result i32)))
    (import "wasi_snapshot_preview1" "fd_write" (func $write (param i32 i32 i32 i32)(result i32)))
    {IMPORTS if wire else ""}
    {"".join(x.wat(i) for i,x in enumerate(mem))}(export "memory" (memory 0))
    {data} {CHECK}
    (func $run (local $n i32)(local $p i{m.width})
      (local.set $n (i32.const {count}))
      (loop $work {op}
        (br_if $work (local.tee $n (i32.sub (local.get $n) (i32.const 1))))))
    (func (export "_start")(local $i i32)(local $j i32)(local $n i32)
      (call $run)
      (loop $batch
        (if (call $now (i32.const {3 if thread_clock else 1})(i64.const 1)(i32.const 0)) (then unreachable))
        (call $run)
        (if (call $now (i32.const {3 if thread_clock else 1})(i64.const 1)(i32.const 8)) (then unreachable))
        {check}
        (i64.store {base(16)} (i64.sub (i64.load {base(8)}) (i64.load {base(0)})))
        (i32.store {base(64)} (i32.const 16))(i32.store {base(68)} (i32.const 8))
        (if (call $write (i32.const 1)(i32.const 64)(i32.const 1)(i32.const 72)) (then unreachable))
        (br_if $batch (i32.lt_u (local.tee $i (i32.add (local.get $i) (i32.const 1))) (i32.const {batches}))))))"""
    compile_guest(path, wat, mem)
    return count


def run_command(runtime, path, wasmtime=False, *, thread_clock=False):
    if wasmtime:
        return [runtime, 'run', '-C', 'cache=n', '-W',
                'memory64=y,multi-memory=y,custom-page-sizes=y,threads=y,shared-memory=y', path]
    flags = command(dict(libraries=[], file=path))
    grants = ["thread-clock" if thread_clock and word == "monotonic-clock" else word for word in RIGHTS]
    return [runtime, '--runtime-aot', *flags[:-2], *grants, *flags[-2:]]


def measure(args, name, memory, secondary, kind):
    wire = kind == "wire"
    case = kind + str(int(secondary)) + '-' + name
    if args.only and case not in args.only:
        return
    path = args.output / (case + '.wasm')
    frame = args.frame.read_bytes() if args.frame else MAGIC.to_bytes(8, "little") + bytes(16)
    count = build(path, memory, secondary, kind, args.batches, args.scale, frame, args.passes, thread_clock=args.thread_clock)
    cmds = {'vm': run_command(args.runtime, path, thread_clock=args.thread_clock)}
    if not wire and not memory.ignored and args.wasmtime:
        cmds['wasmtime'] = run_command(args.wasmtime, path, True)
    if args.before:
        cmds['before'] = run_command(args.before, path, thread_clock=args.thread_clock)
    if args.generate:
        import shlex
        print(shlex.join(map(str, cmds['vm'])))
        return
    samples = {k: [] for k in cmds}
    order = list(cmds)
    for _ in range(args.rounds):
        # Balance ordering effects from scheduling, cache and frequency changes.
        for key in [*order, *reversed(order)]:
            out = subprocess.check_output(cmds[key], timeout=180)
            values = struct.unpack(f'<{args.batches}Q', out)
            assert min(values) > 0
            samples[key].extend(round(t/count, 5) for t in values)
        order = order[1:] + order[:1]
    medians = {k: round(statistics.median(v), 4) for k, v in samples.items()}
    print(json.dumps(dict(case=case, clock="thread" if args.thread_clock else "monotonic", wasm=sha(path), frame_bytes=len(frame) if wire else 0, ops=count, rounds=args.rounds, median_ns=medians, ns=samples)), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('runtime', 'output', 'wasmtime', 'before'):
        parser.add_argument('--'+key, type=Path, required=key in ('runtime', 'output'))
    parser.add_argument('--thread-clock', action='store_true',
                        help='UWVM repeat using CPU time for the calling thread under scheduler contention')
    parser.add_argument('--batches', type=int, default=11)
    parser.add_argument('--passes', type=int, help='sweeps of 4096 slots per kernel batch, before scaling')
    parser.add_argument('--rounds', type=int, default=1, help='forward/reverse process pairs per engine')
    parser.add_argument('--scale', type=int, default=1)
    parser.add_argument('--frame', type=Path, help="time only wire.encode using this canonical profile frame")
    parser.add_argument('--generate', action='store_true')
    parser.add_argument('--kind', nargs='+', choices=('kernel', 'mixed', 'atomic32', 'atomic64', 'rmw32', 'rmw64', 'wire'))
    parser.add_argument('--only', nargs='+')
    args = parser.parse_args()
    verify_gate()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.thread_clock and args.wasmtime:
        parser.error("use the default monotonic clock for cross-runtime comparisons")
    if args.passes is not None and args.passes <= 0:
        parser.error("positive passes required")
    if min(args.batches, args.scale, args.rounds) <= 0:
        parser.error("positive batches, scale and rounds required")
    if args.frame and args.kind and args.kind != ["wire"]:
        parser.error("--frame is for wire only")
    for kind in args.kind or (("wire",) if args.frame else
                              ("kernel", "mixed", "atomic32", "atomic64", "rmw32", "rmw64", "wire")):
        for secondary in (False, True):
            if kind == "mixed" and not secondary:
                continue
            for name, memory in CASES.items():
                if kind.startswith(("atomic", "rmw")) and not memory.shared:
                    continue
                measure(args, name, memory, secondary, kind)
