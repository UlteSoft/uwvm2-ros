"""Offline component expectations. Invoke the original body with two independent states and compare the SDK."""

import copy
import math
import threading
from types import SimpleNamespace as NS
from evidence import check, digest

GROUPS = {
    "Robot": "get_stow_pos is_homed is_trajectory_active stop_trajectory wait_command",
    "RobotClient": "is_homed is_moving wait_on_motion_finish wait_on_motion_start",
    "RobotCore": "get_subsystem is_stowed",
    "RobotTrace": "get_trace",
    "RobotCollisionCompute": "is_link_in_collsion was_link_in_collsion",
    "RobotCollisionMgmt": "is_link_in_collsion was_link_in_collsion",
    "Arm": "get_trajectory_time_remaining",
    "Lift": "get_trajectory_time_remaining",
    "Base": "get_trajectory_time_remaining wait_until_at_setpoint wait_while_is_moving contact_thresh_to_motor_current",
    "OmniBase": "get_odom wait_until_at_setpoint wait_while_is_moving set_curr_max_vel_w_r set_curr_max_vel_xy_m set_curr_max_accel_xy_m set_curr_max_accel_w_r",
    "OmniBaseClient": "is_moving",
    "IMUBase": "get_quaternion",
    "PimuBase": "get_tilt_type is_ready_for_sync set_config",
    "StepperBase": "get_stepper_type",
    "StepperHelpers": "get_decay_mode get_toff_time get_temperature get_stepper_type",
    "PowerPeriphBase": "get_periph_power_state",
    "EndOfArmClient": "is_homed wait_on_motion_finish wait_on_motion_start",
    "EndOfArmLoop": "get_rate_log is_homed",
    "Head": "pose",
    "HeadAtlas": "uv",
    "ParallelGripper": "pose servo_rad_to_mm",
    "StretchGripper": "pose",
    "ToolStretchGripper": "get_joint_configuration",
    "EndOfArm": "get_joint_configuration",
}
NAMES = {o + "." + m for o, line in GROUPS.items() for m in line.split()}


class Component:
    def __init__(self, owner, method, second):
        self.owner, self.method, self.second = owner, method, second
        self.args = []
        self.expected = None
        self.changes = {}
        self.events = []
        self.parallel = False

    def setup(self, obj, trace):
        self.events = []
        owner, method, b = self.owner, self.method, self.second
        x = 2 if b else 1
        env = getattr(obj, method).__globals__
        env["__builtins__"].update(hasattr=hasattr, IndexError=IndexError)
        if method == "get_quaternion":
            self.expected = [0.5, -0.5, 0.5, -0.5] if b else [1.0, 0.0, 0.0, 0.0]
            obj.status.update(zip(("qw", "qx", "qy", "qz"), self.expected))
        elif method == "get_tilt_type":
            self.args = [9 if b else 2]
            self.expected = None if b else "Right Tilt"
        elif method == "get_stepper_type":
            self.args = [90 if b else 2]
            self.expected = (
                None if b else ("hello-motor-right-wheel" if owner == "StepperBase" else "hello-motor-omni-1")
            )
        elif method == "get_temperature":
            self.args = [4095 if b else 0]
            self.expected = 280.0 if b else -50.0
        elif method in ("get_toff_time", "get_decay_mode"):
            obj.gains = dict(toff_setting=9 if b else 1, decay_setting=9 if b else 2)
            self.expected = (
                ("Unknown toff time" if b else "16us")
                if method == "get_toff_time"
                else ("Unknown decay mode" if b else "Slow decay")
            )
        elif method == "get_periph_power_state":
            self.args = [0x54 if b else 0x2A]
            self.expected = {
                "power_to_" + n: v
                for n, v in zip("lift omni_0_motor omni_1_motor omni_2_motor arm eoa".split(), [not b, b] * 3)
            }
        elif method == "set_config":
            self.args = [dict(samples=[1, 2, x], gain=x * 0.5)]
            self.changes = dict(config=self.args[0], _dirty_config=True)
        elif method == "is_ready_for_sync":
            obj.params = dict(max_sync_rate_hz=10.0)
            obj.status = dict(motor_sync_drop=0)
            obj.ts_last_motor_sync = 9.99 if b else 9.5
            obj.ts_last_motor_sync_warn = 9.0
            self.expected = not b
            self.changes = dict(
                status=dict(motor_sync_drop=1) if b else dict(motor_sync_drop=0, motor_sync_rate=2.0)
            )
        elif method.startswith("set_curr_max_"):
            param = method.removeprefix("set_curr_max_")
            obj.params = {"motion": {"max": {param: 8.0}}}
            setattr(obj, "curr_max_" + param, 4.0)
            self.args = [None if b else 2.0]
            self.changes = {"curr_max_" + param: 8.0 if b else 2.0}
        elif method == "get_odom":
            obj.status.update(x=x, y=-x, theta=0.5, pose_time_s=1.125)
            self.expected = dict(x=x, y=-x, theta=0.5, time=1.125)
        elif method == "get_trajectory_time_remaining":
            obj.is_trajectory_active = lambda: True
            obj.get_trajectory_ts = lambda: 4.25 if b else 1.5
            obj.trajectory = NS(waypoints=[NS(time=3.75)])
            self.expected = 0 if b else 2.25
        elif method == "is_moving" and owner == "OmniBaseClient":
            obj.status = {"wheel_" + str(i): dict(is_mg_moving=(i != 2 or b)) for i in range(3)}
            self.expected = b
        elif method in ("is_homed", "is_moving") and owner == "RobotClient":
            obj.subsystems = {
                "a": NS(is_homed=lambda: True, is_moving=lambda: False),
                "b": NS(is_homed=lambda: b, is_moving=lambda: b),
                "c": NS(),
            }
            self.expected = b
        elif method == "is_homed" and owner == "Robot":
            obj.lift = obj.arm = NS(motor=NS(status={"pos_calibrated": True}))
            obj.end_of_arm = NS(
                joints=["one", "two"],
                motors={
                    j: NS(params={"req_calibration": j == "two"}, is_calibrated=b) for j in ["one", "two"]
                },
            )
            self.expected = b
        elif method == "is_homed" and owner == "EndOfArmClient":
            obj.joints = ["wrist", "gripper"]
            obj.robot_params = {obj.name: {"devices": {"gripper": {"req_calibration": False}}}}
            obj.status = {"wrist": {"pos_calibrated": False}}
            self.args = ["gripper"] if b else []
            self.expected = b
        elif method == "is_homed" and owner == "EndOfArmLoop":
            obj.status["is_homed"] = b
            self.expected = b
        elif method == "get_rate_log":
            obj.rate_log = {"rate": [1, 2, x]}
            self.expected = obj.rate_log
        elif method == "get_subsystem":
            obj.subsystems = {"arm": {"index": 4}}
            self.args = ["head" if b else "arm"]
            self.expected = None if b else dict(index=4)
        elif method == "is_stowed":
            obj.robot_params = {"tool_A": {"stow": dict(arm=0.5, wrist=0.0)}}
            obj.params = {"tool": "tool_A"}
            obj.status = {
                "arm": dict(pos=0.501),
                "end_of_arm": {"wrist": dict(pos=2 * math.pi + (0.2 if b else 0.05))},
            }
            obj.subsystems = {"arm": True}
            self.expected = not b
        elif method == "get_stow_pos":
            obj.get_subsystem = lambda name: name
            obj.params = {"stow": dict(arm=0.125)}
            obj.end_of_arm = NS(params={"stow": dict(wrist=-0.25)})
            self.args = ["arm" if b else "wrist"]
            self.expected = 0.125 if b else -0.25
        elif method in ("is_link_in_collsion", "was_link_in_collsion"):
            obj.urdf = True
            obj.collision_links = {
                "arm": NS(in_collision=True, was_in_collision=False),
                "lift": NS(in_collision=False, was_in_collision=True),
            }
            self.args = ["arm" if b else "lift"]
            self.expected = b if method.startswith("is") else not b
        elif method == "get_joint_configuration" and owner == "EndOfArm":
            obj.urdf_map = {"j": "wrist"}
            obj.joints = ["wrist"]
            obj.get_joint = lambda name: NS(status=dict(pos=0.25), get_braking_distance=lambda: 0.5)
            obj.params = {"collision_mgmt": {"k_brake_distance": {"wrist": 0.25}}}
            self.args = [{"j": True} if b else {}]
            self.expected = {"j": 0.375 if b else 0.25}
        elif method == "get_joint_configuration":
            obj.get_motor = lambda name: NS(
                status={}, gripper_conversion=NS(status_to_all=lambda s: (0, x * 0.25, 2, 3))
            )
            self.expected = {"joint_gripper_finger_" + j: x * 0.25 for j in ("left", "right")}
        elif method == "servo_rad_to_mm":
            obj.params = dict(kL=5.0, kR=3.0, kX0=1.0, kT0=0.0)
            self.args = [math.pi / 2 if b else 0.0]
            self.expected = 14.0 if b else 6.0
        elif method == "pose":
            if owner == "Head":
                obj.poses = {"target": [x, -x]}
                self.args = ["target", [0.125, 0.25], [0.375, 0.5]]
                # The pinned method uses v_r[0] for both joints.
                self.events = [
                    ("move_to", ("head_pan", x, 0.125, 0.375), {}),
                    ("move_to", ("head_tilt", -x, 0.125, 0.5), {}),
                ]
            else:
                obj.poses = {"target": x}
                self.args = ["target", 0.125, 0.375]
                self.events = [("move_to", (x, 0.125, 0.375), {})]
        elif method == "uv":
            obj.pixel = lambda y, z, row: (y + row, z)
            obj.width, obj.height = 8, 16
            self.args = [x, 4, 1]
            self.expected = ((x + 1) / 8, 0.75)
        elif method == "get_trace":
            obj.robot = NS(value=x)
            obj.trace_cbs = [lambda r, d: dict(d, x=r.value), lambda r, d: dict(d, next=d["x"] + 1)]
            self.expected = dict(x=x, next=x + 1)
        elif method == "contact_thresh_to_motor_current":
            obj.params = {
                "contact_models": {
                    "effort_pct": dict(
                        contact_thresh_translate_default=15,
                        contact_thresh_translate_max=10,
                        contact_thresh_rotate_default=4,
                        contact_thresh_rotate_max=8,
                    )
                }
            }
            obj.translation_effort_pct_to_motor_current = lambda t: (t, t)
            obj.rotation_effort_pct_to_motor_current = lambda t: (-t, t)
            self.args = [not b, -11 if b else None]
            self.expected = (8, -8) if b else (10, 10)
        elif method in ("is_trajectory_active", "stop_trajectory"):
            chain = ["arm", "lift", "base", "end_of_arm", "head"]

            def marker(k):
                def record():
                    trace.append(k)
                    return b and k == "base"

                return record

            for k in chain:
                setattr(obj, k, NS(**{method: marker(k)}))
            if method == "is_trajectory_active":
                self.expected = b
                self.events = chain[:3] if b else chain
            else:
                # Deduplication of equal observations is deliberate for pure recording calls.
                self.events = chain
        elif method.startswith("wait_on_motion_"):
            starting = method.endswith("_start")

            def watch(fn, timeout, do_pull=False):
                trace.append(("wait", fn(), timeout, do_pull))

            obj._wait_on_status = watch
            obj.subsystems = {"arm": NS(is_moving=lambda: b)}
            obj.is_moving = lambda names: b and names == ["arm"]
            if not starting:
                obj.wait_on_motion_start = lambda names: trace.append(("start", names))
            self.args = [["arm"], 0.25]
            if owner == "RobotClient" and not starting:
                self.args.append(b)
                if b:
                    self.events.append(("start", ["arm"]))
            self.events.append(("wait", b if starting else not b, 0.25, owner == "RobotClient"))
        elif method in ("wait_until_at_setpoint", "wait_while_is_moving", "wait_command"):
            self.parallel = True
            env["threading"] = threading
            env["time"].sleep = lambda delay: check(delay == 0.1, "delay")
            count = 2 if owner == "Base" else 3
            gate = threading.Barrier(count, timeout=3)

            def target(i):
                def arrived(*args):
                    gate.wait()
                    trace.append((i, args))
                    return not b or i != 1

                return NS(wait_while_is_moving=arrived, wait_until_at_setpoint=arrived)

            devices = [target(i) for i in range(count)]
            if owner == "OmniBase":
                obj.wheels = devices
            elif owner == "Base":
                obj.left_wheel, obj.right_wheel = devices
            else:
                obj.arm, obj.base, obj.lift = devices
            self.args = [0.6] if method == "wait_until_at_setpoint" else [0.6, False]
            self.events = [(i, (0.5, False) if owner == "Robot" else tuple(self.args)) for i in range(count)]
            self.expected = not b
        else:
            raise AssertionError((owner, method))
        check(method not in vars(obj), ("shadowed method", owner, method))
        return obj, trace

    def observe(self, obj, events):
        if self.parallel:
            events.sort()
        return {k: getattr(obj, k) for k in self.changes}


def component(s, name, path, owner, fn, api, op):
    if name not in NAMES:
        return
    check(s.screen(fn), name)
    cls = s.build(fn, path, owner)
    cases = []
    for second in (False, True):
        c = Component(owner, fn.name, second)
        obj, events = s.instance(cls, fn, c)
        args = copy.deepcopy(c.args)
        value = getattr(obj, fn.name)(*args)
        state = c.observe(obj, events)
        check(
            value == c.expected and events == c.events and state == c.changes,
            (name, second, value, c.expected, events, c.events),
        )
        check(value is not None or events or state or c.args, (op, second))
        direct = s.canonical([value, [events, state]])
        got, observed, req, resp = s.transact(
            api, op, c.args, {}, cls, fn, fixture=Component(owner, fn.name, second)
        )
        check(s.canonical([got, observed]) == direct, op)
        cases.append(
            dict(
                request=req,
                response=resp,
                observation=digest(direct),
                value=s.site._encode(value),
                events=len(events),
                changes=sorted(state),
                parallel=c.parallel,
            )
        )
        if name == "Robot.stop_trajectory":
            break
    check(len({r["observation"] for r in cases}) == len(cases), name)
    return dict(
        level="body",
        component_cases=cases,
        **{k: cases[0][k] for k in ("request", "response", "observation")},
    )
