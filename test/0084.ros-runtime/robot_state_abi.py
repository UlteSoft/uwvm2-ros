"""Build one SDK guest per registered state contract, then exercise an attachment.

Rust takes an installed robot_state wrrs driver. The C/C++ wrapper takes a target (wasm32, wasm64, wasm64_adm16) followed by
Clang arguments. It selects the matching freestanding ABI and linker. The output
directory also contains the plain codec control and peer packets for system QEMU.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time

from check_robot_state import codec, compile_guest

MARK = struct.pack("<Q", 0x317edbad44325678)


RUST_CONTRACT = struct.pack("<4I", 0x21694387, 0x93bdce79, 0xe3d92b71, 0x901af623)


def rust_template(args):
    # Compile once per ABI. Only the fixed-size fixture data changes by profile.
    target = args.output / "template.wasm"
    subprocess.run([args.compiler, "--platform", "robot_state", "--target", args.target,
                    "--no-eh", "--mte" if args.target == "wasm64_adm16" else "--no-mte",
                    "--secondary-memory", "64", "16", "3", "0", "65536", "65536",
                    "--reactor", args.sdk / "platform/robot_state/tests/guest.rs", "-o", target], check=True)
    data = target.read_bytes()
    if data.count(RUST_CONTRACT) != 1 or data.count(MARK) != 1:
        raise ValueError("Rust fixture metadata must have a unique location")
    return data


def prepare(args, api, index):
    p = api.route
    frame = (args.samples / (p["name"] + ".bin")).read_bytes()
    msg = api.decode(frame)
    assert api.encode(msg) == frame
    count = len(getattr(msg, "names", getattr(msg, "name", ())))
    checksum = 2166136261
    for byte in frame:
        checksum = ((checksum ^ byte) * 16777619) & 0xffffffff
    dest = args.output / str(index)
    flags = [f"-DPROFILE={p['id']}u", f"-DTYPE={p['type_id']}u", f"-DCOUNT={count}",
             f"-DEXPECTED_HASH={checksum}u", "-DREADS=1", "-DBUDGET=8192"]
    if api.kind == "digit-observation":
        # The second corpus deliberately changes time, error and charge.
        # Compare decoded values as well as the independent whole-frame hash.
        flags.extend([f"-DEXPECT_DIGIT_ERROR={int(msg.error)}",
                      f"-DEXPECT_DIGIT_CHARGE={msg.battery_charge}",
                      f"-DEXPECT_DIGIT_TIME={msg.time.hex()}",
                      f"-DEXPECT_DIGIT_BASE={msg.base_translation[0].hex()}",
                      f"-DEXPECT_DIGIT_IMU={msg.imu_orientation[0].hex()}",
                      f"-DEXPECT_DIGIT_TORQUE={msg.motor_torque[19].hex()}",
                      f"-DEXPECT_DIGIT_VELOCITY={msg.joint_velocity[9].hex()}"])
    if args.secondary is not None:
        flags.extend(["-mmultimemory", "-madm", "-mmte", f"-DWROS_TEST_SECONDARY={args.secondary}"])
    # The freestanding client never throws. Strict WasmMTE requires every
    # exit from a tagged stack frame to have a matching lifetime end.
    if args.language == "c++":
        flags.extend(["-fno-exceptions", "-fno-rtti"])
    if args.language == "rust":
        fields = struct.pack("<4I", p["id"], p["type_id"], checksum, args.secondary or 0)
        dest.with_suffix(".wasm").write_bytes(args.template.replace(RUST_CONTRACT, fields))
    else:
        subprocess.run([args.compiler, args.target, "-x", args.language, *flags,
                        args.sdk / "platform/robot_state/tests/guest.c", "-o", dest.with_suffix(".wasm")], check=True)
    assert dest.with_suffix(".wasm").read_bytes().count(MARK) == 1
    compile_guest(codec(api, frame), dest.with_suffix(".codec"))
    dest.with_suffix(".packet").write_bytes(bytes.fromhex(p["sha256"]) + bytes(1) + frame)
    return f"{index} {p['key']} {p['profile']}\n"


def exercise(args, api, index, engine):
    src = args.output / str(index)
    data = src.with_suffix(".wasm").read_bytes()
    guest = args.output / (args.host.name + "-run.wasm")
    until = (1 << 63) - 1 if getattr(args, "unbounded", False) else time.monotonic_ns() + 90 * 10**9
    guest.write_bytes(data.replace(MARK, struct.pack("<Q", until)))
    packet = src.with_suffix(".packet").read_bytes()
    assert packet[:33] == bytes.fromhex(api.route["sha256"]) + bytes(1)

    class Peer:
        count = 0

        def read(self, deadline):
            assert deadline == until
            self.count += 1
            return packet[33:]

    peer = Peer()
    attach(args.host, guest, api, engine, peer, args.target if args.language == "rust" else None)
    assert peer.count == 1
    print("PASS", index, engine, api.route["profile"], flush=True)


def attach(host, guest, api, engine, peer, rust_target=None, *, policy=None):
    from robot_state.peer import serve
    a, b = socket.socketpair()
    with ThreadPoolExecutor(max_workers=1) as pool, a, b:
        task = pool.submit(serve, a, api, os.getuid(), peer)
        fd = b.fileno()
        env = dict(os.environ, WROS_TEST_AIMDK_PEER_FD=str(fd))
        env.pop("WROS_TEST_STATE_RUST_TARGET", None)
        if rust_target:
            env["WROS_TEST_STATE_RUST_TARGET"] = rust_target
        proc = subprocess.run([host / "attachment-provisioner", host / "uwvm2-ros",
                               host / "state-driver", guest, "success", "--runtime-" + engine,
                               api.route["key"], *([policy] if policy is not None else [])], env=env,
                              pass_fds=[fd], timeout=100)
        b.close()
        task.result(timeout=5)
        proc.check_returncode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("output", "sdk", "samples"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--compiler", type=Path)
    parser.add_argument("--host", type=Path, help="directory of VM, driver and provisioner binaries")
    parser.add_argument("--target", choices=("wasm32", "wasm64", "wasm64_adm16"), required=True)
    parser.add_argument("--language", choices=("c", "c++", "rust"), default="c")
    parser.add_argument("--secondary", type=int, choices=range(1, 5),
                        help="C/C++ select mem32, mem64, ADM16 or tagged ADM16. Rust selects 1 for shared tagged ADM16")
    parser.add_argument("--profiles", nargs="+", help="restrict to exact registered profile names, preserving IDs")
    parser.add_argument("--unbounded", action="store_true", help="require the peer to see the no-deadline wire value")
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    if not (args.host or args.compiler):
        parser.error("supply --compiler to build or --host to run")
    if args.language == "rust" and args.secondary not in (None, 1):
        parser.error("the Rust test fixture declares only one secondary")
    sys.path.insert(0, str(args.sdk / "platform"))
    from robot_state import RobotState, ROUTES
    args.output.mkdir(exist_ok=True, parents=True)
    selected = set(args.profiles or ROUTES)
    if selected.difference(ROUTES):
        parser.error("unknown profiles " + repr(sorted(selected.difference(ROUTES))))
    apis = {i: RobotState(name) for i, name in enumerate(sorted(ROUTES)) if name in selected}
    if args.compiler:
        if args.language == "rust":
            args.template = rust_template(args)
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = pool.map(lambda i: prepare(args, apis[i], i), apis)
            (args.output / "index").write_text("".join(results))
    if args.host:
        for index, api in apis.items():
            for engine in ("int", "aot"):
                exercise(args, api, index, engine)


if __name__ == "__main__":
    main()
