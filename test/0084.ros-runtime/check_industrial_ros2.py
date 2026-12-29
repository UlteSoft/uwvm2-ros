"""End-to-end read-only MELFA/KHI tests with generated vendor ROS messages and a real UDP ROS graph.

The --site process needs the vendor message packages and ROS 2. Run --client with the
same work directory, a built VM, the industrial driver and the attachment-provisioner.
"""
import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

SAMPLES = {
    "khi_msgs/msg/ActualCurrent": {"actual_current": [0.125, -0.25, 0.5, -1.0, 2.0, 0.0]},
    "khi_msgs/msg/ErrorInfo": {
        "time": "2026-12-13 12:45:06", "stamp": {"sec": 84, "nanosec": 748},
        "error_codes": [-31135, -21080], "error_msgs": ["Motor off", "示例"],
    },
    "melfa_msgs/msg/GpioState": {"interface_name": "io", "bitid": 12, "bitmask": 7,
                                 "bit_send_type": "OUT", "input_data": 35, "output_data": 11},
    "melfa_msgs/msg/ControlMode": {"hand_io_interface": True, "plc_link_io_interface": False,
                                   "safety_io_interface": True, "io_unit_interface": False,
                                   "misc1_io_interface": False, "misc2_io_interface": True,
                                   "misc3_io_interface": False},
    "melfa_msgs/msg/ControllerType": {"controller_type": "CR800"},
}
NS = "uwvm_ros_v2.platform_extension.ros2.v1"


def cases():
    from industrial import ROUTES
    for engine in ("int", "aot"):
        for key, route in sorted(ROUTES.items()):
            yield engine, key, route


def site(directory):
    import rclpy
    from rclpy.serialization import deserialize_message, serialize_message
    from rosidl_runtime_py.set_message import set_message_fields
    from rosidl_runtime_py.utilities import get_message
    from industrial import IndustrialROS2, verify_layout
    from ros_peer import serve

    rclpy.init(args=[])
    node = rclpy.create_node("wros_telemetry_fixture", enable_rosout=False, start_parameter_services=False)
    try:
        for idx, (_, key, route) in enumerate(cases()):
            api = IndustrialROS2(route["version"])
            name = route["type"]
            cls = verify_layout(api, name, get_message)
            expected = SAMPLES[name]
            message = cls()
            set_message_fields(message, expected)
            assert api.decode(name, serialize_message(message), rmw_buffer=True) == expected
            assert deserialize_message(api.encode(name, expected), cls) == message
            pub = node.create_publisher(cls, route["endpoint"], 1)
            stop = threading.Event()

            def publish():
                while not stop.wait(0.025):
                    pub.publish(message)

            worker = threading.Thread(target=publish)
            worker.start()
            path = directory / f"site-{idx}.sock"
            try:
                with socket.socket(socket.AF_UNIX) as listener:
                    listener.settimeout(60)
                    listener.bind(str(path))
                    listener.listen(1)
                    with listener.accept()[0] as conn:
                        serve(conn, key, os.getuid(), 2097152)
            finally:
                stop.set()
                worker.join()
                node.destroy_publisher(pub)
                path.unlink(missing_ok=True)
    finally:
        node.destroy_node()
        rclpy.shutdown()


def client(args):
    from industrial import IndustrialROS2
    from platform_attachment_guest import guest

    for idx, (engine, key, route) in enumerate(cases()):
        api = IndustrialROS2(route["version"])
        sample = SAMPLES[route["type"]]
        response = b"\0" + api.encode(route["type"], sample)
        wasm = args.output / f"read-{idx}.wasm"
        wat = guest(NS, "ros2-endpoint", b"", response, feedback=True)
        subprocess.run(["wat2wasm", "--enable-multi-memory", "-", "-o", wasm], input=wat.encode(), check=True)
        with socket.socket(socket.AF_UNIX) as sock:
            until = time.monotonic() + 15
            while True:
                try:
                    sock.connect(str(args.output / f"site-{idx}.sock"))
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if time.monotonic() > until:
                        raise
                    time.sleep(0.03)
            fd = sock.fileno()
            subprocess.run([args.provisioner, args.vm, args.driver, wasm, "success", "--runtime-" + engine, key],
                           env=dict(os.environ, WROS_TEST_AIMDK_PEER_FD=str(fd)), pass_fds=(fd,),
                           timeout=65, check=True)
        print(engine, key, "passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    role = parser.add_mutually_exclusive_group(required=True)
    role.add_argument("--site", action="store_true")
    role.add_argument("--client", action="store_true")
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    for name in ("vm", "driver", "provisioner"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    if args.client and not all((args.vm, args.driver, args.provisioner)):
        parser.error("--client requires --vm, --driver and --provisioner")
    sys.path.insert(0, str(args.sdk / "platform/ros2/industrial"))
    args.output.mkdir(exist_ok=True, parents=True)
    if args.site:
        site(args.output)
    else:
        client(args)


if __name__ == "__main__":
    main()
