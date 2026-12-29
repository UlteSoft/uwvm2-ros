"""Step a pinned model, round-trip each sample through ROS, then deliver to the Wasm client."""
import argparse
import hashlib
import json
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

import mujoco
from robot_state_stream import add_memory_argument, exercise

SITES = {"tesla-optimus-site-full": None, "boston-dynamics-atlas-site-full": "mj-bd-atlas",
         "boston-dynamics-stretch-site-full": "mj-bd-stretch", "agility-digit-site-full": "mj-agility-digit-v3"}


def qualify(args, site, traces):
    from robot_state import JointState, RobotState, RosJointState
    from robot_state.models import load_model
    api = RobotState(site + "@1.0.0")
    source = SITES[site]
    trace = traces[source or site]
    if trace["engine"] != mujoco.__version__:
        raise ValueError("engine mismatch")
    if source:
        original = RobotState(source + "@1.0.0")
        meta = original.source
        if trace["model"] != meta["assets_sha256"]:
            raise ValueError("model mismatch")
        model = load_model(args.sources / meta["repository"].split("/")[-1] / meta["directory"], meta)
        ids = [model.joint(n).id for n in original.expected]
        names = original.expected
    else:
        if (trace["vendor_model"] or trace["model"] != "acc9167550bf20580717a551467e6e8d0d03d1916d24bbe4b734ce11afb99406"
                or hashlib.sha256(args.generic_humanoid_xml.read_bytes()).hexdigest() != trace["model"]):
            raise ValueError("expected MuJoCo generic human example")
        model = mujoco.MjModel.from_xml_path(str(args.generic_humanoid_xml))
        ids = [i for i in range(model.njnt) if model.jnt_type[i] == mujoco.mjtJoint.mjJNT_HINGE]
        names = tuple("demo/" + model.joint(i).name for i in ids)

    def encode(data, pos, vel):
        stamp = divmod(round(data.time * 1e9), 10**9)
        return api.encode(RosJointState(*stamp, "demo", names, pos, vel))

    reference = []
    data = mujoco.MjData(model)
    joints = [data.joint(j) for j in ids]
    digest = hashlib.sha256()
    for _ in range(trace["steps"]):
        mujoco.mj_step(model, data)
        if any(data.warning.number):
            raise ValueError("unstable reference")
        pos, vel = tuple(j.qpos[0] for j in joints), tuple(j.qvel[0] for j in joints)
        frame = encode(data, pos, vel)
        reference.append(frame)
        digest.update(original.encode(JointState(round(data.time * 1e9), names, pos, vel)) if source else frame)
    if digest.hexdigest() != trace["sha256"]:
        raise ValueError("trajectory mismatch")

    @contextmanager
    def session():
        config = {"profile": api.route["profile"], "topic": "/qualification/stream/joint_states",
                  "frame_id": "demo", "joints": list(names)}
        with subprocess.Popen([args.ros_runner], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            try:
                child.stdin.write(json.dumps(config).encode() + b"\n")
                child.stdin.flush()
                if child.stdout.readline(64) != b"READY\n":
                    raise RuntimeError("ROS relay failed to initialize")
                yield child
                child.stdin.close()
                if child.wait(timeout=10):
                    raise RuntimeError("ROS relay failed")
            finally:
                if child.poll() is None:
                    child.kill()

    class Relay:
        def reset(self):
            # Each guest replays the same timestamps from zero. Start a new
            # subscription with its own monotonicity and publisher checks.
            connections.close()
            self.child = connections.enter_context(session())
            self.data = mujoco.MjData(model)

        def read(self, deadline):
            mujoco.mj_step(model, self.data)
            if any(self.data.warning.number):
                raise ValueError("unstable test data")
            packet = encode(self.data, self.data.qpos[model.jnt_qposadr[ids]].tolist(),
                            self.data.qvel[model.jnt_dofadr[ids]].tolist())
            self.child.stdin.write(len(packet).to_bytes(4, "little") + packet)
            self.child.stdin.flush()
            return self.child.stdout.read(len(packet))

    with ExitStack() as connections:
        relay = Relay()
        exercise(args, api, reference, len(names), relay, relay.reset)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    add_memory_argument(parser)
    for key in ("sdk", "compiler", "sources", "traces", "output", "generic-humanoid-xml", "ros-runner"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--host", type=Path, required=True, action="append")
    parser.add_argument("--target", action="append", required=True, choices=("wasm32", "wasm64", "wasm64_adm16"))
    parser.add_argument("--profile", action="append", choices=SITES.keys())
    args = parser.parse_args()
    sys.path.insert(0, str(args.sdk / "platform"))
    inputs = {r["profile"]: r for r in map(json.loads, args.traces.read_text().splitlines())}
    for name in args.profile or SITES:
        qualify(args, name, inputs)
