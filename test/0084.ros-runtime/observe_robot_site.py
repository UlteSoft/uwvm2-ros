"""Measure a ROS 2 joint-state site through the same read-only SDK Site adapter.

Use only on an authorized observation graph with an approved site configuration.
The result describes the observed ROS endpoint. It cannot attest a robot serial
number, DDS authentication, actuator behavior or physical safety.
"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import struct
import time

from robot_state import RobotState
from robot_state.peer import NO_DEADLINE_NS, Site


def observe(config, samples, *, max_gap_ns=None, wait_ns=None):
    if type(samples) is not int or samples < 2:
        raise ValueError("at least two samples required")
    for limit in (max_gap_ns, wait_ns):
        if limit is not None and (type(limit) is not int or limit <= 0):
            raise ValueError("invalid qualification limit")
    if not isinstance(config, dict) or not (config.get("publisher") or config.get("publisher_gid")):
        raise ValueError("an approved publisher or GID is required")
    if not {"max_age_ns", "max_future_ns"} <= config.keys():
        raise ValueError("an explicit site clock policy is required")
    api = RobotState(config["profile"])
    if api.kind != "ros2-joint-state":
        raise ValueError("select a full ROS JointState observation profile")
    digest = sha256()
    first = previous = None
    widest = 0
    with ExitStack() as stack:
        site = Site(api, config, stack)
        start = time.monotonic_ns()
        for _ in range(samples):
            deadline = time.monotonic_ns() + wait_ns if wait_ns is not None else NO_DEADLINE_NS
            packet = site.read(deadline)
            state = api.decode(packet)
            if not state.position or api.encode(state) != packet:
                raise ValueError("missing position or inconsistent snapshot")
            stamp = state.sec * 10**9 + state.nanosec
            if first is None:
                first = stamp
            else:
                gap = stamp - previous
                if max_gap_ns is not None and gap > max_gap_ns:
                    raise ValueError(f"source interval {gap} ns exceeds {max_gap_ns} ns")
                widest = max(widest, gap)
            previous = stamp
            digest.update(struct.pack("<I", len(packet)))
            digest.update(packet)
        elapsed = time.monotonic_ns() - start
        gid = site.publisher_gid.hex()
    return dict(scope="ros2_observer", profile=api.route["profile"], topic=config["topic"], publisher_gid=gid,
                samples=samples, joints=len(config["joints"]), first_stamp_ns=first, last_stamp_ns=previous,
                max_gap_ns=widest, elapsed_ns=elapsed, stream_sha256=digest.hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ros-site", type=Path, required=True)
    parser.add_argument("--samples", type=int, required=True)
    parser.add_argument("--max-gap-ns", type=int, help="optional source interval acceptance limit")
    parser.add_argument("--wait-ns", type=int, help="optional per-sample test wait, unbounded by default")
    args = parser.parse_args()
    raw = args.ros_site.read_bytes()
    try:
        result = observe(json.loads(raw), args.samples, max_gap_ns=args.max_gap_ns, wait_ns=args.wait_ns)
    except (KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    result["config_sha256"] = sha256(raw).hexdigest()
    print(json.dumps(result, sort_keys=True))
