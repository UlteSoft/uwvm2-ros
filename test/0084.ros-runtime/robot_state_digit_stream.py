"""Replay two identical independent Newton runs through the real state driver.

The WRJ1 trajectories are created by the SDK's tests/digit_usd.py. This
checks the CPU simulator to SDK to Wasm path, not a deployed controller.
"""
import argparse
import hashlib
import json
import struct
from pathlib import Path

from robot_state import RobotState
from robot_state_stream import add_memory_argument, exercise


def trajectory(directory, api):
    meta = json.loads((directory / "manifest.json").read_text())
    if meta["profile"] != api.route["name"] or not meta["frames"]:
        raise ValueError("unexpected simulation profile or length")
    packets = []
    digest = hashlib.sha256()
    with (directory / "trajectory.bin").open("rb") as stream:
        for step in range(1, meta["frames"] + 1):
            size, = struct.unpack("<I", stream.read(4))
            if not 0 < size <= 8192:
                raise ValueError("frame outside test reservation")
            packet = stream.read(size)
            sample = api.decode(packet)
            if (len(packet) != size or list(sample.name) != meta["revolute_names"]
                    or (sample.sec, sample.nanosec) != divmod(step * meta["step_ns"], 10**9)
                    or len(sample.position) != 34 or len(sample.velocity) != 34
                    or sample.effort or api.encode(sample) != packet):
                raise ValueError(f"bad frame at step {step}")
            digest.update(packet)
            packets.append(packet)
        if stream.read(1) or digest.hexdigest() != meta["sha256"]:
            raise ValueError("trailing data or unexpected trajectory hash")
    return packets


class Playback:
    def __init__(self, frames):
        self.frames = frames
        self.reset()

    def reset(self):
        self.iterator = iter(self.frames)

    def read(self, deadline):
        return next(self.iterator)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    add_memory_argument(parser)
    for name in ("reference", "repeat", "output", "compiler", "sdk"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--host", type=Path, action="append", required=True)
    parser.add_argument("--target", action="append", choices=("wasm32", "wasm64", "wasm64_adm16"), required=True)
    args = parser.parse_args()
    if args.reference.samefile(args.repeat):
        parser.error("separate input directories required")
    api = RobotState("agility-digit-site-full@1.0.0")
    reference = trajectory(args.reference, api)
    source = Playback(trajectory(args.repeat, api))
    if reference != source.frames:
        raise ValueError("independent simulations disagree")
    exercise(args, api, reference, 34, source, source.reset)
