"""Wasm guest with exact-frame assertions for a provisioned WROS endpoint."""
import struct
import time

from run_module_security_vm import Fixture


def guest(namespace, alias, request, response, *, feedback=False):
    g = Fixture(["driver.connect", "driver.submit", "driver.result", "driver.disconnect"])
    g.open_import = True
    cap = g.open(alias)
    submit = "feedback.submit" if feedback else "command.submit"
    other = "command.submit" if feedback else "feedback.submit"
    take = "feedback.take" if feedback else "command.result"
    for name in (submit, other, take):
        g.extra_imports.append(f'(import "{namespace}" "{name}" (func ${name} (param i64 i32 i64 i64 i64 i64 i64)(result i32)))')

    def invoke(name, data, expected=0):
        pos = g.blob(data)
        label = "poll" + str(len(g.extra_functions))
        g.extra_functions.append(f"""(func ${label} (local $s i32) block $done loop $again
            {cap} i32.const 0 i64.const {pos} i64.const {len(data)}
            i64.const 16384 i64.const 4112 i64.const 1024 call ${name}
            local.tee $s i32.const 11 i32.ne br_if $done br $again end end
            local.get $s i32.const {expected} i32.ne if unreachable end)""")
        g.body.append("call $" + label)

    invoke("driver.connect", b"")
    deadline = time.monotonic_ns() + 60_000_000_000
    frame = struct.pack("<QQQ", 1, deadline, len(request)) + request
    # Neither a truncated field nor the wrong direction may reach the transport.
    invoke(submit, struct.pack("<QQQ", 1, deadline, 2) + b"\0\x80", 22)
    invoke(other, frame, 13)
    invoke(submit, frame)
    invoke(take, struct.pack("<Q", 1))
    g.equal(g.word(16384), 0)
    g.equal(g.word(16392), len(response))
    for i, byte in enumerate(response):
        g.body.append(f"i32.const {16400+i} i32.load8_u $work i32.const {byte} i32.ne if unreachable end")
    invoke("driver.disconnect", b"")
    g.extra_imports.append('(import "wasi_snapshot_preview1" "fd_read" (func $barrier (param i32 i32 i32 i32)(result i32)))')
    g.body.append("i32.const 64000 i32.const 64100 i32.store $work i32.const 64004 i32.const 1 i32.store $work "
                  "i32.const 0 i32.const 64000 i32.const 1 i32.const 64110 call $barrier drop")
    return g.render()
