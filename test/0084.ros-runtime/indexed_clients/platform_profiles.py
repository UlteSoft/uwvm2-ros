"""Compile whole SDK WAT bindings and check the VM's actual version negotiation."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import verify_output
from run_scene_vm import verify_gate, sha
from run_ros_sdk_matrix import flags


def profile_job(args, index, entry, profile):
    verify_gate()
    platform = entry["platform"]
    module = entry["extension_module"]
    folder = args.output / platform / str(index)
    folder.mkdir(exist_ok=False, parents=True)
    src = args.sdk / "include/u2rosv2/platform" / platform / "wat/robot.wat"
    text = src.read_text().rstrip()
    if not text.endswith(")"):
        raise ValueError(src)
    tests = []
    values = {
        "version": profile["version"],
        "profile": profile["id"] if entry["has_profile"] else 0,
        "profile_count": len(entry["profiles"]),
        "wire_type_count": len(entry["wire_types"]),
        "official_record_count": entry["official_api"]["total_records"],
    }
    for name, value in values.items():
        decl = f'(func (export "robot_{name}")'
        if text.count(decl) != 1:
            raise ValueError((src, name))
        text = text.replace(decl, f'(func $tested_{name} (export "robot_{name}")')
        tests.append(f"(if (i32.ne (call $tested_{name}) (i32.const {value})) (then unreachable))")
    code = text[:-1] + '\n(func (export "_start")\n' + "\n".join(tests) + "))\n"
    binary = folder / "guest.wasm"
    result = dict(platform=platform, profile=profile, source=sha(src), expected=values, runs={})
    with (folder / "commands.log").open("wb") as log:
        p = subprocess.run(
            ["wat2wasm", "--enable-memory64", "-", "-o", binary],
            input=code.encode(),
            stderr=log,
            stdout=log,
            timeout=60,
        )
        if p.returncode:
            (folder / "failure.wat").write_text(code)
            return result
        result["sha256"] = sha(binary)
        for engine in ("int", "aot"):
            argv = flags(module, binary, engine)
            cmd = [
                args.runtime,
                *argv[:-2],
                "--ros-scene",
                "robot",
                "platform_extension.version",
                module,
                profile["name"],
                *argv[-2:],
            ]
            p = subprocess.run(cmd, stderr=log, stdout=log, timeout=90)
            result["runs"][engine] = p.returncode
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sdk", "runtime", "output"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--jobs", type=int, default=4)
    options = parser.parse_args()
    verify_gate()
    verify_output(options.output)
    options.output.mkdir(exist_ok=False, parents=True)
    contract = options.sdk / "src/platform/platform_contracts.json"
    registry = json.loads(contract.read_text())["platforms"]
    cases = [(options, i, entry, p) for entry in registry.values() for i, p in enumerate(entry["profiles"])]
    before = sha(options.runtime)
    with ThreadPoolExecutor(options.jobs) as pool:
        rows = list(pool.map(lambda a: profile_job(*a), cases))
    failures = [(r["platform"], r["profile"]["name"]) for r in rows if r["runs"] != {"int": 0, "aot": 0}]
    if sha(options.runtime) != before:
        raise RuntimeError("VM changed")
    (options.output / "results.json").write_text(
        json.dumps(dict(vm=before, contract=sha(contract), rows=rows, failed=failures), indent=2) + "\n"
    )
    print("profiles", len(rows), "failed", len(failures), failures[:4])
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
