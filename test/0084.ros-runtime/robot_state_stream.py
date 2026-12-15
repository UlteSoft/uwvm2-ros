"""Exercise uninterrupted MuJoCo streams through one real driver connection per Wasm guest."""
import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

from robot_state_abi import MARK, attach


def checksum(data):
    value = 2166136261
    for byte in data:
        value = ((value ^ byte) * 16777619) & 0xffffffff
    return value


def add_memory_argument(parser):
    parser.add_argument("--secondary", type=int, choices=range(1, 5),
                        help="SDK workspace in memory 1 (i32), 2 (i64), 3 (ADM16) or 4 (tagged ADM16)")


class Stream:
    def __init__(self, simulation, reference):
        self.simulation = simulation
        self.reference = reference
        self.count = 0

    def read(self, deadline):
        frame = self.simulation.read(deadline)
        if frame != self.reference[self.count]:
            raise ValueError(f"simulation diverged at step {self.count + 1}")
        self.count += 1
        return frame


def qualify(args, api, trace):
    import mujoco
    from robot_state import JointState
    from robot_state.peer import Simulation

    if api.kind != "mujoco" or trace["steps"] <= 0 or trace["engine"] != mujoco.__version__:
        raise ValueError("expected a nonempty MuJoCo trajectory from the current engine")
    if args.unitree:
        from robot_state.models import unitree_source

        model, _ = unitree_source(api.route["name"])
        if trace.get("source") != model["repository"] or trace.get("revision") != model["revision"]:
            raise ValueError("unexpected Unitree trajectory source")
        root = args.sources
    else:
        model = api.source
        root = args.sources / model["repository"].split("/")[-1] / model["directory"]
    if trace["model"] != model["assets_sha256"]:
        raise ValueError("expected a pinned MuJoCo trajectory")
    sim = Simulation(api, root, unitree=args.unitree)
    data = mujoco.MjData(sim.model)
    # Derive the reference independently from the SDK's joint selection.
    suffix = "_joint" if args.unitree and api.route["name"] == "mj-unitree-h1" else ""
    joints = [data.joint(n + suffix) for n in api.expected]
    reference = []
    digest = hashlib.sha256()
    for _ in range(trace["steps"]):
        mujoco.mj_step(sim.model, data)
        if any(data.warning.number):
            raise ValueError("MuJoCo warning")
        packet = api.encode(JointState(round(data.time * 1e9), api.expected,
                                       tuple(j.qpos[0] for j in joints), tuple(j.qvel[0] for j in joints)))
        digest.update(packet)
        reference.append(packet)
    if digest.hexdigest() != trace["sha256"]:
        raise ValueError("trajectory mismatch")

    def reset():
        sim.data = mujoco.MjData(sim.model)

    exercise(args, api, reference, len(joints), sim, reset)


def exercise(args, api, reference, count, sim, reset):
    p = api.route
    name = p["name"]
    digest = hashlib.sha256()
    for frame in reference:
        digest.update(frame)
    folder = args.output / name
    folder.mkdir(exist_ok=True, parents=True)
    table = folder / "checks.h"
    # FNV is a per-step test indicator. SHA-256 and full byte comparisons are done by the site.
    table.write_text("static const unsigned trajectory_hashes[] = {\n" +
                     "".join(f"  {checksum(frame)}u,\n" for frame in reference) + "};\n")
    memory = getattr(args, "secondary", None)
    flags = [] if memory is None else ["-mmultimemory", "-madm", "-mmte", f"-DWROS_TEST_SECONDARY={memory}"]
    for target in args.target:
        suffix = "" if memory is None else f"-mem{memory}"
        output = folder / (target + suffix + ".wasm")
        subprocess.run([args.compiler, target, "-x", "c", *flags, "-include", table.resolve(),
                        "-DEXPECTED_HASH=trajectory_hashes[iter]", f"-DPROFILE={p['id']}u",
                        f"-DTYPE={p['type_id']}u", f"-DCOUNT={count}", f"-DREADS={len(reference)}",
                        "-DBUDGET=8192", args.sdk / "platform/robot_state/tests/guest.c", "-o", output], check=True)
        template = output.read_bytes()
        if template.count(MARK) != 1:
            raise ValueError("bad deadline marker")
        for host in args.host:
            for mode in ("int", "aot"):
                reset()
                reader = Stream(sim, reference)
                guest = folder / ("stream" + suffix + ".wasm")
                guest.write_bytes(template.replace(MARK, (time.monotonic_ns() + 90_000_000_000).to_bytes(8, "little")))
                attach(host, guest, api, mode, reader)
                if reader.count != len(reference):
                    raise ValueError("incomplete read")
                print(json.dumps({"profile": name, "host": host.name, "target": target, "mode": mode,
                                  "memory": memory or 0,
                                  "frames": reader.count, "sha256": digest.hexdigest(),
                                  "template": hashlib.sha256(template).hexdigest()}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    add_memory_argument(parser)
    for key in ("sdk", "compiler", "sources", "traces", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--host", type=Path, required=True, action="append")
    parser.add_argument("--target", action="append", required=True, choices=("wasm32", "wasm64", "wasm64_adm16"))
    parser.add_argument("--profile", action="append", help="unversioned simulation name, defaults to all")
    parser.add_argument("--unitree", action="store_true", help="use a pinned unitree_mujoco checkout as --sources")
    args = parser.parse_args()
    sys.path.insert(0, str(args.sdk / "platform"))
    from robot_state import RobotState
    traces = {row["profile"]: row for row in map(json.loads, args.traces.read_text().splitlines())}
    for name in args.profile or traces:
        qualify(args, RobotState(name + "@1.0.0"), traces[name])
