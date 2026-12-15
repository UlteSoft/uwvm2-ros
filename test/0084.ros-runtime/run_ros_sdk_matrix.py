#!/usr/bin/env python3
"""Replay one set of SDK Wasm files unchanged on each host.

Run from a project-local scratch directory in the existing test cgroup. The
bundle contains plain filenames, hashes and relative argv suitable for the
offline, disk-backed system guest. Only rebuild the bundle once per cohort.
"""
import argparse
import concurrent.futures
import json
from pathlib import Path
import re
import shutil
import subprocess

from run_ros_memory_types import command, sha, verify_gate

TARGETS = ("wasm32", "wasm64", "wasm64_adm16")
ENGINES = ("int", "aot")


def flags(module, binary, engine):
    base = command(dict(file=binary, libraries=[]))
    return ["--runtime-"+engine, *base[:base.index("--ros-scene")], "--ros-scene", "robot",
            "platform_extension", module, "enable", "--run", binary]


def build(sdk, sources, out, languages=("c", "c++")):
    platforms = json.loads((sdk/"src/platform/platform_contracts.json").read_text())["platforms"]
    out.mkdir(parents=True, exist_ok=False)
    manifest, arguments = [], []
    for layout, source in sources.items():
        results = json.loads((source/"results.json").read_text())
        expected = {(p,t,l) for p in platforms for t in TARGETS for l in languages}
        for row in results:
            p,t,l = row["case"]
            expected.remove((p,t,l))
            original = source/f"{p}-{t}.{l}.wasm"
            module = platforms[p]["extension_module"]
            name = f"{layout}-{p}-{t}-{l}.wasm"
            if not re.fullmatch(r"[a-zA-Z0-9_.+-]+", name+module):
                raise ValueError(name)
            if row["code"] or sha(original) != row["sha256"]:
                raise ValueError(f"Unverified input {original}")
            shutil.copyfile(original, out/name)
            manifest.append(dict(binary=name, sha256=row["sha256"], layout=layout, platform=p,
                                 target=t, language=l, module=module))
        if expected:
            raise ValueError(f"Missing {len(expected)} cases in {source}")
    for entry in manifest:
        for engine in ENGINES:
            binary = entry["binary"]
            command_line = flags(entry["module"], binary, engine)
            arguments.append(" ".join([binary+"-"+engine, "0", *command_line]))
    (out/"manifest.json").write_text(json.dumps(manifest, indent=2)+"\n")
    (out/"argv").write_text("\n".join(arguments)+"\n")


def replay(bundle, runtime, out, jobs):
    cases = json.loads((bundle/"manifest.json").read_text())
    out.mkdir(parents=True, exist_ok=False)
    before = sha(runtime)

    def run(entry):
        filename = entry["binary"]
        if Path(filename).name != filename or sha(bundle/filename) != entry["sha256"]:
            raise ValueError(f"Invalid guest {filename}")
        statuses = {}
        for engine in ENGINES:
            verify_gate()
            result = subprocess.run([runtime, *flags(entry["module"], filename, engine)],
                                    cwd=bundle, capture_output=True, timeout=120)
            statuses[engine] = result.returncode
            if result.returncode:
                (out/f"{filename}-{engine}.log").write_bytes(result.stdout+result.stderr)
        return dict(binary=filename, status=statuses)

    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        records = list(pool.map(run, cases))
    passed = before == sha(runtime) and bool(records) and all(not any(r["status"].values()) for r in records)
    (out/"results.json").write_text(json.dumps(dict(complete=passed, runtime=before,
        manifest=sha(bundle/"manifest.json"), cases=records), indent=2)+"\n")
    print(runtime, len(records)*len(ENGINES), "PASS" if passed else "FAIL")
    if not passed:
        raise SystemExit(1)


def verify_results(sdk, bundle, native, guests, output):
    """Check individual case identities, not only totals reported by each shard."""
    platforms = json.loads((sdk / "src/platform/platform_contracts.json").read_text())["platforms"]
    manifest = bundle / "manifest.json"
    cases = json.loads(manifest.read_text())
    layouts = ({"mixed": ("rs",)} if any(c["language"] == "rs" for c in cases)
               else {"private": ("c", "c++"), "shared": ("c", "c++")})
    pending = {(layout, platform, target, language) for layout, languages in layouts.items()
               for platform in platforms for target in TARGETS for language in languages}
    expected, argv = set(), []
    for record in cases:
        layout, platform, target, language = (record[key] for key in ("layout", "platform", "target", "language"))
        pending.remove((layout, platform, target, language))
        name = f"{layout}-{platform}-{target}-{language}.wasm"
        module = platforms[platform]["extension_module"]
        if (record["binary"] != name or record["module"] != module
                or record["sha256"] != sha(bundle / name)):
            raise ValueError(f"Invalid module or hash for {name}")
        for engine in ENGINES:
            key = f"{name}-{engine}"
            expected.add(key)
            argv.append(" ".join([key, "0", *flags(module, name, engine)]))
    if pending or not expected or (bundle / "argv").read_text().splitlines() != argv:
        raise ValueError("Bundle is incomplete or arguments have changed")
    summary = dict(manifest=sha(manifest), modules=len(cases), hosts={})
    for host, path in native.items():
        rows = json.loads(path.read_text())
        if rows["manifest"] != summary["manifest"] or rows["complete"] is not True:
            raise ValueError(f"Wrong or incomplete native report for {host}")
        missing = expected.copy()
        for row in rows["cases"]:
            if row["status"] != {engine: 0 for engine in ENGINES}:
                raise ValueError(f"Failed native case for {host}")
            for engine in ENGINES:
                missing.remove(row["binary"]+"-"+engine)
        if missing:
            raise ValueError(f"Missing {len(missing)} native cases for {host}")
        summary["hosts"][host] = dict(passed=len(expected), runtime=rows["runtime"], report=sha(path))
    for host, paths in guests.items():
        missing = expected.copy()
        for path in paths:
            lines = path.read_text().splitlines()
            successes = [line for line in lines if line.startswith("PASS ")]
            markers = [line for line in lines if line.startswith(("MATRIX_DONE", "FAIL"))]
            if not successes or markers != [f"MATRIX_DONE {len(successes)} 0"]:
                raise ValueError(f"Failed or incomplete guest shard {path}")
            for line in successes:
                _, name, status = line.split()
                if status != "0" or name not in missing:
                    raise ValueError(f"Unexpected or repeated case {line} in {path}")
                missing.remove(name)
        if missing:
            raise ValueError(f"Missing {len(missing)} cases for {host}")
        summary["hosts"][host] = dict(passed=len(expected), logs=[sha(path) for path in paths])
    output.write_text(json.dumps(summary, indent=2)+"\n")
    print(len(cases), "modules", len(expected)*len(summary["hosts"]), "executions PASS")


def main():
    verify_gate()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    pack = sub.add_parser("pack")
    for key in ("sdk", "private", "shared", "bundle"):
        pack.add_argument("--"+key, type=Path, required=True)
    rust = sub.add_parser("pack-rust")
    for key in ("sdk", "mixed", "bundle"):
        rust.add_argument("--"+key, type=Path, required=True)
    play = sub.add_parser("run")
    for key in ("runtime", "bundle", "output"):
        play.add_argument("--"+key, type=Path, required=True)
    play.add_argument("--jobs", type=int, default=1)
    verify = sub.add_parser("verify")
    for key in ("sdk", "bundle", "output", "x86_64", "i686"):
        verify.add_argument("--"+key, type=Path, required=True)
    for key in ("aarch64", "armhf", "arm"):
        verify.add_argument("--"+key, type=Path, required=True, nargs="+")
    args = parser.parse_args()
    if args.action == "pack":
        build(args.sdk, {"private":args.private, "shared":args.shared}, args.bundle)
    elif args.action == "pack-rust":
        build(args.sdk, {"mixed": args.mixed}, args.bundle, ("rs",))
    elif args.action == "verify":
        verify_results(args.sdk, args.bundle, {"x86_64": args.x86_64, "i686": args.i686},
                       {"aarch64": args.aarch64, "armhf": args.armhf, "arm": args.arm}, args.output)
    else:
        replay(args.bundle.resolve(), args.runtime.resolve(), args.output, args.jobs)


if __name__ == "__main__":
    main()
