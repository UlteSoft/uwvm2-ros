"""Read three original Digit observations via a running ROS 2 graph, driver and VM.

Test only. Both wrapper executables must launch isolated environments. The ROS
runner accepts a Python script, sees only the private graph and inherits the
socketpair endpoint. No network service or actuator is opened.
"""
import argparse
from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import time

from robot_state_digit_hardware import FRAME, NAMES, NS, PROFILE, RobotState, require
from robot_state_digit_replay import batches, build_guest, read_windows


def rebase(api, window, epoch):
    samples = [api.decode(packet) for packet in window]
    base = epoch - samples[-1].sec * NS - samples[-1].nanosec
    packets = []
    for sample in samples:
        sec, ns = divmod(base + sample.sec * NS + sample.nanosec, NS)
        packets.append(api.encode(replace(sample, sec=sec, nanosec=ns)))
    return packets


def digest(packets):
    return sha256(b"".join(struct.pack("<I", len(p)) + p for p in packets)).hexdigest()


def publisher(fd, api, packets):
    import rclpy
    from sensor_msgs.msg import JointState
    from robot_state.peer import NO_DEADLINE_NS, Site, serve

    received = []
    topic = "/qualification/digit_live/joint_states"
    config = dict(profile=PROFILE, topic=topic, frame_id=FRAME, joints=list(NAMES),
                  publisher="/digit_fixture", max_age_ns=60 * NS, max_future_ns=0)

    class RecordingSite(Site):
        def read(self, deadline, peer=None):
            require(deadline == NO_DEADLINE_NS, "unexpected driver deadline")
            packet = packets[len(received)]
            pub.publish(api.decode(packet).to_ros())
            actual = super().read(deadline, peer)
            require(actual == packet, "site changed a recorded packet")
            received.append(actual)
            return actual

    with socket.socket(fileno=fd) as sock, ExitStack() as stack:
        rclpy.init(args=[])
        stack.callback(rclpy.shutdown)
        node = rclpy.create_node("digit_fixture", enable_rosout=False, start_parameter_services=False)
        stack.callback(node.destroy_node)
        pub = node.create_publisher(JointState, topic, 10)
        site = RecordingSite(api, config, stack)
        until = time.monotonic() + 10
        while True:
            peers = site.node.get_publishers_info_by_topic(topic)
            if len(peers) == 1 and peers[0].node_name == "digit_fixture" and pub.get_subscription_count() == 1:
                break
            if time.monotonic() >= until:
                raise TimeoutError("publisher discovery on the private graph")
            time.sleep(.01)
        serve(sock, api, os.getuid(), site)
        require(received == packets and any(site.publisher_gid), "incomplete ROS to driver exchange")
        print(json.dumps(dict(sha256=digest(received), publisher_gid=site.publisher_gid.hex(),
                              packets=len(received))))


def run(args, api, windows):
    args.output.mkdir(parents=True, exist_ok=False)
    for index, target, memory, _ in batches(windows):
        if args.index and index not in args.index:
            continue
        epoch = time.time_ns()
        packets = rebase(api, windows[index], epoch)
        guest = build_guest(args, api, index, target, memory, packets, [args.wrapper])
        for host in args.host:
            for engine in ("int", "aot"):
                a, b = socket.socketpair()
                with a, b:
                    peer = [args.ros_runner, args.ros_script, "--audit", args.ros_audit,
                            "--endpoint", str(a.fileno()), "--index", str(index), "--epoch", str(epoch)]
                    cmd = [args.wrapper, host / "attachment-provisioner", host / "uwvm2-ros",
                           host / "state-driver", guest, "success", "--runtime-" + engine, api.route["key"]]
                    env = dict(os.environ, WROS_TEST_AIMDK_PEER_FD=str(b.fileno()))
                    with subprocess.Popen(peer, pass_fds=[a.fileno()], stdout=subprocess.PIPE) as source:
                        a.close()
                        try:
                            rc = subprocess.run(cmd, env=env, pass_fds=[b.fileno()], timeout=100,
                                                stdout=subprocess.PIPE)
                            b.close()
                            out, _ = source.communicate(timeout=15)
                        finally:
                            if source.poll() is None:
                                source.kill()
                        require(rc.returncode == source.returncode == 0 and
                                rc.stdout.strip() == b"CASE rust-provisioned-success PASS", "live exchange failed")
                        report = json.loads(out)
                        require(report["sha256"] == digest(packets) and report["packets"] == len(packets),
                                "different source window")
                        report.update(host=host.name, mode=engine, target=target, memory=memory,
                                      window=index, epoch_ns=epoch, guest_sha256=sha256(guest.read_bytes()).hexdigest())
                        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--index", type=int, choices=range(15), action="append")
    parser.add_argument("--host", type=Path, action="append")
    parser.add_argument("--endpoint", type=int)
    parser.add_argument("--epoch", type=int)
    for option in ("ros-runner", "ros-script", "ros-audit", "wrapper", "output", "compiler", "sdk"):
        parser.add_argument("--" + option, type=Path)
    parser.set_defaults(parts=1)
    args = parser.parse_args()
    api = RobotState(PROFILE)
    data = read_windows(args.audit)
    if args.endpoint is not None:
        if args.epoch is None or len(args.index or []) != 1:
            parser.error("the ROS side needs one index and epoch")
        publisher(args.endpoint, api, rebase(api, data[args.index[0]], args.epoch))
    else:
        if not all((args.ros_runner, args.ros_script, args.ros_audit, args.wrapper, args.compiler, args.sdk,
                    args.host, args.output)):
            parser.error("supply the two isolated runners, their paths, the toolchain and the host(s)")
        run(args, api, data)
