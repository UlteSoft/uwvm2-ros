"""Numerical oracles for two pinned, offline Stretch coordinate models."""

from __future__ import annotations

import ast
import math
from abc import ABC, abstractmethod
from functools import cached_property, lru_cache
from types import SimpleNamespace

from evidence import SOURCE, check, digest

VERSION = "body4@2026.10.21.2"


def classes(path, wanted, **globals_):
    nodes = [n for n in ast.parse(path.read_bytes()).body if isinstance(n, ast.ClassDef) and n.name in wanted]
    check(len(nodes) == len(wanted), wanted)
    exec(compile(ast.Module(nodes, type_ignores=[]), str(path), "exec"), globals_)
    return globals_


@lru_cache(None)
def model_type(sha):
    path = SOURCE / VERSION / "stretch4_body/utils/tool_metadata.py"
    check(digest(path.read_bytes()) == sha, "tool metadata release")
    config = dict(
        tool_joints=["finger"],
        tool_links=["link"],
        actuator_command_range=[2.0, 10.0],
        aperture_range=[0.01, 0.09],
        urdf_to_actuator_scale=4.0,
    )
    api = classes(
        path,
        {"ToolConfigurationError", "ToolMetadata", "LinearToolMetadata"},
        ABC=ABC,
        abstractmethod=abstractmethod,
        math=math,
        cached_property=cached_property,
        RobotParams=SimpleNamespace(get_params=lambda: (None, {"fixture": config})),
    )
    return api["LinearToolMetadata"]


def joint_vectors(name):
    # Actuator = offset + span * normalized, URDF = actuator / 4.
    scales = {
        "normalized": (0.0, 1.0),
        "actuator": (2.0, 8.0),
        "command": (2.0, 8.0),
        "urdf": (0.5, 2.0),
        "aperture": (0.01, 0.08),
    }
    for x in (0.0, 0.375, 1.0):
        velocity = 0.125 - x
        if name in ("conversion_gain", "convert_delta"):
            args = ["urdf", "aperture", 0.5 + 2 * x]
            gain = 0.04
            if name == "convert_delta":
                yield [velocity, *args], gain * velocity
            else:
                yield args, gain
            continue
        a, b = name.removesuffix("_velocity").split("_to_")
        start, span = scales[a]
        target, slope = scales[b]
        position = start + x * span
        if name.endswith("_velocity"):
            yield [velocity, position], velocity * slope / span
        else:
            yield [position], target + x * slope


def legacy_vectors(name):
    for x in (0.0, 0.375, 1.0):
        pct, gap = 70.0 * x, 0.09 * x
        rad = gap / 0.342
        yield {
            "aperture_to_finger_rad": ([gap], rad),
            "finger_rad_to_aperture": ([rad], gap),
            "aperture_to_robotis": ([gap], pct),
            "robotis_to_aperture": ([pct], gap),
            "robotis_to_finger": ([pct], rad),
            "finger_to_robotis": ([rad], pct),
            "get_status": (
                [dict(pos_pct=pct, effort=-0.17, vel=0.2)],
                dict(aperture_m=gap, finger_rad=rad, finger_effort=-0.17, finger_vel=0.09 / 70 * 0.1),
            ),
        }[name]


def mechanics(profile, path, owner, fn, build):
    """Independent expectations use travel per revolution and symmetric wheel loads."""
    scalar = (-1.25, 0.0, 2.0)
    axes = {
        ("Arm", "motor_rad_to_translate_m"): 0.05 / math.tau,
        ("Arm", "translate_m_to_motor_rad"): math.tau / 0.05,
        ("Lift", "motor_rad_to_translate_m"): 0.10 / math.tau,
        ("Lift", "translate_m_to_motor_rad"): math.tau / 0.10,
        ("Lift", "translate_to_motor_rad"): math.tau / 0.10,
        ("Arm", "motor_rad_to_translate"): 0.025,
        ("Arm", "translate_to_motor_rad"): 40.0,
        ("Stepper", "current_to_torque"): 0.25,
        ("Stepper", "torque_to_current"): 4.0,
        ("Base", "motor_rad_to_translate"): 0.03,
        ("Base", "translate_to_motor_rad"): 1 / 0.03,
        ("Base", "motor_rad_to_rotate"): 0.15,
        ("Base", "rotate_to_motor_rad"): 1 / 0.15,
    }
    key = owner, fn.name
    if key in axes:
        trials = [([x], x * axes[key]) for x in scalar]
    elif owner in ("Arm", "Lift") and fn.name in (
        "motor_current_to_translate_force",
        "translate_force_to_motor_current",
    ):
        pairs = [(-0.8, -12.5), (0.2, 0.0), (2.2, 25.0)]
        trials = [([a], f) if fn.name.startswith("motor") else ([f], a) for a, f in pairs]
    elif owner == "Base" and fn.name in (
        "motor_current_to_rotation_pseudo_N",
        "motor_current_to_translation_pseudo_N",
    ):
        trials = [
            ([a, b], rot if "rotation" in fn.name else trans)
            for a, b, rot, trans in ((-1.0, 1.0, -5.0, 0.0), (0.0, 0.0, 0.0, 0.0), (2.0, 1.0, 2.5, 37.5))
        ]
    elif owner == "Base" and fn.name in (
        "rotation_pseudo_N_to_motor_current",
        "translation_pseudo_N_to_motor_current",
    ):
        trials = [([x], (x / 5, -x / 5) if "rotation" in fn.name else (x / 25, x / 25)) for x in scalar]
    else:
        return None

    cls = build(fn, path, owner)

    def angles(method):
        helpers = path.with_name("hello_utils.py")
        tree = ast.parse(helpers.read_bytes())
        defs = [
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("rad_to_deg", "deg_to_rad")
        ]
        check(len(defs) == 2, (profile, path))
        exec(compile(ast.Module(defs, []), str(helpers), "exec"), method.__globals__)

    if owner == "Base" and fn.name in ("motor_rad_to_rotate", "rotate_to_motor_rad"):
        sibling = "motor_rad_to_translate" if fn.name == "motor_rad_to_rotate" else "translate_to_motor_rad"
        (base,) = [
            n for n in ast.parse(path.read_bytes()).body if isinstance(n, ast.ClassDef) and n.name == owner
        ]
        (helper,) = [n for n in base.body if isinstance(n, ast.FunctionDef) and n.name == sibling]
        method = getattr(build(helper, path, owner), sibling)
        angles(method)
        setattr(cls, sibling, method)
    if key in (
        ("Base", "motor_rad_to_translate"),
        ("Base", "translate_to_motor_rad"),
        ("Lift", "translate_to_motor_rad"),
    ):
        angles(getattr(cls, fn.name))

    def factory():
        obj = cls()
        obj.params = dict(
            chain_pitch=0.0125,
            chain_sprocket_teeth=12,
            gr_spur=3.0,
            pinion_t=20,
            belt_pitch_m=0.005,
            force_N_per_A=12.5,
            i_feedforward=0.2,
            holding_torque=0.5,
            rated_current=2.0,
            wheel_separation_m=0.4,
            wheel_diameter_m=0.12,
            gr=2.0,
        )
        obj.motor_rad_2_arm_m = 0.025
        return obj

    return cls, factory, trials


def probe(profile, path, owner, fn, site_api, op, md, build, transact, canonical):
    if (
        owner == "RobotJoints"
        and profile == VERSION
        and ("_to_" in fn.name or fn.name in ("convert_delta", "conversion_gain"))
    ):
        cls = build(fn, path, owner)
        sha = md["profiles"][profile]["modules"]["stretch4_body.utils.tool_metadata"]
        model = model_type(sha)
        cls.get_gripper_model = lambda self, method: model("fixture")
        factory = cls
        trials = joint_vectors(fn.name)
    elif (
        (owner, profile)
        in {
            ("Pimu", "body@0.1.9"),
            ("PimuBase", "body@0.7.31"),
            ("StepperHelpers", VERSION),
            ("Stepper_Protocol_P4", "body@0.7.31"),
        }
        and fn.name
        in (
            "get_temp",
            "get_voltage",
            "get_current_charge",
            "get_current_efuse",
            "get_current_shunt",
            "get_current",
        )
        and (fn.name != "get_current" or owner == "Pimu")
    ):
        cls = build(fn, path, owner)

        def factory():
            obj = cls()
            obj.board_info = {"hardware_id": 0}
            return obj

        def reading(raw):
            if fn.name == "get_voltage":
                return 20.0 * raw / 1024 - (0.3 if owner.startswith("Stepper") else 0.0)
            if fn.name == "get_temp":
                return (3300.0 * raw / 1024 - 400.0) / 19.5
            scale = {
                "get_current_charge": 0.215,
                "get_current_efuse": 0.224,
                "get_current_shunt": 0.408,
                "get_current": 0.408,
            }
            return (3.3 * raw / 1024) / scale[fn.name]

        trials = [([raw], reading(raw)) for raw in (0, 512, 1023)]
    elif (owner, profile) in {("StepperBase", "body@0.7.31"), ("StepperHelpers", VERSION)} and fn.name in (
        "current_to_effort_pct",
        "effort_pct_to_current",
    ):
        cls = build(fn, path, owner)

        def factory():
            obj = cls()
            obj.gains = {"iMax_pos": 4.0, "iMax_neg": -2.0}
            return obj

        # Asymmetric synthetic limits distinguish sign errors from saturation errors.
        if fn.name == "current_to_effort_pct":
            trials = [([-3.0], -100.0), ([-0.5], -25.0), ([0.0], 0.0), ([1.0], 25.0), ([6.0], 100.0)]
        else:
            trials = [([-130.0], -2.0), ([-25.0], -0.5), ([0.0], 0.0), ([25.0], 1.0), ([130.0], 4.0)]
    elif owner == "GripperConversion" and profile == "body@0.7.31":
        cls = classes(path, {owner})[owner]

        def factory():
            return cls(
                dict(
                    finger_length_m=0.171,
                    open_aperture_m=0.09,
                    closed_aperture_m=0.0,
                    open_robotis=70.0,
                    closed_robotis=0.0,
                )
            )

        trials = legacy_vectors(fn.name)
    else:
        mechanical = mechanics(profile, path, owner, fn, build)
        if not mechanical:
            return None
        cls, factory, trials = mechanical
    records = []

    def matches(a, b):
        if isinstance(b, tuple):
            return isinstance(a, tuple) and len(a) == len(b) and all(matches(x, y) for x, y in zip(a, b))
        if isinstance(b, dict):
            return isinstance(a, dict) and a.keys() == b.keys() and all(matches(a[k], b[k]) for k in b)
        return type(a) in (int, float) and math.isclose(a, b, abs_tol=1e-10, rel_tol=1e-10)

    for args, expected in trials:
        direct = getattr(factory(), fn.name)(*args)
        value, observed, req, reply = transact(site_api, op, args, {}, cls, fn, factory)
        check(
            matches(value, expected) and matches(direct, expected) and canonical(value) == canonical(direct),
            (op, args, expected, direct, value),
        )
        if isinstance(expected, tuple):
            value, expected = list(value), list(expected)
        records.append(dict(args=args, expected=expected, value=value, request=req, response=reply))
    return dict(
        level="body",
        request=records[-1]["request"],
        response=records[-1]["response"],
        observation=digest(canonical(records)),
        numerical=records,
    )
