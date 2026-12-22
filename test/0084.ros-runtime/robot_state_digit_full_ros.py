"""Run all non-overlapping Digit recording rows through isolated ROS 2 graphs.

First materialize the longest validated copy per capture with --inputs and
--streams. Run the other mode inside a loopback-only test graph, one graph per
shard. No changes to measurement values or timestamps.
"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import struct
import time

from robot_state_digit_hardware import (ARRAY, FRAME, NAMES, NS, PROFILE, RobotState,
                                        RosJointState, load_trial, require)
from verify_digit_replay import inspect


def select(audit):
    summary, _ = inspect(audit)
    records = json.loads((audit / "audit.json").read_text())["trajectories"]
    chosen = {}
    for row in records:
        key = row["capture"]
        if key not in chosen or row["frames"] >= chosen[key]["frames"]:
            chosen[key] = row
    require(sum(row["frames"] for row in chosen.values()) == summary["nonoverlap_frames"], "bad selection")
    return sorted(chosen.values(), key=lambda r: (-r["frames"], r["capture"]))


def materialize(inputs, streams, rows):
    streams.mkdir(parents=True, exist_ok=False)
    api = RobotState(PROFILE)
    wanted = {r["bag"]: r for r in rows}
    for trial in sorted({r["trial"] for r in rows}):
        for key, t, q, v, _, _ in load_trial(inputs / f"trial_{trial}.zip", trial):
            if key not in wanted:
                continue
            row = wanted.pop(key)
            digest = sha256()
            with (streams / row["capture"]).open("xb") as output:
                count = 0
                for (stamp,), pos, vel in zip(struct.iter_unpack("<d", t), ARRAY.iter_unpack(q), ARRAY.iter_unpack(v)):
                    packet = api.encode(RosJointState(*divmod(round(stamp * NS), NS), FRAME, NAMES, pos[6:], vel[6:]))
                    digest.update(packet)
                    output.write(packet)
                    count += 1
            require(count == row["frames"] and digest.hexdigest() == row["wire_sha256"], "staging mismatch")
    require(not wanted, "missing source streams")


def run(streams, rows):
    import rclpy
    from sensor_msgs.msg import JointState
    from robot_state.peer import Site

    api = RobotState(PROFILE)
    with ExitStack() as main:
        rclpy.init(args=[])
        main.callback(rclpy.shutdown)
        publisher = rclpy.create_node("digit_archive", enable_rosout=False, start_parameter_services=False)
        main.callback(publisher.destroy_node)
        for index, row in enumerate(rows):
            with ExitStack() as scope:
                topic = f"/qualification/digit_archive_{index}/joint_states"
                config = dict(profile=PROFILE, topic=topic, frame_id=FRAME, joints=list(NAMES),
                              publisher="/digit_archive")
                writer = publisher.create_publisher(JointState, topic, 10)
                scope.callback(publisher.destroy_publisher, writer)
                site = Site(api, config, scope)
                sub, = (s for s in site.node.subscriptions if s.topic_name == topic)
                until = time.monotonic() + 10
                while True:
                    peers = site.node.get_publishers_info_by_topic(topic)
                    names = [p.node_namespace.rstrip("/") + "/" + p.node_name for p in peers]
                    if names == [config["publisher"]] and writer.get_subscription_count() == sub.get_publisher_count() == 1:
                        break
                    if time.monotonic() >= until:
                        raise TimeoutError("private ROS endpoints did not match")
                    time.sleep(.01)
                digest = sha256()
                source = streams / row["capture"]
                size, remainder = divmod(source.stat().st_size, row["frames"])
                require(not remainder and 0 < size <= 8192, "invalid recording length")
                start = time.monotonic_ns()
                with source.open("rb") as data:
                    for i in range(row["frames"]):
                        packet = data.read(size)
                        writer.publish(api.decode(packet).to_ros())
                        response = site.read(time.monotonic_ns() + 5 * NS)
                        require(response == packet, f"ROS divergence {source.name} at {i}")
                        digest.update(response)
                    require(not data.read(1), "extra packet")
                require(digest.hexdigest() == row["wire_sha256"], "recording digest mismatch")
                print(json.dumps(dict(capture=source.name, frames=row["frames"], sha256=digest.hexdigest(),
                                      elapsed_ns=time.monotonic_ns() - start)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--streams", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inputs", type=Path)
    mode.add_argument("--isolated-ros", action="store_true")
    parser.add_argument("--shards", type=int, default=1)
    parser.add_argument("--shard", type=int, default=0)
    args = parser.parse_args()
    rows = select(args.audit)
    if args.inputs:
        materialize(args.inputs, args.streams, rows)
    else:
        require(0 <= args.shard < args.shards <= len(rows), "unexpected shard")
        run(args.streams, rows[args.shard::args.shards])
