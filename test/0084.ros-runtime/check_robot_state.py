"""End-to-end WRS1 fixtures, using the real state driver and Rust attachment provisioner.

Model inputs and middleware stay in the site process. The guest checks the exact profile,
read direction and response bytes. The optional clock import supports signed deployment.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time

from run_module_security_vm import Fixture

NS = "uwvm_ros_v2.platform_extension.robot_state.v1"
SENTINEL = 0x317edbad44325678


def guest(profile_id, frame, deadline=SENTINEL, *, signed=False):
    g = Fixture(["driver.connect", "driver.submit", "driver.result", "driver.disconnect"])
    g.open_import = True
    cap = g.open("joint-state")
    for fn in ("version", "profile"):
        g.extra_imports.append(f'(import "{NS}" "{fn}" (func ${fn} (result i32)))')
    for fn in ("feedback.submit", "feedback.take"):
        g.extra_imports.append(f'(import "{NS}" "{fn}" (func ${fn} (param i64 i32 i64 i64 i64 i64 i64)(result i32)))')
    g.body.append(f"call $profile i32.const {profile_id} i32.ne if unreachable end")
    g.body.append("call $version i32.const 65536 i32.ne if unreachable end")

    def invoke(fn, data, expected=0):
        offset = g.blob(data)
        if signed and fn == "feedback.submit":
            g.body.append(f"i32.const {offset + 8} i32.const 61600 i64.load $work i64.store $work")
        label = "poll" + str(len(g.extra_functions))
        g.extra_functions.append(f"""(func ${label} (local $status i32)
          block $done loop $again
            {cap} i32.const 0 i64.const {offset} i64.const {len(data)}
            i64.const 16384 i64.const 4112 i64.const 1024 call ${fn}
            local.tee $status i32.const 11 i32.ne br_if $done br $again end end
          local.get $status i32.const {expected} i32.ne if unreachable end)""")
        g.body.append("call $" + label)

    if signed:
        for name in ("create", "read"):
            g.extra_imports.append(f'(import "uwvm_ros_v2" "clock.{name}" (func ${name}_clock (param i64 i32 i64 i64 i64 i64 i64) (result i32)))')
        g.extra_functions.append("""(data (memory $work) (i32.const 61000) "steady")
         (func $deadline (result i64)
          i32.const 0 i64.const 61000 i64.const 6 i64.const 61100 call $open if unreachable end
          i32.const 61100 i64.load i32.const 0 i64.const 61200 i64.const 8 i64.const 61300 i64.const 8 i64.const 61500 call $create_clock if unreachable end
          i32.const 61200 i32.const 61300 i64.load i64.store
          i32.const 61100 i64.load i32.const 0 i64.const 61200 i64.const 8 i64.const 61300 i64.const 32 i64.const 61500 call $read_clock if unreachable end
          i32.const 61300 i64.load i64.const 60000000000 i64.add)""")

        g.body.append("i32.const 61600 call $deadline i64.store $work")
    invoke("driver.connect", b"")
    invoke("feedback.submit", struct.pack("<QQQ", 1, deadline, 1) + b"x", 22)
    response = b"\0" + frame
    chunks = [(b"", response)]
    if len(response) > 4096:
        chunks = []
        for at in range(0, len(response), 4072):
            request = struct.pack("<4sB3xQII", b"AGP\1", 3 if at else 2, 9, at, len(response) if at else 0)
            reply = struct.pack("<4sB3xQII", b"AGP\1", 5, 9, at, len(response))
            chunks.append((request, reply + response[at:at + 4072]))
    for seq, (request, reply) in enumerate(chunks, 1):
        invoke("feedback.submit", struct.pack("<QQQ", seq, deadline, len(request)) + request)
        invoke("feedback.take", struct.pack("<Q", seq))
        g.equal(g.word(16384), 0)
        g.equal(g.word(16392), len(reply))
        expected = g.blob(reply)
        g.extra_functions.append(f"""(func $compare{seq} (local $i i32) loop $each
            i32.const {expected} local.get $i i32.add i32.load8_u $work
            i32.const 16400 local.get $i i32.add i32.load8_u $work i32.ne if unreachable end
            local.get $i i32.const 1 i32.add local.tee $i i32.const {len(reply)} i32.lt_u br_if $each end)""")
        g.body.append(f"call $compare{seq}")
    invoke("driver.disconnect", b"")
    if not signed:
        g.extra_functions.append('(export "memory" (memory $work))')
        g.extra_imports.append('(import "wasi_snapshot_preview1" "fd_read" (func $barrier (param i32 i32 i32 i32)(result i32)))')
        g.body.append("i32.const 64000 i32.const 64100 i32.store $work i32.const 64004 i32.const 1 i32.store $work "
                      "i32.const 0 i32.const 64000 i32.const 1 i32.const 64112 call $barrier if unreachable end")
    return g.render()


def codec(api, data, *, emit=False):
    """Run the two actual host codec imports and reject bad keys, sizes and profile IDs."""
    def literal(raw):
        return "".join(f"\\{x:02x}" for x in raw)

    bad = data[:4] + bytes(4) + data[8:]
    pid, type_id, n = api.route["id"], api.route["type_id"], len(data)
    writer, dump = "", ""
    if emit:
        writer = '(import "wasi_snapshot_preview1" "fd_write" (func $write (param i32 i32 i32 i32) (result i32)))'
        dump = f"""i32.const 8 i32.const 60000 i32.store
          i32.const 12 i32.const {n} i32.store
          i32.const 1 i32.const 8 i32.const 1 i32.const 16 call $write if unreachable end
          i32.const 16 i32.load i32.const {n} i32.ne if unreachable end"""
    return f"""(module
        (import "{NS}" "profile" (func $profile (result i32)))
        (import "{NS}" "wire.decode" (func $decode (param i64 i32 i64 i64 i64 i64 i64) (result i32)))
        (import "{NS}" "wire.encode" (func $encode (param i64 i32 i64 i64 i64 i64 i64) (result i32)))
        {writer}
        (memory 2)
        (data (i32.const 64) "{literal(data)}")
        (data (i32.const 20000) "{literal(bad)}")
        (func (export "_start") (local $i i32)
          call $profile i32.const {pid} i32.ne if unreachable end
          i64.const {type_id} i32.const 0 i64.const 20000 i64.const {n} i64.const 40000 i64.const 16384 i64.const 0 call $decode
          i32.const 22 i32.ne if unreachable end
          i64.const {type_id} i32.const 0 i64.const 64 i64.const {n-1} i64.const 40000 i64.const 16384 i64.const 0 call $encode
          i32.const 22 i32.ne if unreachable end
          i64.const {type_id} i32.const 0 i64.const 64 i64.const {n} i64.const 40000 i64.const 16384 i64.const 0 call $decode if unreachable end
          i32.const 0 i64.load i64.const {n} i64.ne if unreachable end
          i64.const {type_id} i32.const 0 i64.const 40000 i64.const {n} i64.const 60000 i64.const 16384 i64.const 0 call $encode if unreachable end
          i32.const 0 i64.load i64.const {n} i64.ne if unreachable end
          loop $each
            i32.const 64 local.get $i i32.add i32.load8_u
            i32.const 60000 local.get $i i32.add i32.load8_u i32.ne if unreachable end
            local.get $i i32.const 1 i32.add local.tee $i i32.const {n} i32.lt_u br_if $each end
          {dump}))"""


def compile_guest(wat, path):
    subprocess.run(["wat2wasm", "--enable-multi-memory", "-", "-o", path], input=wat.encode(), check=True)


def check(args, api, engine, sample, reader):
    from robot_state.peer import serve
    tag = api.route["profile"]
    control = args.output / (tag + ".codec.wasm")
    compile_guest(codec(api, sample), control)
    options = ["--runtime-" + engine, "--runtime-compile-threads", "1", "--runtime-llvm-jit-cache-path", "disable"]
    subprocess.run([args.vm, *options, "--wasm-set-main-module-name", "main", "--ros-scene-create", "robot",
                    "--ros-scene-bind", "robot", "main", "--ros-scene", "robot", "platform_extension", NS,
                    "enable", "--ros-scene", "robot", "platform_extension.version", NS, tag,
                    "--run", control], check=True, timeout=90)
    path = args.output / (tag + ".wasm")
    # The harness still bounds subprocess execution even for unbounded SDK reads.
    until = (1 << 63) - 1 if args.unbounded else time.monotonic_ns() + 60_000_000_000
    if args.site_probes:
        # Use the same unmodified site reader intended for independent signing.
        path = args.site_probes / (api.route["name"] + "-" + args.site_target + ".wasm")
    else:
        compile_guest(guest(api.route["id"], sample, until), path)
    with ExitStack() as resources:
        child = None
        if args.ros_socket and api.kind in ("ros2", "ros2-joint-state"):
            client = resources.enter_context(socket.socket(socket.AF_UNIX))
            client.connect(str(args.ros_socket))
        else:
            pool = resources.enter_context(ThreadPoolExecutor(max_workers=1))
            client, peer = socket.socketpair()
            resources.enter_context(peer)
            resources.enter_context(client)
            child = pool.submit(serve, peer, api, os.getuid(), reader)
        fd = client.fileno()
        try:
            run = subprocess.run([args.provisioner, args.vm, args.driver, path, "success", "--runtime-" + engine,
                                  api.route["key"]], env=dict(os.environ, WROS_TEST_AIMDK_PEER_FD=str(fd)),
                                 pass_fds=(fd,), timeout=90)
        finally:
            client.close()
            if child:
                child.result(timeout=8)
        run.check_returncode()
    print(engine, tag, "PASS", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("vm", "driver", "provisioner"):
        parser.add_argument("--" + option, type=Path)
    parser.add_argument("--emit-deployment-guests", action="store_true",
                        help="emit unsigned replay modules with a steady clock for later signing")
    for option in ("sdk", "output", "samples"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--profile", action="append")
    parser.add_argument("--unbounded", action="store_true", help="use the production no-deadline wire value")
    parser.add_argument("--site-probes", type=Path, help="unaltered site readers from check_robot_release.py")
    parser.add_argument("--site-target", choices=("wasm32", "wasm64", "wasm64_adm16"), default="wasm32")
    parser.add_argument("--ros-socket", type=Path, help="isolated live ROS graph from SDK tests/samples.py")
    parser.add_argument("--sources", type=Path, help="directory of original model repositories by repository basename")
    args = parser.parse_args()
    if args.site_probes and (args.emit_deployment_guests or not args.unbounded or not args.ros_socket):
        parser.error("site probes require --unbounded and a live --ros-socket")
    if not args.emit_deployment_guests and not all((args.vm, args.driver, args.provisioner)):
        parser.error("execution requires --vm, --driver and --provisioner")
    sys.path.insert(0, str(args.sdk / "platform"))
    from robot_state import ROUTES, RobotState
    from robot_state.peer import Simulation
    args.output.mkdir(exist_ok=True, parents=True)
    for profile in args.profile or sorted(ROUTES):
        api = RobotState(profile)
        if args.site_probes and api.kind not in ("ros2", "ros2-joint-state"):
            if args.profile:
                parser.error("the live graph serves ROS 2 site profiles only")
            continue
        model = api.source
        frame = (args.samples / (api.route["name"] + ".bin")).read_bytes()
        api.decode(frame)
        if args.emit_deployment_guests:
            module = guest(api.route["id"], frame, (1 << 63) - 1) if args.unbounded else guest(api.route["id"], frame, signed=True)
            compile_guest(module, args.output / (profile + ".wasm"))
            continue
        for mode in ("int", "aot"):
            if args.sources and model["source"] == "mujoco":
                path = args.sources / model["repository"].split("/")[-1] / model["directory"]
                source = Simulation(api, path, steps=8)
            else:
                class Reference:
                    def read(self, deadline):
                        return frame
                source = Reference()
            check(args, api, mode, frame, source)


if __name__ == "__main__":
    main()
