"""Isolate packing time after reading cached model joint vectors. No physics in these timings."""

import json
import math
import os
import statistics
import time
from itertools import chain
from pathlib import Path

from core_timing import cpus
from evidence import ROOT, check, guard
from robot_state.state import HEADER, ROUTES, JointState, RobotState


# Original fixed-layout branch. Dynamic and typed profiles are never timed.
def reference(self, sample):
    if self.kind in ("ros2-joint-state", "digit-observation") or not isinstance(sample, JointState):
        raise ValueError("wrong observation type for this profile")
    n = len(sample.names)
    if self._names and tuple(sample.names) == self._names:
        channels = [sample.position]
        flags = 0
        if len(sample.velocity):
            channels.append(sample.velocity)
            flags |= 1
        if len(sample.effort):
            channels.append(sample.effort)
            flags |= 2
        if (
            type(sample.stamp_ns) is not int
            or not 0 <= sample.stamp_ns < 1 << 64
            or any(len(a) != n or not all(map(math.isfinite, a)) for a in channels)
        ):
            raise ValueError("invalid model sample")
        head = HEADER.pack(b"WRS1", self.route["id"], sample.stamp_ns, n, flags)
        return head + self._formats[len(channels)].pack(*chain.from_iterable(zip(self._labels, *channels)))
    raise ValueError("expected a fixed layout")


def trial(cpu, group, name):
    os.sched_setaffinity(0, {cpu})
    api = RobotState(next(k for k in ROUTES if ROUTES[k]["name"] == name))
    pos = [i + 0.5 for i in range(len(api.expected))]
    vel = [-i / 2 for i in range(len(pos))]

    def before():
        return reference(api, JointState(42, api.expected, pos, vel))

    def after():
        return api._motion(42, pos, vel)

    n = 3000
    expected = before()
    check(expected == after() == api.encode(JointState(42, api.expected, pos, vel)), name)

    def elapsed(fn):
        start = time.thread_time_ns()
        for _ in range(n):
            packet = fn()
        ns = time.thread_time_ns() - start
        check(packet == expected and os.sched_getaffinity(0) == {cpu}, name)
        return ns

    pairs = []
    for i in range(9):
        a, b = (elapsed(before), elapsed(after)) if i % 2 else (elapsed(after), elapsed(before))
        if i:
            pairs.append([a, b] if i % 2 else [b, a])
    return dict(
        cpu=cpu,
        group=group,
        profile=name,
        iterations=n,
        pairs=pairs,
        speedup=statistics.median(a / b for a, b in pairs),
    )


def run():
    guard()
    affinity = os.sched_getaffinity(0)
    groups = {g: cpus(Path("/sys/devices/cpu_" + g + "/cpus")) for g in ("core", "atom")}
    if not all(groups.values()):
        groups = {"host": sorted(affinity)}
    data = []
    try:
        for group, choices in groups.items():
            cpu = choices[len(choices) // 2]
            for profile in ("mj-bd-atlas", "mj-bd-stretch", "mj-agility-digit-v3", "mj-unitree-g1"):
                data.append(trial(cpu, group, profile))
                print(cpu, profile, round(data[-1]["speedup"], 3))
    finally:
        os.sched_setaffinity(0, affinity)
    (ROOT / "simulation/motion.json").write_text(json.dumps(data) + "\n")


if __name__ == "__main__":
    run()
