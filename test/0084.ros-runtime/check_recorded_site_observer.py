"""Test the passive site CLI in a loopback-only qualification namespace.

The publisher is local. The positive case changes only the epoch of a recorded
Digit window. Source intervals and numeric channels must survive exactly.
"""
import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import rclpy
from sensor_msgs.msg import JointState

from robot_state_digit_hardware import FRAME, NAMES, NS, PROFILE, RobotState, require
from robot_state_digit_replay import read_windows
from verify_digit_replay import check_gap


def stamp(row):
    return row.sec * NS + row.nanosec


def run(node, tmp, api, case, rows, error):
    topic = "/qualification/observe_" + case
    pub = node.create_publisher(JointState, topic, 10)
    config = dict(profile=PROFILE, topic=topic, frame_id=FRAME, joints=list(NAMES),
                  publisher="/qualification_station", max_age_ns=60 * NS, max_future_ns=0)
    if case in ("pinned", "wrong_gid"):
        until = time.monotonic() + 5
        while True:
            peers = node.get_publishers_info_by_topic(topic)
            if len(peers) == 1:
                break
            if time.monotonic() >= until:
                raise TimeoutError("publisher identity missing")
            time.sleep(.01)
        gid = bytes(peers[0].endpoint_gid)
        require(any(gid), "empty local GID")
        config.pop("publisher")
        config["publisher_gid"] = gid.hex() if case == "pinned" else bytes(b ^ 255 for b in gid).hex()
    path = tmp / (case + ".json")
    raw = json.dumps(config).encode()
    path.write_bytes(raw)
    cmd = [sys.executable, "-B", str(Path(__file__).with_name("observe_robot_site.py")),
           "--ros-site", path, "--samples", str(len(rows)), "--wait-ns", str((2 if case == "partial" else 15) * NS),
           "--max-gap-ns", str(NS)]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as task:
        try:
            until = time.monotonic() + 12
            while pub.get_subscription_count() != 1:
                if task.poll() is not None or time.monotonic() >= until:
                    raise RuntimeError("isolated subscriber failed to start")
                time.sleep(.02)
            # Allow the local graph metadata to converge before the first publication.
            time.sleep(.2)
            base = 0 if case == "historical" else node.get_clock().now().nanoseconds - stamp(rows[-1])
            digest = sha256()
            for row in rows[:1] if case == "partial" else rows:
                sec, ns = divmod(base + stamp(row), NS)
                message = replace(row, sec=sec, nanosec=ns)
                packet = api.encode(message)
                digest.update(len(packet).to_bytes(4, "little") + packet)
                pub.publish(message.to_ros())
                time.sleep(.02)
            out, err = task.communicate(timeout=20)
        finally:
            if task.poll() is None:
                task.kill()
            node.destroy_publisher(pub)
    if error:
        require(task.returncode == 2 and not out and error in err.decode(), err.decode())
    else:
        require(task.returncode == 0, err.decode())
        result = json.loads(out)
        if case == "pinned":
            require(result["publisher_gid"] == config["publisher_gid"], "reported GID changed")
        stamps = [stamp(m) for m in rows]
        require(result["stream_sha256"] == digest.hexdigest() and result["config_sha256"] == sha256(raw).hexdigest()
                and result["max_gap_ns"] == max(b - a for a, b in zip(stamps, stamps[1:]))
                and result["samples"] == len(rows) and result["joints"] == len(NAMES)
                and result["first_stamp_ns"] == stamps[0] + base and result["last_stamp_ns"] == stamps[-1] + base
                and any(bytes.fromhex(result["publisher_gid"])), "inconsistent site summary")
    print(json.dumps(dict(case=case, expected_rejection=error, passed=True)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True)
    args = parser.parse_args()
    api = RobotState(PROFILE)
    window = [api.decode(p) for p in read_windows(args.audit)[0]]
    gap = (args.audit / "longest_gap.bin").read_bytes()
    check_gap(gap)
    size, = struct.unpack_from("<I", gap)
    pair = [api.decode(gap[4:4+size]), api.decode(gap[8+size:])]
    rclpy.init(args=[])
    node = rclpy.create_node("qualification_station", enable_rosout=False, start_parameter_services=False)
    try:
        with TemporaryDirectory() as tmp:
            run(node, Path(tmp), api, "rebased", window, None)
            run(node, Path(tmp), api, "pinned", window, None)
            run(node, Path(tmp), api, "historical", window, "stale site timestamp")
            run(node, Path(tmp), api, "wrong_gid", window, "unexpected publisher endpoint")
            bad = [window[0], replace(window[1], name=("other",) + NAMES[1:])]
            run(node, Path(tmp), api, "joint", bad, "unexpected site metadata")
            run(node, Path(tmp), api, "position", [window[0], replace(window[1], position=())],
                "missing position or inconsistent snapshot")
            run(node, Path(tmp), api, "partial", window, "state deadline expired")
            run(node, Path(tmp), api, "interruption", pair, "source interval 26845298971 ns exceeds 1000000000 ns")
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
