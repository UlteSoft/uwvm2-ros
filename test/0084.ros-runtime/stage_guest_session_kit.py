"""Collect reusable SDK session objects. Keep test applications, signing roots
and signed disks out of the kit. This lab export requires release review.
"""
import argparse
import json
from pathlib import Path
import runpy
import shutil
import tempfile

from verify_industrial_deployment import HOSTS, TARGETS, sha, require


def stage(lab, sdk, output):
    builder = sdk / "src/qualification/bindings/robot_state_session_build.py"
    inventory = runpy.run_path(str(builder))["inventory"]
    sources = lab / "work/sourcebuild"
    apps = lab / "work/apps/robot_state"
    artifacts = {
        "wasm32/runtime/lua.wasm": apps / "lua/interpreter.wasm",
        "wasm32/runtime/ruby.wasm": apps / "ruby/interpreter.wasm",
        "wasm32/runtime/tcl.wasm": apps / "tcl/interpreter.wasm",
        "wasm32/runtime/js.wasm": lab / "work/js-link/quickjs.wasm",
        "wasm32/runtime/perl.wasm": sources / "perl/runtime",
        "wasm32/runtime/r.wasm": sources / "r/build/R.wasm",
        "wasm32/runtime/php.wasm": sources / "php-state/build/php.wasm",
        "wasm32/runtime/cl.wasm": sources / "cl2/out/ecl.wasm",
        "wasm32/session-at-0.wasm": lab / "work/test/session.wasm",
        "wasm32/session-at-1.wasm": apps / "go/session-at-1.wasm",
    }
    for target in TARGETS:
        archives = [lab / "work/compiled" / host / target / "libwros_guest.a" for host in HOSTS]
        require(len({sha(f) for f in archives}) == 1, f"archive drift for {target}")
        artifacts[target + "/libwros_guest.a"] = archives[0]
    for name in ("session.h", "projection.h", "profiles.h"):
        artifacts["include/" + name] = sdk / "platform/robot_state" / name
    require(not output.exists(), "choose a new output directory")
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        bundle = Path(temporary) / "session"
        files = {}
        for name, path in sorted(artifacts.items()):
            dst = bundle / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dst)
            digest = sha(path)
            require(sha(dst) == digest, "copy differs from build")
            files[name] = dict(sha256=digest, bytes=dst.stat().st_size)
            if name.endswith(".wasm"):
                document = inventory(dst.read_bytes(), dst.stem in {"cl", "r"})
                require(document["sha256"] == digest, "Wasm identity")
                files[name].update(import_count=document["import_count"],
                                   private_workspace=document["private_workspace"])
        tcl = json.loads((apps / "tcl/receipt.json").read_text())
        target = bundle / "wasm32/runtime/tcl.json"
        target.write_text(json.dumps({"template_bytes": tcl["template_bytes"]}) + "\n")
        files["wasm32/runtime/tcl.json"] = dict(sha256=sha(target), bytes=target.stat().st_size)
        index = dict(schema=1, scope="local qualification", deployment_approved=False, files=files,
                     archive_build_hosts=list(HOSTS), builder_sha256=sha(builder),
                     archive_profiles={"wasm32": {"address_bits": 32, "adm": 0, "mte": False},
                                       "wasm64": {"address_bits": 64, "adm": 0, "mte": False},
                                       "wasm64_adm16": {"address_bits": 64, "adm": 16, "mte": True}})
        (bundle / "index.json").write_text(json.dumps(index, sort_keys=True, indent=2) + "\n")
        bundle.rename(output)
    print(len(files), sha(output / "index.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    stage(args.lab.resolve(), args.sdk.resolve(), args.output.resolve())
