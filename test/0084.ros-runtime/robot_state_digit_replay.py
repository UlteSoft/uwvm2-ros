"""Verify Digit event windows through isolated ROS 2 and the real Robot State driver.

Run --ros on a private test graph only. Each recording uses its own subscription.
The native test works offline, reads a verified ROS transcript and uses the
SDK guest test with the no-deadline ABI. No command or physical robot transport.
"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import io
import json
from pathlib import Path
import struct
import subprocess
import time

from robot_state_digit_hardware import FRAME, NAMES, NS, PROFILE, REVISION, TRIALS, RobotState, require


def read_windows(folder):
    report = json.loads((folder / "audit.json").read_text())
    # Lock the manifest as well as the source ZIPs. Keep archive metadata
    # and capture filenames tied to the validated numeric recordings.
    canonical = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    require(sha256(canonical).hexdigest() == "2087814a78ef99e032f5174155917da2ebac6f600adc0be0cfbda35a3f452c54",
            "audit manifest differs from the qualified corpus")
    payload = (folder / "windows.bin").read_bytes()
    require(report["revision"] == REVISION and report["archives"] == list(TRIALS)
            and report["profile"] == PROFILE and sha256(payload).hexdigest() == report["windows_sha256"],
            "unexpected source, profile or window digest")
    rows = report["trajectories"]
    require(len(rows) == report["records"] and {row["trial"] for row in rows} == set(range(1, 6)),
            "missing trial")
    api = RobotState(PROFILE)
    data = io.BytesIO(payload)
    windows = []
    for row in rows:
        start = data.tell()
        packets, stamps = [], []
        for _ in range(3):
            n, = struct.unpack("<I", data.read(4))
            require(0 < n <= 8192, "invalid window frame")
            packet = data.read(n)
            sample = api.decode(packet)
            require(sample.name == NAMES and sample.frame_id == FRAME and sample.position
                    and sample.velocity and not sample.effort and api.encode(sample) == packet, "unexpected layout")
            packets.append(packet)
            stamps.append(sample.sec * NS + sample.nanosec)
        require(sha256(payload[start:data.tell()]).hexdigest() == row["window_sha256"]
                and stamps[0] < stamps[1] == row["event_ns"] < stamps[2], "invalid event window")
        windows.append(packets)
    require(not data.read(1), "trailing window data")
    return windows


def relay(windows, transcript):
    import rclpy
    from sensor_msgs.msg import JointState
    from robot_state.peer import Site

    api = RobotState(PROFILE)
    with ExitStack() as main:
        rclpy.init(args=[])
        main.callback(rclpy.shutdown)
        node = rclpy.create_node("digit_archive", enable_rosout=False, start_parameter_services=False)
        main.callback(node.destroy_node)
        received = bytearray()
        for i, window in enumerate([windows[0]] + windows):
            with ExitStack() as scope:
                topic = f"/qualification/digit_recording_{i}/joint_states"
                config = dict(profile=PROFILE, topic=topic, frame_id=FRAME, joints=list(NAMES),
                              publisher="/digit_archive")
                if i == 0:
                    # A historical packet must never qualify as a fresh site sample.
                    config.update(max_age_ns=NS, max_future_ns=0)
                pub = node.create_publisher(JointState, topic, 10)
                scope.callback(node.destroy_publisher, pub)
                site = Site(api, config, scope)
                sub, = (s for s in site.node.subscriptions if s.topic_name == topic)
                until = time.monotonic() + 10
                # DDS matching can precede ROS graph metadata. Keep the site's
                # exact publisher check active even on the first sample.
                while True:
                    peers = site.node.get_publishers_info_by_topic(topic)
                    names = [p.node_namespace.rstrip("/") + "/" + p.node_name for p in peers]
                    if (names == [config["publisher"]] and pub.get_subscription_count() == 1
                            and sub.get_publisher_count() == 1):
                        break
                    if time.monotonic() >= until:
                        raise TimeoutError("private ROS endpoints did not match")
                    time.sleep(.01)
                for packet in window:
                    pub.publish(api.decode(packet).to_ros())
                    try:
                        response = site.read(time.monotonic_ns() + 5 * NS)
                    except ValueError as exc:
                        if i or str(exc) != "stale site timestamp":
                            raise
                        break
                    require(i and response == packet, "unexpected historical data acceptance or value change")
                    received.extend(struct.pack("<I", len(response)) + response)
                if i:
                    pub.publish(api.decode(window[-1]).to_ros())
                    try:
                        site.read(time.monotonic_ns() + 5 * NS)
                    except ValueError as exc:
                        if str(exc) != "duplicate or out-of-order site timestamp":
                            raise
                    else:
                        raise ValueError("duplicate frame accepted")
    with transcript.open("xb") as output:
        output.write(received)
    print(json.dumps(dict(ros_records=len(windows), accepted=len(windows) * 3,
                          stale_rejected=1, duplicate_rejected=len(windows),
                          sha256=sha256(received).hexdigest())))


def guest_name(index, target, memory, parts):
    name = f"{target}-mem{memory}"
    return name if parts == 1 else name + f"-part{index // 15}"


def batches(windows, parts=1):
    combinations = [(target, memory) for target in ("wasm32", "wasm64", "wasm64_adm16")
                    for memory in range(5)]
    require(type(parts) is int and 1 <= parts <= len(windows) // len(combinations), "invalid batch size")
    for i, (target, memory) in enumerate(combinations * parts):
        # Keep before / event / after together. Each engine on each host
        # consumes the full archive exactly once across the ABI matrix.
        yield i, target, memory, [p for w in windows[i::len(combinations) * parts] for p in w]


def build_guest(args, api, index, target, memory, packets, wrapper=(), *, joint_count=len(NAMES)):
    from robot_state_stream import checksum

    table = args.output / f"expected-{index}.h"
    table.write_text("static const unsigned expected[] = {\n" +
                     "".join(f"{checksum(p)}u,\n" for p in packets) + "};\n")
    flags = ["-mmultimemory", "-madm", "-mmte", f"-DWROS_TEST_SECONDARY={memory}"] if memory else []
    # Keep the compiler's defaults for the baseline. A separate -Oz run
    # exercises exactly the same assertions and frame checks in smaller code.
    if getattr(args, "optimize_size", False):
        flags.append("-Oz")
    guest = args.output / (guest_name(index, target, memory, args.parts) + ".wasm")
    state = args.sdk / "platform/robot_state"
    source = state / "tests/guest.c"
    if getattr(args, "observer_guest", False):
        source = Path(__file__).with_name("robot_state_digit_guest.c")
        flags.extend(["-I", state])
    subprocess.run([*wrapper, args.compiler, target, "-x", "c", *flags, "-include", table.resolve(),
                    "-DWROS_TEST_UNBOUNDED", "-DEXPECTED_HASH=expected[iter]",
                    f"-DPROFILE={api.route['id']}u", f"-DTYPE={api.route['type_id']}u",
                    f"-DCOUNT={joint_count}", f"-DREADS={len(packets)}", "-DBUDGET=8192",
                    source, "-o", guest], check=True)
    return guest


def replay(args, windows):
    from robot_state_abi import attach

    api = RobotState(PROFILE)
    require(args.transcript.read_bytes() == (args.audit / "windows.bin").read_bytes(), "ROS transcript mismatch")
    # Separate ROS timelines have already been checked. For the guest this is
    # a packet corpus in archive order, never a continuous live clock.
    class Peer:
        def __init__(self):
            self.count = 0

        def read(self, deadline):
            require(deadline == 2**63 - 1, "finite deadline")
            packet = packets[self.count]
            self.count += 1
            return packet

    if getattr(args, "signed", False):
        require(args.output.is_absolute() and args.output.is_dir(), "signed replay needs an absolute input directory")
    else:
        args.output.mkdir(parents=True, exist_ok=False)
    for index, target, memory, packets in batches(windows, args.parts):
        inputs = b"".join(struct.pack("<I", len(p)) + p for p in packets)
        digest = sha256(inputs).hexdigest()
        if getattr(args, "signed", False):
            guest = args.output / (guest_name(index, target, memory, args.parts) + ".wasm")
            policy = args.output / str(index) / "main.policy"
            require(guest.is_file() and policy.is_file(), "missing signed guest or policy")
        else:
            guest = build_guest(args, api, index, target, memory, packets)
            policy = None
        for host in args.host:
            for mode in args.engine:
                peer = Peer()
                attach(host, guest, api, mode, peer, policy=policy)
                require(peer.count == len(packets), "short replay")
                print(json.dumps(dict(host=host.name, target=target, memory=memory, mode=mode,
                                      packets=peer.count, sha256=digest,
                                      batch=index, guest_sha256=sha256(guest.read_bytes()).hexdigest(),
                                      **({"policy_sha256": sha256(policy.read_bytes()).hexdigest()}
                                         if policy is not None else {}))), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", required=True, type=Path)
    parser.add_argument("--transcript", required=True, type=Path)
    parser.add_argument("--ros", action="store_true")
    for name in ("output", "compiler", "sdk"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--host", type=Path, action="append")
    parser.add_argument("--engine", action="append", choices=("int", "aot"))
    parser.add_argument("--signed", action="store_true",
                        help="use existing signed guests and per-batch WSEA policies from --output")
    parser.add_argument("--observer-guest", action="store_true",
                        help="application path with one selected workspace, separate from the SDK stress test")
    parser.add_argument("--optimize-size", action="store_true", help="also pass -Oz to the C guest compiler")
    parser.add_argument("--parts", type=int, default=1, help="split each ABI case into disjoint SDK sessions")
    args = parser.parse_args()
    if args.ros:
        relay(read_windows(args.audit), args.transcript)
    elif all((args.host, args.output, args.engine)) and (args.signed or (args.compiler and args.sdk)):
        replay(args, read_windows(args.audit))
    else:
        parser.error("use --ros or specify host, compiler, sdk, output and engine")
