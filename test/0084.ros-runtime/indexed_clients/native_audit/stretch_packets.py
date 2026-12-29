"""Compare vendor reply handlers and binary encoders with the disconnected SDK endpoint.

The opcode and layout tables below are independent test vectors. Never load device modules.
Only the bodies and scalar helpers from the pinned release run. Other components are recorded.
"""

import array
import copy
import struct
from evidence import check, digest

# Separate release families use different scopes for the same opcodes.
BASE = dict(
    board_info=18,
    command=2,
    gains=6,
    menu_on=16,
    motion_limits=20,
    read_gains_from_flash=14,
    status=4,
    trigger=10,
    load_test=8,
)
CALLBACKS = {
    "Stepper": BASE,
    "StepperBase": BASE,
    "Pimu_Protocol_P3": dict(load_test_pull=16, load_test_push=18),
    "Wacc_Protocol_P3": dict(load_test_pull=14, load_test_push=12),
    "Stepper_Protocol_P3": dict(command=2, load_test_pull=32, load_test_push=8, status_aux=30),
    "Stepper_Protocol_P5": dict(read_stepper_type_from_flash=36, write_stepper_type_to_flash=34),
}
OPCODES = {
    owner + ".rpc_" + kind + "_reply": value
    for owner, items in CALLBACKS.items()
    for kind, value in items.items()
}
PACK = {
    "Stepper": "command trigger gains",
    "StepperBase": "command trigger gains",
    "Stepper_Protocol_P4": "gains",
    "Stepper_Protocol_P1": "trajectory_segment",
    "Wacc": "command config",
    "Pimu": "config",
    "PimuBase": "config",
}
UNPACK = {
    "Stepper": "gains",
    "StepperBase": "board_info gains",
    "Stepper_Protocol_P4": "gains",
    "Pimu_Protocol_P3": "status_aux",
    "Stepper_Protocol_P3": "status_aux",
}
PACKERS = {
    owner + "." + prefix + kind
    for prefix, table in [("pack_", PACK), ("unpack_", UNPACK)]
    for owner, items in table.items()
    for kind in items.split()
}
GAINS = "pKp_d pKi_d pKd_d pLPF pKi_limit vKp_d vKi_d vKd_d vLPF vKi_limit vTe_d iMax_pos iMax_neg phase_advance_d pos_near_setpoint_d vel_near_setpoint_d vel_status_LPF effort_LPF safety_stiffness i_safety_feedforward".split()
FLAGS = "safety_hold enable_runstop enable_sync_mode enable_guarded_mode flip_encoder_polarity flip_effort_polarity enable_vel_watchdog".split()


def vector(owner, method, second):
    # All floats are distinct and exactly representable in binary32.
    f = [(-1 if second else 1) * (i + 1) / 8 for i in range(40)]
    flags = [(i + int(second)) % 2 for i in range(7)]
    word = 0x1234FEDC if second else 0x98765432
    byte = 0xF3 if second else 0x0B
    if method.endswith("_gains"):
        if owner == "Stepper":
            flags = flags[:-1]
        bits = sum(b << i for i, b in enumerate(flags))
        data = {**dict(zip(GAINS, f)), **dict(zip(FLAGS, flags))}
        buf = struct.pack("<20fB", *f[:20], bits)
        if owner == "Stepper_Protocol_P4":
            data["voltage_LPF"] = f[20]
            buf += struct.pack("<f", f[20])
        return buf, {"gains_flash" if method.startswith("unpack_") and owner != "Stepper" else "gains": data}
    if method == "pack_trigger":
        return struct.pack("<If", word, f[2]), dict(_trigger=word, _trigger_data=f[2])
    if method == "pack_trajectory_segment":
        segment = [*f[:7], byte]
        return struct.pack("<7fB", *segment), dict(_waypoint_traj_segment=segment)
    if method == "pack_command" and owner == "Wacc":
        return struct.pack("<BBI", *flags[:2], word), dict(
            _command=dict(d2=flags[0], d3=flags[1], trigger=word), ext_command_cb=None
        )
    if method == "pack_command":
        v = [1 + int(second), *f[:7], byte]
        return struct.pack("<B7fB", *v), dict(
            _command=dict(
                zip(
                    "mode x_des v_des a_des stiffness i_feedforward i_contact_pos i_contact_neg incr_trigger".split(),
                    v,
                )
            )
        )
    if method == "pack_config" and owner == "Wacc":
        v = [8, *f[:2], byte, byte - 1, f[2]]
        return struct.pack("<B2f2Bf", *v), dict(
            config=dict(
                zip(
                    "accel_range_g accel_LPF ana_LPF accel_single_tap_dur accel_single_tap_thresh accel_gravity_scale".split(),
                    v,
                )
            )
        )
    if method == "pack_config":
        config = dict(
            cliff_zero=f[:4], mag_offsets=f[9:12], mag_softiron_matrix=f[12:21], gyro_zero_offsets=f[21:24]
        )
        config.update(zip("cliff_thresh cliff_LPF voltage_LPF current_LPF temp_LPF".split(), f[4:9]))
        config.update(
            zip(
                "stop_at_cliff stop_at_runstop stop_at_tilt stop_at_low_voltage stop_at_high_current".split(),
                flags[:5],
            )
        )
        config.update(
            zip(
                "rate_gyro_vector_scale gravity_vector_scale accel_LPF bump_thresh low_voltage_alert high_current_alert over_tilt_alert".split(),
                f[24:31],
            )
        )
        return struct.pack("<9f5B22f", *f[:9], *flags[:5], *f[9:31]), dict(config=config)
    if method == "unpack_status_aux" and owner == "Pimu_Protocol_P3":
        foo = -32768 if second else 32767
        return struct.pack("<h", foo), dict(status_aux=dict(foo=foo))
    if method == "unpack_status_aux":
        vs = [65535, 0, 4711, 31337, 255][:: (-1 if second else 1)]
        return struct.pack("<5H", *vs), dict(
            status_aux=dict(
                zip("cmd_cnt_rpc cmd_cnt_exec cmd_rpc_overflow sync_irq_cnt sync_irq_overflow".split(), vs)
            )
        )
    check(method == "unpack_board_info", method)
    protocol = "p5" if second else "p4"
    info = dict(
        board_variant="Stepper.2",
        hardware_id=2,
        firmware_version="v0.7" + protocol,
        protocol_version=protocol,
    )
    blob = struct.pack("<20s20s", info["board_variant"].encode(), info["firmware_version"].encode())
    if second:
        blob += b"\x06"
        info.update(stepper_type=1)  # get_stepper_type is a recorded dependency
    return blob, dict(board_info=info)


class Context:
    def __init__(self, method, initial):
        self.method, self.initial = method, initial

    def setup(self, obj, trace):
        env = getattr(obj, self.method).__globals__
        env["__builtins__"]["print"] = lambda *a, **kw: trace.append(("print", a, kw))
        vars(obj).update(copy.deepcopy(self.initial))
        return obj, trace


def callback(name, variant):
    code = OPCODES[name]
    test = name.endswith(("load_test_reply", "load_test_pull_reply"))
    initial = {}
    payload = array.array("B", [6, 223, 0, 7])
    if test:
        buf = initial["load_test_payload"] = array.array("B", range(256)) * 4
        payload = buf[1:] + buf[:1]
        if variant == "corrupt":
            payload[511] ^= 0x42
    arg = array.array("B", [255 if variant == "unexpected" else code]) + payload

    def validate(result, trace, state):
        check(result is None, name)
        if variant == "unexpected":
            check(
                len(trace) == 1
                and trace[0][0] == "print"
                and trace[0][1][0].startswith("Error RPC_REPLY_")
                and trace[0][1][-1] == 255,
                name,
            )
            if test:
                check(state["load_test_payload"] == buf, name)
        elif test:
            check(state["load_test_payload"] == payload, name)
            bad = [args for key, args, _ in trace if key == "print" and "bad data" in args[0]]
            check(
                len(bad) == int(variant == "corrupt") and (not bad or bad[0][1:] == (payload[511], buf[512])),
                name,
            )
            check(len(trace) == len(bad) + int("pull" in name), name)
        elif "read_stepper_type" in name:
            check(
                trace == [("get_stepper_type", (6,), {})] and state["board_info"]["stepper_type"] == 1, name
            )
        else:
            kind = name.split(".rpc_")[1].removesuffix("_reply")
            next_method = {
                "read_gains_from_flash": "gains",
                "status": "status",
                "board_info": "board_info",
                "status_aux": "status_aux",
            }.get(kind)
            if name == "Stepper_Protocol_P3.rpc_command_reply":
                next_method = "command_reply"
            expected = [("unpack_" + next_method, (payload,), {})] if next_method else []
            check(trace == expected, (name, trace))

    return initial, [arg], {}, (), validate, dict(opcode=arg[0], payload=digest(payload.tobytes()))


def binary(owner, method, second):
    buf, fields = vector(owner, method, second)
    offset = 7 if second else 3
    writing = method.startswith("pack_")
    if writing:
        original = bytearray([0xA5]) * (offset + len(buf) + 9)
        want = original.copy()
        want[offset : offset + len(buf)] = buf
        args = [array.array("B", original), offset]
        kw = dict(s=args[0], sidx=offset) if second else {}
        capture = ("s" if second else 0,)
        initial = fields
    else:
        args = [array.array("B", buf + b"\x99\x88")]
        kw = dict(s=args[0]) if second else {}
        capture = ()
        initial = {key: {} for key in fields}

    def validate(result, trace, state):
        if writing:
            check(
                result["return"] == offset + len(buf)
                and len(result["outputs"]) == 1
                and result["outputs"][0].tobytes() == want,
                (owner, method),
            )
            check(not trace, method)
        else:
            check(
                result == len(buf) and all(state[k] == v for k, v in fields.items()),
                (owner, method, fields, state),
            )
            check(
                trace
                == ([("get_stepper_type", (6,), {})] if second and method == "unpack_board_info" else []),
                method,
            )

    return (
        initial,
        [] if kw else args,
        kw,
        capture,
        validate,
        dict(payload=digest(buf), size=len(buf), offset=offset if writing else 0, capture=list(capture)),
    )


def packets(s, name, path, owner, fn, api, op):
    if name not in OPCODES and name not in PACKERS:
        return None
    check(s.screen(fn), name)
    cls = s.build(fn, path, owner)
    if owner == "Stepper_Protocol_P4":
        # The upstream protocol override delegates the common part to its base.
        base = s.declarations(path)["StepperBase", fn.name]
        check(s.screen(base), name)
        getattr(cls, fn.name).__globals__["Stepper_Protocol_P3"] = s.build(base, path, "StepperBase")
    variants = ["expected", "unexpected"] if name in OPCODES else ["positional", "keyword"]
    if name.endswith(("load_test_reply", "load_test_pull_reply")):
        variants.append("corrupt")
    cases = {}
    for variant in variants:
        data = callback(name, variant) if name in OPCODES else binary(owner, fn.name, variant == "keyword")
        initial, args, kw, capture, validate, details = data
        fixture = Context(fn.name, initial)
        obj, trace = s.instance(cls, fn, fixture)
        a, k = copy.deepcopy((args, kw))
        direct = getattr(obj, fn.name)(*a, **k)
        if capture:
            direct = {"return": direct, "outputs": [a[i] if type(i) is int else k[i] for i in capture]}
        state = s.state(obj)
        validate(direct, trace, state)
        got, obs, req, reply = s.transact(api, op, args, kw, cls, fn, fixture=fixture, capture=capture)
        want = s.canonical([direct, [trace, state]])
        check(want == s.canonical([got, obs]), (name, variant))
        cases[variant] = dict(
            request=req, response=reply, observation=digest(want), events=[row[0] for row in trace], **details
        )
    check(len({v["observation"] for v in cases.values()}) == len(cases), name)
    return dict(
        level="body",
        packet_cases=cases,
        **{k: cases[variants[0]][k] for k in ("request", "response", "observation")},
    )
