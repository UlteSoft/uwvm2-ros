"""Versioned state packet comparison with independent wire layouts and field expectations."""

import array
import ast
import copy
import math
import struct
from types import SimpleNamespace

from evidence import digest, check

FAMILIES = {"Stepper": (1, 2, 4), "Pimu": (0, 1, 2, 4, 5, 6)}
TARGETS = {"Stepper", "Pimu", "IMUBase"} | {
    f"{name}_Protocol_P{n}" for name, versions in FAMILIES.items() for n in versions
}
BASES = {
    "Stepper_Protocol_P4": "Stepper_Protocol_P2",
    "Pimu_Protocol_P4": "Pimu_Protocol_P2",
    "Pimu_Protocol_P5": "Pimu_Protocol_P4",
    "Pimu_Protocol_P6": "Pimu_Protocol_P5",
}


def receiver(s, path, owner):
    fn = s.declarations(path)[owner, "unpack_status"]
    check(s.screen(fn), owner)
    cls = s.build(fn, path, owner)
    env = cls.unpack_status.__globals__
    if owner == "IMUBase":
        source = path.with_name("hello_utils.py").read_bytes()
        check(
            digest(source) == s.md["profiles"]["body@0.7.31"]["modules"]["stretch_body.hello_utils"],
            "angle helper",
        )
        angle = next(
            n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "deg_to_rad"
        )
        exec(compile(ast.Module([angle], type_ignores=[]), "hello_utils.py", "exec"), env)
    if owner in BASES:
        prior = BASES[owner]
        env[prior] = receiver(s, path, prior)
    if owner.startswith("Pimu_Protocol"):
        env["PimuBase"] = SimpleNamespace(**s.dependencies(path, "PimuBase")[0])
    return cls


def imu(sign):
    values = [sign * i / 4 for i in range(1, 18)]
    values[9:12] = [sign * 90.0, -sign * 45.0, sign * 180.0]
    data = struct.pack("<17f", *values)
    values[9:12] = map(math.radians, values[9:12])
    return data, dict(zip("ax ay az gx gy gz mx my mz roll pitch heading qw qx qy qz bump".split(), values))


def vectors(owner, second):
    sign = -1 if second else 1
    if owner == "IMUBase":
        buf, want = imu(sign)
        return buf, {}, want, []
    protocol = int(owner[-1]) if owner[-1].isdigit() else -1
    width = "Q" if protocol >= 1 else "I"
    ts = 0x100001234 if width == "Q" else 0x80001234
    flags = 0xAAAA if second else 0x5555

    def bit(i):
        return bool(flags & (1 << i))

    if owner.startswith("Stepper"):
        buf = struct.pack("<BfdffI" + width + "fI", 3, 1.25, sign * 3.125, 2.5, -3.25, flags, ts, 3.5, 65539)
        want = dict(
            mode=3,
            current=1,
            pos=sign * 3.125,
            vel=2.5,
            err=-3.25,
            diag=flags,
            timestamp=1,
            debug=3.5,
            guarded_event=65539,
        )
        for i, k in enumerate(
            "pos_calibrated runstop_on near_pos_setpoint near_vel_setpoint is_moving at_current_limit is_mg_accelerating is_mg_moving calibration_rcvd in_guarded_event in_safety_event waiting_on_sync".split()
        ):
            want[k] = bit(i)
        initial = {}
        if protocol < 0:
            calls = [("effort_to_current", 1.25)]
            want["effort"] = 1.25
        else:
            calls = [("effort_ticks_to_current", 1.25), ("current_to_effort_pct", 1)]
            initial["waypoint_traj"] = {}
            buf += struct.pack("<fH", -12.125, 514)
            want.update(
                effort_ticks=1.25,
                effort_pct=1,
                in_sync_mode=bit(14),
                waypoint_traj=dict(
                    setpoint=-12.125, segment_id=514, state="waiting_on_sync" if second else "active"
                ),
            )
            if protocol >= 2:
                want["trace_on"] = bit(15)
        calls.append(("timestamp.set", ts))
        if protocol == 4:
            buf += struct.pack("<f", 12.75)
            want["voltage"] = 1
            calls.append(("get_voltage", 12.75))
        return buf, initial, want, calls
    initial = {"cliff_range": [0.0] * 4}
    buf = imu(sign)[0] + struct.pack(
        "<7fI" + width + "Hf", 1.25, 2.5, -3.75, 1.0, 2.0, 3.0, 4.0, flags, ts, 32769, -0.25
    )
    want = dict(
        voltage=1,
        current=1,
        temp=1,
        cliff_range=[1.0, 2.0, 3.0, 4.0],
        state=flags,
        at_cliff=[bit(i) for i in range(4)],
        timestamp=1,
        bump_event_cnt=32769,
        debug=-0.25,
    )
    for i, k in enumerate(
        "runstop_event cliff_event fan_on buzzer_on low_voltage_alert over_tilt_alert high_current_alert".split(),
        4,
    ):
        want[k] = bit(i)
    calls = [
        ("imu", imu(sign)[0]),
        ("get_voltage", 1.25),
        ("get_current", 2.5),
        ("get_temp", -3.75),
        ("timestamp.set", ts),
    ]
    if protocol < 0:
        calls.append(("get_cpu_temp", None))
        want.update(cpu_temp=1)
    else:
        want.update(charger_connected=bit(11), boot_detected=bit(12))
    if protocol >= 2:
        want["trace_on"] = bit(13)
    if protocol >= 4:
        buf += struct.pack("<f", -0.75)
        calls.append(("get_current_charge", -0.75))
        want["current_charge"] = 1
    if protocol >= 5:
        want["charger_is_charging"] = bit(14)
    if protocol >= 6:
        buf += bytes([23])
        calls.append(("get_tilt_type", 23))
        want["over_tilt_type"] = 1
    return buf, initial, want, calls


class Status:
    def __init__(self, initial, calls):
        self.initial, self.calls = initial, calls

    def setup(self, obj, trace):
        obj.status = copy.deepcopy(self.initial)
        obj.board_info["hardware_id"] = 1

        def log(key):
            def recorded(*args):
                trace.append((key, args[0] if args else None))
                return 1

            return recorded

        for key, _ in self.calls:
            if key == "imu":

                def read(buf):
                    trace.append(("imu", buf[:68].tobytes()))
                    return 68

                obj.imu = SimpleNamespace(status={}, unpack_status=read)
            elif key == "timestamp.set":
                obj.timestamp = SimpleNamespace(set=log(key))
            else:
                setattr(obj, key, log(key))
        return obj, trace


def status_cases(s, path, owner, fn, api, op):
    if fn.name != "unpack_status" or owner not in TARGETS:
        return
    cls = receiver(s, path, owner)
    cases = {}
    for second in (False, True):
        buf, initial, want, calls = vectors(owner, second)
        fixture = Status(initial, calls)
        obj, events = s.instance(cls, fn, fixture)
        data = array.array("B", buf + b"\xa5\xa5")
        kw = {"s": data} if second else {}
        capture = ()
        if second and owner not in ("Pimu", "Stepper"):
            kw["unpack_to"] = copy.deepcopy(initial)
            capture = ("unpack_to",)
        a = [] if second else [data]
        direct_kw = copy.deepcopy(kw)
        ret = obj.unpack_status(*copy.deepcopy(a), **direct_kw)
        check(ret == len(buf) and events == calls, (op, ret, len(buf), events))
        out = direct_kw["unpack_to"] if capture else obj.status
        # P4+ writes current_charge to self.status even with a separate unpack_to.
        # Preserve that distinction when comparing against the pinned vendor code.
        expected_self = copy.deepcopy(initial)
        if capture and "current_charge" in want:
            expected_self["current_charge"] = want.pop("current_charge")
        check(out == want and (not capture or obj.status == expected_self), (op, out, want, obj.status))
        if capture:
            ret = {"return": ret, "outputs": [out]}
        raw = s.canonical([ret, [events, s.state(obj)]])
        value, observed, req, resp = s.transact(api, op, a, kw, cls, fn, fixture=fixture, capture=capture)
        check(raw == s.canonical([value, observed]), op)
        cases["keyword" if second else "positional"] = dict(
            request=req,
            response=resp,
            observation=digest(raw),
            payload=digest(buf),
            size=len(buf),
            capture=list(capture),
            fields=sorted(out),
            events=[k for k, _ in events],
        )
    return dict(
        level="body",
        status_cases=cases,
        **{k: cases["positional"][k] for k in ("request", "response", "observation")},
    )
