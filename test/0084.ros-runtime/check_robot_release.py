"""Check release ELFs and the SDK site reader against changed offline observations.

Use an independent test provisioner to drive the real VM and driver. Binary
markers catch accidental packaging of test helpers, not arbitrary logic errors.
This test never connects to the site, authenticates hardware or sends motion.
"""
import argparse
from dataclasses import replace
import hashlib
import json
import mmap
from pathlib import Path
import struct
import subprocess
import sys

from robot_state_abi import attach

# ELF class, machine, ARM float ABI.
HOSTS = {"x86_64": (2, 62, 0), "i686": (1, 3, 0), "aarch64": (2, 183, 0),
         "armhf": (1, 40, 0x400), "arm": (1, 40, 0x200)}
TEST_MARKERS = (b"WROS_TEST_", b"UWVM_ROS_TEST_", b"rust-provisioned-success",
                b"SITE_DATA_PASS", b"STATE_SIGNED_FAILED", b"denied-wrong-route")


def check_elf(path, target):
    width, machine, abi = HOSTS[target]
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        if (len(data) < 64 or data[:6] != b"\x7fELF" + bytes([width, 1])
                or struct.unpack_from("<H", data, 18)[0] != machine
                or (abi and (struct.unpack_from("<I", data, 36)[0] & 0x600) != abi)):
            raise ValueError(f"{path} does not match {target}")
        for marker in TEST_MARKERS:
            if data.find(marker) >= 0:
                raise ValueError(f"test marker {marker!r} in {path}")
        return hashlib.sha256(data).hexdigest()


def changed(api, before):
    observation = api.decode(before)
    if api.kind == "digit-observation":
        sample = replace(observation, time=11.75, error=False, battery_charge=31)
    elif api.kind == "ros2-joint-state":
        sample = replace(observation, sec=32, frame_id="site", name=("left", "right", "center"),
                         position=(), velocity=(0.125, 0.25, 0.5), effort=())
    else:
        sample = replace(observation, stamp_ns=observation.stamp_ns + 1)
    packet = api.encode(sample)
    if packet == before:
        raise ValueError("the probe must exercise fresh payloads")
    return packet


class Peer:
    def __init__(self, packet):
        self.packet = packet
        self.reads = 0

    def read(self, deadline):
        if deadline != (1 << 63) - 1:
            raise ValueError("unexpected request deadline")
        self.reads += 1
        return self.packet


def exercise(args):
    sys.path.insert(0, str(args.sdk / "platform"))
    from robot_state import RobotState, ROUTES, MAX_FRAME
    args.output.mkdir(exist_ok=True, parents=True)
    extra = []
    if args.workspace:
        extra = ["-mmultimemory", "-madm", "-mmte", "-include",
                 Path(__file__).with_name("state_probe_workspace.h"), "-I", args.sdk / "platform/robot_state"]
        if args.workspace == "shared":
            extra += ["-matomics", "-DSHARED_WORKSPACE=1"]
    for tag, route in sorted(ROUTES.items()):
        if route["source"] == "mujoco":
            continue
        api = RobotState(tag)
        for target in ("wasm32", "wasm64", "wasm64_adm16"):
            guest = args.output / (route["name"] + "-" + target + ".wasm")
            subprocess.run([args.compiler, target, *extra, f"-DWROS_SITE_PROFILE={route['id']}u",
                            f"-DWROS_SITE_FRAME_BYTES={MAX_FRAME}",
                            args.sdk / "platform/robot_state/examples/site_probe.c", "-o", guest],
                           timeout=90, check=True)
            wasm = guest.read_bytes()
            if any(x in wasm for x in (*TEST_MARKERS, b"wasi_snapshot_preview1", b"clock.read",
                                       b"wire.encode", b"wire.decode")):
                raise ValueError("unexpected dependency in site probe")
            before = (args.samples / (route["name"] + ".bin")).read_bytes()
            for engine in ("int", "aot"):
                peer = Peer(changed(api, before))
                attach(args.host, guest, api, engine, peer)
                if peer.reads != 1:
                    raise ValueError("site probe did not complete one observation")
                print("PASS", args.target, target, tag, engine, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=HOSTS, required=True)
    parser.add_argument("--host", required=True, type=Path, help="directory of production Linux ELFs")
    parser.add_argument("--runtime", type=Path, help="separate VM ELF for binary-only checks")
    for name in ("compiler", "output", "samples", "sdk"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--workspace", choices=("private", "shared"),
                        help="build the site probe with a tagged memory64 workspace at local index 1")
    args = parser.parse_args()
    if args.workspace and not args.compiler:
        parser.error("--workspace requires a site probe build")
    if args.compiler and (args.runtime or not all((args.output, args.samples, args.sdk))):
        parser.error("guest checks need all of --output, --samples and --sdk, with the VM in --host")
    binaries = {n: args.host / n for n in ("uwvm2-ros", "state-driver", "wros-deployer")}
    if args.runtime:
        binaries["uwvm2-ros"] = args.runtime
    print(json.dumps({"target": args.target, "hardware": False,
                      "sha256": {n: check_elf(p, args.target) for n, p in binaries.items()}}), flush=True)
    if args.compiler:
        exercise(args)


if __name__ == "__main__":
    main()
