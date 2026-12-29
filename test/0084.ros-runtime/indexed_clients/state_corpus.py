"""Collect actual VM output for every SDK language, route and engine."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import LANGUAGES
from check_robot_state import NS, codec, compile_guest
from check_robot_release import changed
from relay import verify_output
from run_scene_vm import sha, verify_gate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("runtime", "sdk", "output", "samples"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output.resolve())
    sys.path.insert(0, str(args.sdk / "platform"))
    from robot_state import RobotState, ROUTES

    runtime = args.runtime.resolve()
    vm_hash = sha(runtime)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    jobs = []
    for tag in sorted(ROUTES):
        api = RobotState(tag)
        name = api.route["name"]
        frame = (args.samples / (name + ".bin")).read_bytes()
        for engine, raw in [("int", frame), ("aot", changed(api, frame))]:
            if api.encode(api.decode(raw)) != raw:
                raise ValueError(tag)
            wasm = output / f"{name}-{engine}.wasm"
            compile_guest(codec(api, raw, emit=True), wasm)
            for lang in LANGUAGES:
                jobs.append((lang, tag, engine, wasm, raw))

    def run(job):
        lang, tag, engine, wasm, raw = job
        verify_gate()
        argv = [
            runtime,
            "--runtime-" + engine,
            "--runtime-compile-threads",
            "1",
            "--runtime-llvm-jit-cache-path",
            "disable",
            "--wasm-set-main-module-name",
            "main",
            "--ros-scene-create",
            "robot",
            "--ros-scene-bind",
            "robot",
            "main",
            "--ros-scene",
            "robot",
            "platform_extension",
            NS,
            "enable",
            "--ros-scene",
            "robot",
            "platform_extension.version",
            NS,
            tag,
            "--wasip1-single-create",
            "main",
            "--wasip1-single-enable",
            "main",
            "--wasip1-single-noinherit-system-environment",
            "main",
            "--wasip1-single-interface",
            "main",
            "fd_write",
            "allow",
            "--wasip1-single-grant",
            "main",
            "stdout.write",
            "--run",
            wasm,
        ]
        dest = output / lang / engine
        dest.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(argv, cwd=dest, timeout=60, capture_output=True)
        if result.returncode or result.stdout != raw:
            raise RuntimeError((lang, tag, engine, result.returncode, result.stderr[-1300:]))
        row = ROUTES[tag]
        path = dest / (row["name"] + ".bin")
        path.write_bytes(result.stdout)
        return dict(
            language=lang,
            tag=tag,
            profile=row["id"],
            engine=engine,
            wasm=sha(wasm),
            file=str(path.relative_to(output)),
            sha256=sha(path),
        )

    with ThreadPoolExecutor(args.jobs) as pool:
        runs = list(pool.map(run, jobs))
    if sha(runtime) != vm_hash or len({(r["language"], r["tag"], r["engine"]) for r in runs}) != len(jobs):
        raise RuntimeError("inconsistent corpus")
    (output / "receipts.json").write_text(json.dumps(dict(vm=vm_hash, runs=runs), indent=2) + "\n")
    print("VM stage only", len(runs), "language inputs", len(ROUTES), "profiles", flush=True)


if __name__ == "__main__":
    main()
