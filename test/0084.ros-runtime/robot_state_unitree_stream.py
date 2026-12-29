"""Check the three optional pinned Unitree sources through the actual VM and driver.

Use an SDK containing unitree_source and point --sources to the directory
containing unitree_robots. This test never falls back to a catalog model.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from robot_state_stream import exercise


def qualify(args):
    import mujoco
    from robot_state import JointState, RobotState
    from robot_state.peer import Simulation
    from trajectory import check

    api = RobotState(args.profile + "@1.0.0")
    reference = check(api, args.sources, args.steps, unitree=True)
    source = Simulation(api, args.sources, unitree=True)
    data = mujoco.MjData(source.model)
    suffix = "_joint" if args.profile == "mj-unitree-h1" else ""
    joints = [data.joint(name + suffix) for name in api.expected]
    digest = hashlib.sha256()
    packets = []
    for step in range(args.steps):
        mujoco.mj_step(source.model, data)
        if any(data.warning.number):
            raise ValueError(f"MuJoCo warning at step {step + 1}")
        frame = api.encode(JointState(round(data.time * 1e9), api.expected,
                                      tuple(j.qpos[0] for j in joints), tuple(j.qvel[0] for j in joints)))
        digest.update(frame)
        packets.append(frame)
    if digest.hexdigest() != reference["sha256"] or source.source["repository"] != "unitreerobotics/unitree_mujoco":
        raise ValueError("unexpected Unitree source or trajectory")

    def reset():
        source.data = mujoco.MjData(source.model)

    exercise(args, api, packets, len(joints), source, reset)
    (args.output / args.profile / "trace.json").write_text(json.dumps(reference) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("sdk", "compiler", "sources", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--host", action="append", required=True, type=Path)
    parser.add_argument("--target", action="append", required=True, choices=("wasm32", "wasm64", "wasm64_adm16"))
    parser.add_argument("--profile", required=True, choices=("mj-unitree-g1", "mj-unitree-go2", "mj-unitree-h1"))
    parser.add_argument("--steps", type=int, default=1000)
    args = parser.parse_args()
    if args.steps < 1:
        parser.error("positive step count required")
    sys.path[:0] = [str(args.sdk / "platform"), str(args.sdk / "platform/robot_state/tests")]
    qualify(args)
