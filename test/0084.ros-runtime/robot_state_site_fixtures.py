"""Read-only SDK observer inputs for the signed, disk-backed deployment tests.

Three generic ROS JointState fixtures exercise site contracts only. No
vendor joint mapping is inferred. The Digit fixture reuses the last batch
of the separately verified recording replay.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
from types import SimpleNamespace

from robot_state import RobotState, RosJointState
from robot_state_digit_replay import batches, build_guest, read_windows
from run_scene_vm import sha, verify_gate


PROFILES = {
    "optimus": "tesla-optimus-site-full@1.0.0",
    "atlas": "boston-dynamics-atlas-site-full@1.0.0",
    "stretch": "boston-dynamics-stretch-site-full@1.0.0",
    "digit": "agility-digit-site-full@1.0.0",
}
TARGETS = ("wasm32", "wasm64", "wasm64_adm16")


def packets_for(site, api, audit):
    if site == "digit":
        return list(batches(read_windows(audit), 1))[-1][-1]
    names = tuple(f"sample_axis_{i}" for i in range(4))
    samples = []
    for step in range(33):
        sample = RosJointState(100, step * 1000000, "synthetic", names,
                               tuple((step + i) / 128 for i in range(len(names))),
                               tuple(-i / 64 for i in range(len(names))))
        packet = api.encode(sample)
        if api.decode(packet) != sample:
            raise ValueError("unexpected JointState codec round trip")
        samples.append(packet)
    return samples


def stream_bytes(api, packets):
    return (bytes.fromhex(api.route["sha256"]) + struct.pack("<I", len(packets)) +
            b"".join(struct.pack("<I", len(packet)) + packet for packet in packets))


def build(folder, sdk, compiler, audit):
    folder.mkdir(parents=True, exist_ok=False)
    for site, profile in PROFILES.items():
        api = RobotState(profile)
        packets = packets_for(site, api, audit)
        count = len(api.decode(packets[0]).name)
        stream = stream_bytes(api, packets)
        for target in TARGETS:
            path = folder / f"{site}-{target}"
            path.mkdir()
            args = SimpleNamespace(output=path, sdk=sdk, compiler=compiler, parts=1,
                                   observer_guest=True, optimize_size=True)
            guest = build_guest(args, api, 14, target, 4, packets, joint_count=count)
            item = dict(target=target, memory=4, profile=profile, key=api.route["key"],
                        contract=api.route["sha256"], count=len(packets), guest=sha(guest),
                        packets=sha256(stream).hexdigest(), source="recording" if site == "digit" else "synthetic")
            (path / "stream").write_bytes(stream)
            (path / "route.json").write_text(json.dumps(item) + "\n")
            print(json.dumps(item), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("folder", "sdk", "compiler", "audit"):
        parser.add_argument("--" + key, required=True, type=Path)
    verify_gate()
    build(**vars(parser.parse_args()))

