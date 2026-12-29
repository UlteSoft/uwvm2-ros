"""Check every bindings-only package plan and execute the bundled C/C++ examples.

Materialize the requested bindings from the checkout. The SDK compiler/sysroot
and VM are separate inputs. This does not claim network installer coverage.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import LANGUAGES
from relay import verify_output
from run_scene_vm import verify_gate, sha
from run_ros_sdk_matrix import TARGETS, flags


class Checkout:
    def __init__(self, root):
        self.root = root

    def contains(self, name):
        return (self.root / name).exists()

    @lru_cache(None)
    def entries(self, name):
        path = self.root / name
        paths = [path] if path.is_file() else path.rglob("*")
        return {
            str(f.relative_to(self.root)): sha(f)
            for f in paths
            if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc"
        }

    def files(self, roots, *, required=True):
        files = {}
        for root in roots:
            entries = self.entries(root)
            if required and not entries:
                raise FileNotFoundError(root)
            files.update(entries)
        return files

    def json(self, name):
        return json.loads((self.root / name).read_text())


def plan(args, api, tree, platform, language):
    name = "cpp" if language == "c++" else language
    options = SimpleNamespace(
        jobs=1,
        language=name,
        platform=platform,
        action="install",
        mode="bindings",
        bootstrap=False,
        no_mte=False,
        rust_bin=False,
    )
    lang, mode = api["selection"](options)
    if lang != name or mode != "bindings":
        raise ValueError((platform, name, lang, mode))
    files, _, _, _, _ = api["package_plan"](tree, platform, lang, mode)
    if "tools/secondary_memories.py" not in files:
        raise ValueError("missing memory tool")
    if platform not in ("generic", "robot_state"):
        for component in SERVICE_FILES:
            if "include/u2rosv2/platform/shared/" + component not in files:
                raise ValueError((platform, name, "missing service dependency", component))
        example = f"src/examples/{platform}/{name}"
        for filename in ("xmake.lua", "build.py", "README.md"):
            if f"{example}/{filename}" not in files:
                raise ValueError((platform, name, filename))
        if not any(
            p.startswith(example + "/") and p.rsplit("/", 1)[-1] not in ("xmake.lua", "build.py", "README.md")
            for p in files
        ):
            raise ValueError("empty example")
    output = args.output / platform / name
    output.mkdir(parents=True, exist_ok=False)
    if platform != "robot_state" and name in ("c", "cpp"):
        for rel in files:
            target = output / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(args.sdk / rel, target)
    blob = json.dumps(files, sort_keys=True, indent=2).encode()
    (output / "files.json").write_bytes(blob)
    return dict(files=len(files), manifest=hashlib.sha256(blob).hexdigest())


SHARED = Path("include/u2rosv2/platform/shared")
SERVICE_FILES = ("service_bindings.py", "ros_services.py", "ros_services.json", "vendor_methods.json")


def check_services(args, platform, language, expected, fragment):
    """Execute the packaged CLI without importing modules from the SDK checkout."""
    verify_gate()
    name = "cpp" if language == "c++" else language
    root = args.output / platform / name
    manifest = json.loads((root / "files.json").read_text())
    local = root / SHARED
    local.mkdir(exist_ok=True, parents=True)
    for filename in SERVICE_FILES:
        target = local / filename
        if not target.exists():
            shutil.copyfile(args.sdk / SHARED / filename, target)
        if sha(target) != manifest[(SHARED / filename).as_posix()]:
            raise ValueError((platform, name, filename))
    output = root / "service.inc"
    command = [sys.executable, "-B", "-E", "-s", local / "service_bindings.py",
               "--platform", platform, "--language", name, "--out", output]
    subprocess.run(command, cwd=root, check=True, timeout=120, env=dict(os.environ, PYTHONPATH=""))
    index = root / "service.inc.json"
    catalog = json.loads(index.read_text())
    if not catalog or catalog != {str(k): v for k, v in expected.items()} or output.read_bytes() != fragment:
        raise ValueError((platform, name, "packaged services"))
    return dict(platform=platform, language=language, methods=len(catalog),
                catalog=sha(index), fragment=sha(output), manifest=sha(root / "files.json"))


def package_services(args, registry):
    sys.path.insert(0, str(args.sdk / SHARED))
    try:
        from service_bindings import describe_all, emit
    finally:
        sys.path.pop(0)
    entries = describe_all()
    if len(entries) != 1708 or {v["base_platform"] for v in entries.values()} != set(registry):
        raise ValueError("service catalog coverage")
    jobs = []
    for platform in sorted(registry):
        rows = {k: v for k, v in entries.items() if v["base_platform"] == platform}
        for lang in LANGUAGES:
            jobs.append((args, platform, lang, rows, emit(lang, rows).encode()))
    with ThreadPoolExecutor(args.jobs) as pool:
        checks = list(pool.map(lambda job: check_services(*job), jobs))
    (args.output / "service-packages.json").write_text(json.dumps(checks, indent=1) + "\n")
    print(len(checks), "service packages", sum(r["methods"] for r in checks), "named calls", flush=True)


def run(args, registry, platform, lang, target):
    verify_gate()
    d = args.output / platform / lang
    root = d / "include/u2rosv2"
    parent = root / "platform" / platform
    src = (
        (args.sdk / "src/examples" if platform == "generic" else d / "src/examples" / platform)
        / lang
        / ("main." + lang)
    )
    binary = d / (target + ".wasm")
    result = dict(platform=platform, language=lang, target=target, source=sha(src), runs={})
    tag = "_adm" in target
    lib = (
        args.sdk
        / "lib"
        / (target.split("_")[0] + "-wasip1")
        / ("core3.0-noeh-mte-adm16" if tag else "core3.0-noeh-nomte")
    )
    sysroot = args.sdk / "include/sysroot/c"
    includes = [root / "universal/c", parent / "c", parent / "c++", root / "universal/c++"]
    opts = ["-fno-exceptions", "-fno-rtti"] if lang == "cpp" else []
    cc = [
        args.compiler,
        target,
        *opts,
        "-Wl,--export=_start",
        *["-I" + str(p) for p in includes],
        "-isystem",
        sysroot,
        "-isystem",
        sysroot / "config" / ("mte" if tag else "nomte"),
        src,
        lib / "libc.a",
        "-o",
        binary,
    ]
    with (d / (target + ".log")).open("wb") as log:
        code = subprocess.run(cc, stdout=log, stderr=log, timeout=120).returncode
        result["compile"] = code
        if code:
            return result
        result["wasm"] = sha(binary)
        for engine in ("int", "aot"):
            argv = flags(registry.get(platform, {}).get("extension_module", ""), binary, engine)
            if platform == "generic":
                argv = [
                    *argv[: argv.index("--ros-scene")],
                    "--ros-scene-interface",
                    "robot",
                    "abi",
                    "allow",
                    "--run",
                    binary,
                ]
            result["runs"][engine] = subprocess.run(
                [args.runtime, *argv], stdout=log, stderr=log, timeout=args.runtime_timeout
            ).returncode
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("sdk", "runtime", "output", "compiler"):
        parser.add_argument("--" + k, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--runtime-timeout", type=int, default=100)
    parser.add_argument("--check-services", action="store_true",
                        help="also generate all default named service calls from the packaged files")
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output)
    if args.runtime_timeout < 1 or args.jobs < 1:
        parser.error("positive --runtime-timeout and --jobs required")
    args.output.mkdir(parents=True, exist_ok=False)
    api = runpy.run_path(str(args.sdk / "install/install.py"))
    registry = json.loads((args.sdk / "src/platform/platform_contracts.json").read_text())["platforms"]
    if set(api["PLATFORMS"]) != set(registry) | {"generic", "robot_state"} or set(
        api["BINDING_LANGUAGES"]
    ) != {"cpp" if x == "c++" else x for x in LANGUAGES}:
        raise RuntimeError("installer inventory changed")
    tree = Checkout(args.sdk)
    plans = []
    cases = []
    vm = sha(args.runtime)
    for platform in sorted(api["PLATFORMS"]):
        for lang in LANGUAGES:
            row = dict(platform=platform, language=lang)
            try:
                row.update(plan(args, api, tree, platform, lang))
                if platform != "robot_state" and lang in ("c", "c++"):
                    cases.extend((platform, "cpp" if lang == "c++" else lang, t) for t in TARGETS)
            except Exception as exc:
                row.update(error=repr(exc))
                print("PACKAGE", platform, lang, repr(exc), flush=True)
            plans.append(row)
    (args.output / "plans.json").write_text(json.dumps(plans, indent=2) + "\n")
    if args.check_services:
        package_services(args, registry)
    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(lambda case: run(args, registry, *case), cases))
    if vm != sha(args.runtime):
        raise RuntimeError("VM changed")
    failures = [x for x in rows if x["runs"] != {"int": 0, "aot": 0}]
    (args.output / "examples.json").write_text(json.dumps(dict(vm=vm, rows=rows), indent=2) + "\n")
    missing = sum("error" in x for x in plans)
    print(
        len(plans), "package plans", missing, "errors", len(rows), "example builds", len(failures), "failures"
    )
    return bool(failures or missing)


if __name__ == "__main__":
    sys.exit(main())
