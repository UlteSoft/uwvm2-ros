"""Isolated sensor transitions, waypoint states and recorded RPC scheduling for Stretch."""

from types import SimpleNamespace as NS

from evidence import check
from stretch_state import Fixture

MONITOR = {
    "monitor_base_bump_event": ("Base bump event", 2),
    "monitor_base_cliff_event": ("Base cliff event", True),
    "monitor_current": ("High current of: 3.50", 3.5),
    "monitor_dynamixel_flags": (
        "Dynamixel overheating_error on head:joint",
        {"head": {"joint": {"overheating_error": True, "overload_error": False}}},
    ),
    "monitor_guarded_contact": ("Guarded contact lift", {"lift": True}),
    "monitor_over_tilt_alert": ("Over Tilt Alert, side", True),
    "monitor_runstop": ("Runstop activated", True),
    "monitor_voltage": ("Low voltage of: 8.50", 8.5),
    "monitor_wrist_single_tap": ("Wrist single tap: 2", 2),
}
QUEUES = {
    "Pimu.pull_status": ["status"],
    "Pimu.push_command": ["config"],
    "Pimu.trigger_motor_sync": ["motor_sync"],
    "Stepper.pull_status": ["status"],
    "Stepper.push_command": ["command"],
    "Stepper.set_motion_limits": ["motion_limits"],
    "Stepper.turn_menu_interface_on": ["menu_on"],
    "Wacc.pull_status": ["status"],
    "Wacc.push_command": ["config", "command"],
}
ACTIVE = {f"{c}.is_trajectory_active" for c in ("Arm", "Lift", "Base")}
CASES = ACTIVE | set(QUEUES) | {"RobotMonitor." + n for n in MONITOR}


class Events(Fixture):
    def setup(self, obj, trace):
        obj, trace = super().setup(obj, trace)
        name = self.method
        key = self.owner + "." + name
        if key in ACTIVE:
            if self.owner == "Base":
                obj.left_wheel.status["waypoint_traj"] = {"state": "idle"}
                obj.right_wheel.status["waypoint_traj"] = {"state": "active"}
            else:
                obj.motor.status["waypoint_traj"] = {"state": "active"}
        elif key in QUEUES:
            # These are transport recorders. No messages leave the process.
            def enqueue(channel, count, callback):
                check(count == 1 and callable(callback), key)
                trace.append((channel, (obj.transport.payload_out[0], callback.__name__), {}))

            obj.transport.queue_rpc = lambda *a: enqueue("queue_rpc", *a)
            obj.transport.queue_rpc2 = lambda *a: enqueue("queue_rpc2", *a)
            obj.transport.step = lambda **kw: trace.append(("step", (), kw))
            obj.transport.step2 = lambda **kw: trace.append(("step2", (), kw))
            for suffix in QUEUES[key]:
                cb = "rpc_" + suffix + "_reply"

                def receive(*args):
                    raise AssertionError("the offline queue must not deliver replies")

                receive.__name__ = cb
                setattr(obj, cb, receive)
                # The controller method is under test. The external payload encoder
                # contributes an empty body so only the real RPC selector is sent.
                setattr(obj, "pack_" + suffix, lambda buffer, offset: offset)
        else:
            status = dict(
                bump_event_cnt=2,
                cliff_event=True,
                current=3.5,
                voltage=8.5,
                over_tilt_alert=True,
                over_tilt_type="side",
                runstop_event=True,
            )
            obj.robot = NS(
                power_periph=NS(status=status, config=dict(high_current_alert=3.0, low_voltage_alert=10.0)),
                status=dict(power_periph=status),
                wacc=NS(status=dict(single_tap_count=2)),
                head=NS(
                    name="head",
                    motors={"joint": NS(status=dict(overheating_error=True, overload_error=False))},
                ),
                end_of_arm=None,
                lift=NS(name="lift", motor=NS(status=dict(in_guarded_event=True))),
                arm=None,
            )
            initial = {} if isinstance(MONITOR[name][1], dict) else (12.0 if name == "monitor_voltage" else 0)
            obj.monitor_history = {name: initial}
            obj.logger.info = lambda message: trace.append(("info", (message,), {}))
            obj.logger.warn = lambda message: trace.append(("warn", (message,), {}))
        return obj, trace

    def verify(self, result, trace, final):
        key = self.owner + "." + self.method
        if key in ACTIVE:
            check(result is True and not trace, key)
        elif key in QUEUES:
            alt = self.method in ("set_motion_limits", "push_command")
            queue, step = ("queue_rpc2", "step2") if alt else ("queue_rpc", "step")
            check([r[0] for r in trace] == [queue] * len(QUEUES[key]) + [step], key)
            check([r[1][1] for r in trace[:-1]] == ["rpc_" + n + "_reply" for n in QUEUES[key]], key)
            check(all(0 < r[1][0] < 256 for r in trace[:-1]), key)
        else:
            message, expected = MONITOR[self.method]
            kind = "warn" if self.method == "monitor_dynamixel_flags" else "info"
            check(
                final["monitor_history"] == {self.method: expected} and trace == [(kind, (message,), {})], key
            )
