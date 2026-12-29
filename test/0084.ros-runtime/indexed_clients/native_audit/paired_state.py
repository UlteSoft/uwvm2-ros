"""Alternate complete old/new SDK steps in one process, same CPU and MuJoCo model."""

import importlib
import json
import os
import shutil
import statistics
import subprocess
import time
from pathlib import Path

import mujoco
import robot_state as current
from evidence import ROOT, SITE, check, digest, guard
from robot_state import peer

BEFORE = {
    "peer.py": "884a9a43c984fe03da2943a6774223d470e5d2f71223af0e030c7505d51a4f58",
    "state.py": "e3069dbe60f539659ddef9ea6df33599ee33bd8ecbfc46894a49c62cadf2a61a",
}


def old_sdk():
    root = ROOT / "simulation/compare"
    package = root / "baseline_state"
    package.mkdir(parents=True)
    for file in (
        "__init__.py",
        "peer.py",
        "state.py",
        "full.py",
        "registry.py",
        "models.py",
        "models.json",
        "routes.json",
    ):
        shutil.copyfile(SITE / "robot_state" / file, package / file)
    delta = Path(__file__).with_name("robot_state_before.diff")
    subprocess.run(
        ["patch", "-s", "-p0", "--batch", "--fuzz=0"], cwd=package, input=delta.read_bytes(), check=True
    )
    for name, expected in BEFORE.items():
        check(digest((package / name).read_bytes()) == expected, name)
    import sys

    sys.path.insert(0, str(root))
    return importlib.import_module("baseline_state"), importlib.import_module("baseline_state.peer")


def readers(modules, entry, source):
    profile = entry["profile"]
    api = [m.RobotState(next(k for k, v in m.ROUTES.items() if v["name"] == profile)) for m, p in modules]
    if entry["source"] == "MuJoCo generic humanoid":
        xml = source / "humanoid.xml"
        check(digest(xml.read_bytes()) == entry["model"], profile)
        model = mujoco.MjModel.from_xml_path(str(xml))
        slots = [i for i in range(model.njnt) if model.jnt_type[i] == mujoco.mjtJoint.mjJNT_HINGE]
        names = tuple("demo/" + model.joint(i).name for i in slots)
        pos, vel = model.jnt_qposadr[slots], model.jnt_dofadr[slots]

        def generic(codec, cls):
            data = mujoco.MjData(model)

            def read():
                mujoco.mj_step(model, data)
                sec, ns = divmod(round(data.time * 1e9), 10**9)
                return codec.encode(cls(sec, ns, "demo", names, tuple(data.qpos[pos]), tuple(data.qvel[vel])))

            return (model, data, read)

        return [generic(a, m.RosJointState) for a, (m, _) in zip(api, modules)]
    vendor = entry["source"] == "unitreerobotics/unitree_mujoco"
    src = api[0].source
    directory = (
        source / "unitree_mujoco" if vendor else source / src["repository"].split("/")[-1] / src["directory"]
    )

    def build(impl, codec):
        sim = impl.Simulation(codec, directory, unitree=vendor)
        check(sim.source["assets_sha256"] == entry["model"], profile)
        return sim.model, sim.data, lambda: sim.read(time.monotonic_ns() + 10**10)

    return [build(p, a) for a, (_, p) in zip(api, modules)]


def run():
    guard()
    modules = (old_sdk(), (current, peer))
    folder = ROOT / "simulation"
    cpu = int((folder / "cpu").read_text())
    os.sched_setaffinity(0, {cpu})
    with (folder / "paired.jsonl").open("w") as out:
        for file in ("trajectories.jsonl", "unitree.jsonl"):
            for line in (folder / file).read_text().splitlines():
                entry = json.loads(line)
                variants = readers(modules, entry, Path(os.environ["MODELS"]))
                repeats = []
                count = 400
                for i in range(9):
                    packets = [None, None]
                    times = [0, 0]
                    for which in (0, 1) if i % 2 else (1, 0):
                        model, data, read = variants[which]
                        mujoco.mj_resetData(model, data)
                        start = time.thread_time_ns()
                        for _ in range(count):
                            packet = read()
                        times[which] = time.thread_time_ns() - start
                        packets[which] = packet
                        check(not any(data.warning.number), "warnings")
                    check(packets[0] == packets[1] and os.sched_getaffinity(0) == {cpu}, entry["profile"])
                    if i:
                        repeats.append(times)
                row = dict(
                    profile=entry["profile"],
                    model=entry["model"],
                    cpu=cpu,
                    steps=count,
                    packet=digest(packets[0]),
                    pairs=repeats,
                    ratio=statistics.median(b / a for a, b in repeats),
                )
                print(json.dumps(row), file=out, flush=True)


if __name__ == "__main__":
    run()
