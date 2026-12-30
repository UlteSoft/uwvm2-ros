"""Exercise the opt-in clock transport through real WASIp1 memory32/64 imports."""

import argparse
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time


def module(width, body):
    suffix = "_wasm64" if width == 64 else ""
    ptr = f"i{width}"
    return f"""(module
      (import "wasi_snapshot_preview1" "clock_time_get{suffix}" (func $now (param i32 i64 {ptr}) (result i32)))
      (import "wasi_snapshot_preview1" "clock_res_get{suffix}" (func $res (param i32 {ptr}) (result i32)))
      (import "wasi_snapshot_preview1" "poll_oneoff{suffix}" (func $poll (param {ptr} {ptr} {ptr} {ptr}) (result i32)))
      (memory (export "memory") 1)
      (func $eq (param i32 i32) local.get 0 local.get 1 i32.ne if unreachable end)
      (func $expect (param i32 i64) local.get 0 i64.load local.get 1 i64.ne if unreachable end)
      (func $read (param i32) (result i32) local.get 0 i64.const 0 {ptr}.const 256 call $now)
      (func $wait (param {ptr}) (result i32)
        {ptr}.const 0 {ptr}.const 320 local.get 0 {ptr}.const 512 call $poll)
      (func (export "_start")
        {body.replace("ptr.", ptr + ".")}
      ))"""


def execute(runtime, folder, width, body, replies, *, grants=(), limits=(), engine=None, origin=None):
    guest = folder / "clock.wasm"
    wat = guest.with_suffix(".wat")
    wat.write_text(module(width, body))
    subprocess.run(["wat2wasm", wat, "-o", guest], check=True)
    cmd = [runtime, "--wasm-set-main-module-name", "main",
           "--wasip1-single-create", "main", "--wasip1-single-enable", "main"]
    if engine:
        cmd += [f"--runtime-{engine}"]
    for api in ("clock_time_get", "clock_res_get", "poll_oneoff"):
        cmd += ["--wasip1-single-interface", "main", api + ("_wasm64" if width == 64 else ""), "allow"]
    for grant in grants:
        cmd += ["--wasip1-single-grant", "main", grant]
    for key, value in limits:
        cmd += ["--wasip1-single-limit", "main", key, str(value)]
    if replies is None:
        subprocess.run([*cmd, "--run", guest], check=True, timeout=30)
        return
    host, vm = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with host, vm:
        host.settimeout(30)
        cmd += ["--wasip1-simulation-clock-fd", str(vm.fileno())]
        if origin is not None:
            cmd += ["--wasip1-simulation-utc-ns", str(origin)]
        cmd += ["--run", guest]
        with subprocess.Popen(cmd, pass_fds=(vm.fileno(),), stderr=subprocess.PIPE) as process:
            vm.close()
            try:
                for op, deadline, response in replies:
                    request = host.recv(64)
                    if not request:
                        raise AssertionError(process.communicate(timeout=5)[1])
                    assert request == struct.pack("<QQ", op, deadline), (request, op, deadline)
                    if op:
                        # Many wall-clock deadlines pass. The virtual wait cannot
                        # return or issue another request until the reply arrives.
                        time.sleep(0.05)
                        assert process.poll() is None
                    if response is None:
                        host.close()
                    else:
                        host.sendall(response if isinstance(response, bytes) else struct.pack("<Q", response))
                stderr = process.communicate(timeout=10)[1]
                assert process.returncode == 0, stderr
            finally:
                if process.poll() is None:
                    process.kill()


def exercise(runtime, folder, width, engine):
    def run(body, replies, grants=(), limits=(), origin=None):
        execute(runtime, folder, width, body, replies, grants=grants, limits=limits, engine=engine, origin=origin)

    # Three ns off the 10 ns grid. Absolute realtime rounds in UTC,
    # relative realtime rounds as a duration, and the socket only sees elapsed time.
    utc = 1767225600000000003
    run(f"""
        i32.const 0 call $read i32.const 0 call $eq
        i32.const 256 i64.const {utc-3} call $expect
        i32.const 1 call $read i32.const 0 call $eq
        i32.const 256 i64.const 0 call $expect
        i32.const 24 i64.const {utc-100} i64.store
        i32.const 40 i32.const 1 i32.store
        ptr.const 1 call $wait i32.const 0 call $eq
        i32.const 24 i64.const {utc+14} i64.store
        i32.const 64 i32.const 1 i32.store
        i32.const 72 i64.const 17 i64.store
        ptr.const 2 call $wait i32.const 0 call $eq
        i32.const 512 i64.const 2 call $expect
        i32.const 0 call $read i32.const 0 call $eq
        i32.const 256 i64.const {utc+17} call $expect
        i32.const 24 i64.const 19 i64.store
        i32.const 40 i32.const 0 i32.store
        ptr.const 1 call $wait i32.const 0 call $eq
        i32.const 1 call $read i32.const 0 call $eq
        i32.const 256 i64.const 37 call $expect
        i32.const 24 i64.const {2**63-1-utc} i64.store
        ptr.const 1 call $wait i32.const 61 call $eq
        i32.const 0 call $read i32.const 29 call $eq
        i32.const 256 i64.const 37 call $expect
        """, [(0, 0, 0)]*4 + [(1, 17, 17), (0, 0, 17), (0, 0, 17), (1, 37, 37),
              (0, 0, 37), (0, 0, 37), (0, 0, 2**63-utc)],
        ["monotonic-clock", "monotonic-timer", "realtime-clock", "realtime-timer"],
        [("realtime.granularity-ns", 10)], origin=utc)
    # Unconfigured production time still reads the system clock.
    run("i32.const 0 call $read i32.const 0 call $eq i32.const 256 i64.load i64.eqz if unreachable end",
        None, ["realtime-clock"])
    run("""
        i32.const 256 i64.const -1 i64.store
        i32.const 1 call $read i32.const 76 call $eq
        i32.const 1 ptr.const 256 call $res i32.const 76 call $eq
        ptr.const 1 call $wait i32.const 76 call $eq
        i32.const 256 i64.const -1 call $expect
        """, [])
    run("""
        i32.const 1 i64.const 0 ptr.const 65536 call $now i32.const 21 call $eq
        ptr.const 0 ptr.const 65536 ptr.const 1 ptr.const 512 call $poll i32.const 21 call $eq
        i32.const 1 call $read i32.const 6 call $eq
        ptr.const 1 call $wait i32.const 6 call $eq
        """, [], ["monotonic-clock", "realtime-timer"],
        [("monotonic.total-calls", 0), ("poll.total-calls", 0)])
    run("""
        i32.const 1 ptr.const 256 call $res i32.const 0 call $eq
        i32.const 256 i64.const 10 call $expect
        i32.const 2 call $read i32.const 58 call $eq
        i32.const 1 call $read i32.const 0 call $eq
        i32.const 256 i64.const 0 call $expect
        i32.const 0 call $read i32.const 0 call $eq
        i32.const 256 i64.const 103 call $expect
        ;; Simultaneous relative (rounded from 17 to 20) and absolute
        ;; timers. The following timer must not wake. All share one read.
        i32.const 0 i64.const 101 i64.store
        i32.const 16 i32.const 1 i32.store
        i32.const 24 i64.const 17 i64.store
        i32.const 48 i64.const 102 i64.store
        i32.const 72 i64.const 123 i64.store
        i32.const 88 i32.const 1 i32.store
        i32.const 96 i64.const 103 i64.store
        i32.const 120 i64.const 50 i64.store
        i32.const 320 i64.const -1 i64.store
        i32.const 328 i64.const -1 i64.store
        i32.const 384 i64.const -1 i64.store
        ptr.const 3 call $wait i32.const 0 call $eq
        i32.const 512 i64.const 2 call $expect
        i32.const 320 i64.const 101 call $expect
        i32.const 328 i64.const 0 call $expect
        i32.const 352 i64.const 102 call $expect
        i32.const 384 i64.const -1 call $expect
        i32.const 1 call $read i32.const 0 call $eq
        i32.const 256 i64.const 120 call $expect
        ;; A future absolute timer, followed by the same timer already due.
        i32.const 24 i64.const 149 i64.store
        i32.const 40 i32.const 1 i32.store
        ptr.const 1 call $wait i32.const 0 call $eq
        ptr.const 1 call $wait i32.const 0 call $eq
        i32.const 512 i64.const 1 call $expect
        ;; Zero duration, no advance.
        i32.const 24 i64.const 0 i64.store
        i32.const 40 i32.const 0 i32.store
        ptr.const 1 call $wait i32.const 0 call $eq
        """, [(0, 0, 0), (0, 0, 103), (0, 0, 103), (1, 123, 123), (0, 0, 123),
              (0, 0, 123), (1, 150, 151), (0, 0, 151), (0, 0, 151)],
        ["monotonic-clock", "monotonic-timer", "monotonic-resolution",
         "realtime-clock", "realtime-timer", "process-clock"],
        [("monotonic.granularity-ns", 10), ("poll-wait-ns", 50)])
    run("""
        i32.const 320 i64.const -1 i64.store
        i32.const 512 i64.const -1 i64.store
        i32.const 56 i32.const 1 i32.store
        ptr.const 2 call $wait i32.const 58 call $eq
        i32.const 56 i32.const 0 i32.store
        i32.const 64 i32.const 1 i32.store
        ptr.const 2 call $wait i32.const 76 call $eq
        i32.const 24 i64.const 100 i64.store
        i32.const 40 i32.const 1 i32.store
        ptr.const 1 call $wait i32.const 6 call $eq
        i32.const 40 i32.const 0 i32.store
        i32.const 24 i64.const 9223372036854775807 i64.store
        ptr.const 1 call $wait i32.const 61 call $eq
        i32.const 320 i64.const -1 call $expect
        i32.const 512 i64.const -1 call $expect
        """, [(0, 0, 90), (0, 0, 90)], ["realtime-timer"], [("poll-wait-ns", 9)])
    for reply in (None, b"bad", b"123456789", 99, 1 << 63):
        run("""
            i32.const 1 call $read i32.const 0 call $eq
            i32.const 1 call $read i32.const 29 call $eq
            i32.const 1 call $read i32.const 29 call $eq
            i32.const 256 i64.const 100 call $expect
            """, [(0, 0, 100), (0, 0, reply)], ["monotonic-clock"])
    run("""
        i32.const 24 i64.const 17 i64.store
        ptr.const 1 call $wait i32.const 29 call $eq
        """, [(0, 0, 90), (1, 107, 106)], ["realtime-timer"])


def reject_bad_launches(runtime, folder):
    guest = folder / "empty.wasm"
    subprocess.run(["wat2wasm", "-", "-o", guest],
                   input=b'(module (func (export "_start")))', check=True)
    option = "--wasip1-simulation-clock-fd"
    for kind in (socket.SOCK_STREAM, socket.SOCK_SEQPACKET):
        host, vm = socket.socketpair(socket.AF_UNIX, kind)
        with host, vm:
            fd = str(vm.fileno())
            invalid = [[option, fd]] if kind == socket.SOCK_STREAM else [
                [option, fd, option, fd], [option, "1"], [option, "2147483648"], [option, "abc"]]
            if kind == socket.SOCK_SEQPACKET:
                utc = "--wasip1-simulation-utc-ns"
                invalid.extend([[utc, "123"], [utc, "123", option, fd], [option, fd, utc, "1", utc, "2"],
                                [option, fd, utc, str(2**63)], [option, fd, utc, "1s"]])
            for flags in invalid:
                result = subprocess.run([runtime, *flags, "--run", guest], pass_fds=(vm.fileno(),),
                                        capture_output=True, timeout=10)
                assert result.returncode != 0 and b"--wasip1-simulation-" in result.stderr, (flags, result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--engine", choices=("aot", "int"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        reject_bad_launches(args.runtime.resolve(), Path(tmp))
        for width in (32, 64):
            exercise(args.runtime.resolve(), Path(tmp), width, args.engine)
            print(f"WASIp1 memory{width} simulation clock passed")


if __name__ == "__main__":
    main()
