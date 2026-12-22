"""Compile full generated bridges. Link an offline subset against unmodified libfranka sources."""

import json
import math
import os
import subprocess
import sys
import sysconfig
from concurrent.futures import ThreadPoolExecutor

import pybind11
from evidence import ROOT, SITE, SOURCE, check, digest, guard, names, output

HERE = SITE / "franka"
BUILD = ROOT / "cpp"
VERSIONS = ("0.20.4", "0.6.0", "0.21.3", "0.12.1")
DB = json.loads((HERE / "native_types.json").read_bytes())
VER = VERSIONS[0]
TREE = SOURCE / ("libfranka@" + VER)
SELECTED = {*range(23), 27, 28, 49, 71, 72, 118, 119, 122, 123, 157, 158, 159}
FLAGS = [
    "-I" + str(ROOT / "tools/usr/include/eigen3"),
    "-I" + str(ROOT / "deps/cmeel.prefix/include"),
    "-I" + str(ROOT / "tools/usr/include"),
]


def syntax(v):
    base = SOURCE / ("libfranka@" + v)
    includes = [base / "include", base / "src", SOURCE / ("common@" + v)]
    subprocess.run(
        [
            sys.executable,
            str(HERE / "build_native.py"),
            "--version",
            v,
            *[z for p in includes for z in ("--include", str(p))],
            "--output",
            str(BUILD / ("fk" + v)),
            "--syntax-only",
        ],
        env=dict(os.environ, CXXFLAGS=" ".join(FLAGS)),
        check=True,
    )


def source(v):
    return (BUILD / ("fk" + v) / "franka_bridge.cpp").read_text()


def build():
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(syntax, VERSIONS))
    code = source(VER)
    lines = code[: code.index("static Object invoke_0(")].splitlines()
    functions = code.splitlines()

    def original(i):
        return next(l for l in functions if l.startswith("static Object invoke_" + str(i) + "("))

    lines.extend(original(i) for i in sorted(SELECTED))
    lines += ["}", "PYBIND11_MODULE(offline_franka,m){"]
    for i in sorted(SELECTED):
        lines.append('m.def("f' + str(i) + '",&franka_bridge::invoke_' + str(i) + ");")
    lines.append("}")
    tu = BUILD / "offline_franka.cpp"
    tu.write_text("\n".join(lines))
    src = [tu] + [
        TREE / "src" / (n + ".cpp")
        for n in ("control_types", "duration", "lowpass_filter", "control_tools", "rate_limiting", "errors")
    ]

    def compile_one(unit):
        obj = BUILD / (unit.stem + ".o")
        subprocess.run(
            [
                os.environ["CXX"],
                "-std=c++17",
                "-fPIC",
                "-fvisibility=hidden",
                "-ffunction-sections",
                "-I" + str(TREE / "include"),
                "-I" + str(TREE / "src"),
                "-I" + str(SOURCE / ("common@" + VER)),
                "-I" + str(HERE),
                "-I" + pybind11.get_include(),
                "-I" + sysconfig.get_path("include"),
                *FLAGS,
                "-c",
                str(unit),
                "-o",
                str(obj),
            ],
            check=True,
        )
        return str(obj)

    with ThreadPoolExecutor(4) as pool:
        objs = list(pool.map(compile_one, src))
    subprocess.run(
        [os.environ["CXX"], "-shared", "-Wl,--gc-sections", *objs, "-o", str(BUILD / "offline_franka.so")],
        check=True,
    )


def name(m):
    return m["owner"] + "::" + m["name"]


def test():
    sys.path.insert(0, str(BUILD))
    from types import SimpleNamespace

    import offline_franka

    receiver = {}
    ctx = SimpleNamespace(receiver=lambda cls: receiver[cls])
    rows = {}
    wanted = set(names("franka"))
    for v in VERSIONS:
        text = source(v)
        for idx, m in enumerate(DB[v]["api"]["methods"]):
            op = name(m)
            if op not in wanted:
                continue
            check('{"' + m["mangled"] + '",&invoke_' + str(idx) + "}" in text, op)
            record = rows.setdefault(op, dict(level="compiled", source=m["header"], versions={}))
            record["versions"].setdefault(v, []).append(m["mangled"])
    vec = [i / 8 for i in range(7)]
    unit = [float(i % 5 == 0) for i in range(16)]
    elbow = [0.2, 1.0]

    def call(idx, **args):
        method = DB[VER]["api"]["methods"][idx]
        value = getattr(offline_franka, "f" + str(idx))(ctx, args)
        record = rows[name(method)]
        record["level"] = "linked"
        data = json.dumps([args, value], sort_keys=True, allow_nan=False).encode()
        record.setdefault("cases", []).append([method["mangled"], digest(data)])
        return value

    for i, key, field, values, ix in [
        (0, "torques", "tau_J", vec, 16),
        (2, "joint_positions", "q", vec, 17),
        (4, "joint_velocities", "dq", vec, 18),
        (6, "cartesian_pose", "O_T_EE", unit, 19),
        (11, "cartesian_velocities", "O_dP_EE", vec[:6], 20),
    ]:
        opts = range(4 if i >= 6 else 2)
        for j in opts:
            args = {key: values}
            if i >= 6 and j % 2:
                args["elbow"] = elbow
            value = call(i + j, **args)
            check(value[field] == values and value["motion_finished"] is False, (i, j))
            if i >= 6:
                receiver["franka::" + ("CartesianPose" if i == 6 else "CartesianVelocities")] = value
                check(call(i + 4) == bool(j % 2), (i, j))
            check(call(ix, command=value) == dict(value, motion_finished=True), ix)
    check(call(21) == {"milliseconds": 0}, 21)
    receiver["franka::Duration"] = call(22, milliseconds=1275)
    check(call(28) == 1275 and math.isclose(call(27), 1.275), 27)
    errors = call(49)
    check(errors and not any(errors.values()), 49)
    args = dict(sample_time=0.001, current_signal_value=1.0, last_signal_value=0.0, cutoff_frequency=50.0)
    check(math.isclose(call(71, **args), 0.001 / (0.001 + 1 / (2 * math.pi * 50))), 71)
    check(call(72, **dict(args, current_signal_value=unit, last_signal_value=unit)) == unit, 72)
    for idx, k, v in [(118, "elbow", elbow), (119, "transform", unit)]:
        check(call(idx, **{k: v}) and not call(idx, **{k: [0.0] * len(v)}), idx)
    check(call(122, transform=unit) is None and call(123, elbow=elbow) is None, 122)
    up, lo = call(157, q=vec), call(158, q=vec)
    check(len(up) == len(lo) == 7 and all(l <= u for l, u in zip(lo, up)), 157)
    check(call(159, max_derivatives=[1.0] * 7, commanded_values=vec, last_commanded_values=vec) == vec, 159)
    output("franka", rows)


if __name__ == "__main__":
    guard()
    if "--reuse" not in sys.argv:
        build()
    test()
