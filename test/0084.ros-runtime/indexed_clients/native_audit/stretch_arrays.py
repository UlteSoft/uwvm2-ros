"""Run the NumPy-dependent bodies using the interpreter matching the offline wheel."""

import json
import math
from types import SimpleNamespace as NS

import numpy as np
from evidence import OUT, guard, check, digest, output
import stretch_run as s

CALIB = "MobileBaseImuCalibrator"
METRICS = {
    "calculate_error",
    "initial_parameters",
    "pack_parameters",
    "parameter_error_term",
    "set_soft_constraints",
    "unpack_parameters",
}
BASE = {"base_vel_to_motor_vel", "motor_vel_to_base_vel", "compute_wheel_acceleration"}


def build(path, owner, fn):
    cls = s.build(fn, path, owner)
    for member in METRICS if owner == CALIB else (fn.name,):
        source = s.declarations(path)[owner, member]
        check(s.screen(source), member)
        method = getattr(s.build(source, path, owner), member)
        method.__globals__.update(np=np)
        method.__globals__["__builtins__"]["hasattr"] = hasattr
        setattr(cls, member, method)
    return cls


class Arrays:
    def __init__(self, owner, method, second):
        self.owner, self.method, self.second = owner, method, second
        self.expected = None
        self.changed = {}

    def setup(self, obj, trace):
        b = self.second
        sign = -1 if b else 1
        if self.owner == CALIB:
            # Four equally spaced points in an XZ circle with known center and radius.
            center = np.array([1.0, -2.0, 3.0]) * sign
            normal = np.array([0.0, 1.0, 0.0])
            axis = np.array([0.0, 0.5, 0.0])
            gravity = np.array([0.0, 0.0, -9.75])
            radius = 3.0 if b else 2.0
            params = np.array([*center, *normal, radius, *axis, *gravity])
            parts = (center[:, None], normal[:, None], radius, axis[:, None], gravity[:, None])
            obj.num_parameters = 13
            obj.magnetometer_data = center + np.array(
                [[2.0, 0, 0], [-2.0, 0, 0], [0.0, 0, 2.0], [0.0, 0, -2.0]]
            )
            obj.rate_gyro_data = np.tile(axis, (4, 1))
            obj.accelerometer_data = np.tile(gravity, (4, 1))
            obj.initial_center = center[:, None]
            obj.initial_normal = normal[:, None]
            obj.initial_radius = 2.0
            self.args = [params]
            if self.method == "pack_parameters":
                self.args = [center, normal, radius, axis, gravity]
                self.expected = params
            elif self.method == "unpack_parameters":
                self.expected = parts
            elif self.method == "initial_parameters":
                self.args = []
                self.expected = params.copy()
                self.expected[6] = 2.0
            elif self.method == "set_soft_constraints":
                self.changed = dict(
                    zip(
                        "initial_center initial_normal initial_radius initial_turn_axis initial_gravity".split(),
                        parts,
                    )
                )
            elif self.method == "parameter_error_term":
                self.expected = 30.0 if b else 0.0
            elif self.method == "calculate_error":
                self.expected = 31.0 if b else 0.0
        else:
            obj.H0 = np.array([[1.0, 1.0, 0.0], [1.0, -1.0, 0.0], [0.0, 0.0, 2.0]])
            obj.H0_inv = obj.H0 * 0.5
            obj.H0_inv[2, 2] = 0.5
            obj.params = {"gr": 4.0}
            v = np.array([1.0, -0.25, 0.5]) * sign
            u = np.array([3.0, 5.0, 4.0]) * sign
            if self.method == "base_vel_to_motor_vel":
                self.args = [v]
                self.expected = u
            elif self.method == "motor_vel_to_base_vel":
                self.args = [u]
                self.expected = v
            elif self.method == "compute_wheel_acceleration":
                obj.wheels = [NS(status={"vel": x}) for x in [4.0, 8.0, -4.0]]
                obj.status = dict(wheel0_vel=4.0, wheel1_vel=8.0, wheel2_vel=-4.0)
                self.args = [np.array([1.0, 2.0, -1.0] if b else [2.0, 0.0, 3.0]), 2.0]
                self.expected = np.array([0.0, 0.0, 0.0] if b else [2.0, -4.0, 8.0])
            elif self.method == "get_base_pose":
                body = NS(
                    xpos=np.array([0.25, -0.5, 1.0]),
                    xmat=np.array([0.0, -sign, 0.0, sign, 0.0, 0.0, 0.0, 0.0, 1.0]),
                )

                def lookup(name):
                    check(name == "base_link", name)
                    trace.append(name)
                    return body

                obj.mujoco_server = NS(mjdata=NS(body=lookup))
                self.args = []
                self.expected = np.array([0.25, -0.5, sign * math.pi / 2])
        check(self.method not in vars(obj), self.method)
        return obj, trace

    def observe(self, obj, trace):
        return {k: getattr(obj, k) for k in self.changed}


def run():
    guard()
    records = json.loads((OUT / "hello_robot.json").read_text())
    count = 0
    for name, version, mod, h, owner, method, desc, path in s.locate():
        if not (
            (owner == CALIB and method in METRICS)
            or (owner in ("OmniBase", "BaseController") and method in BASE)
            or name == "BaseController.get_base_pose"
        ):
            continue
        original = records[name]
        check(
            original["level"] == "dispatch"
            and original["version"] == version
            and original["module_sha256"] == h
            and "rejection" not in original,
            name,
        )
        api = s.site.HelloRobot(version)
        op = mod + "." + name
        fn = s.declarations(path)[owner, method]
        check(original["source"] == mod + ":" + str(fn.lineno), name)
        cls = build(path, owner, fn)
        cases = []
        for b in (False, True):
            fixture = Arrays(owner, method, b)
            obj, trace = s.instance(cls, fn, fixture)
            args = s.canonical(fixture.args)
            value = getattr(obj, method)(*fixture.args)
            check(s.canonical(fixture.args) == args, name)
            state = fixture.observe(obj, trace)
            expect = [
                fixture.expected,
                [["base_link", "base_link"] if method == "get_base_pose" else [], fixture.changed],
            ]
            raw = s.canonical([value, [trace, state]])
            check(raw == s.canonical(expect), (name, value, expect))
            got, obs, req, resp = s.transact(
                api, op, fixture.args, {}, cls, fn, fixture=Arrays(owner, method, b)
            )
            check(s.canonical([got, obs]) == raw, op)
            cases.append(dict(request=req, response=resp, observation=digest(raw), expected=json.loads(raw)))
        check(cases[0]["observation"] != cases[1]["observation"], name)
        original.pop("reason", None)
        original.update(
            level="body",
            array_cases=cases,
            **{k: cases[0][k] for k in ("request", "response", "observation")},
        )
        count += 1
    check(count == 13, count)
    output("hello_robot", records)


if __name__ == "__main__":
    run()
