"""Indexed SDK qualification. Run from project .tmp under the test cgroup."""

import argparse
import json
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compiled
import direct
import scripts
from relay import generate, serve, verify_output
from run_scene_vm import sha, verify_gate

SCRIPT_LANGS = (*scripts.PROBES, "py", "js", "typescript")
COMPILED = (
    "ada",
    "fortran",
    "pascal",
    "swift",
    "moonbit",
    "java",
    "kotlin",
    "csharp",
    "fsharp",
    "visual-basic",
    "d",
    "nim",
    "odin",
    "objc",
    "objcpp",
)
LANGUAGES = (*direct.LANGUAGES, *SCRIPT_LANGS, *COMPILED)


def run(lang):
    d = out / "clients" / lang
    d.mkdir(exist_ok=False, parents=True)
    env = dict(os.environ)
    result = {"lang": lang, "vm": runtime_hash, "results": {}}
    if lang in direct.LANGUAGES:
        result["route"] = "wasm"
        result["results"] = direct.run(lang, d, sdk, env, vm, guest, opts.go_frontend)
    else:
        result.update(route="carrier", relay=sha(guest))
        argv = (scripts if lang in SCRIPT_LANGS else compiled).build(lang, d, sdk, env)
        # Only persist the SDK paths required for a replay, never the inherited environment.
        keys = ("SDK_BINDING", "PYTHONPATH", "LD_LIBRARY_PATH")
        replay = {
            "argv": list(map(str, argv)),
            "env": {k: env[k] for k in keys if k in env and env[k] != os.environ.get(k)},
        }
        (d / "client.json").write_text(json.dumps(replay, indent=2) + "\n")
        for engine in ("int", "aot"):
            result["results"][engine] = serve(argv, env, d, vm, guest, engine)
            print(lang, engine, "PASS", flush=True)
    (d / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--languages", nargs="+", choices=LANGUAGES)
    parser.add_argument("--go-frontend", choices=("standard", "tinygo", "both"), default="standard")
    opts = parser.parse_args()
    verify_gate()
    sdk = Path(os.environ["SDK"]).resolve()
    vm = opts.runtime.resolve()
    out = opts.output.resolve()
    verify_output(out)
    out.mkdir(exist_ok=False, parents=True)
    runtime_hash = sha(vm)
    guest = generate(sdk, out / "relay")
    failed = []
    passed = []
    for lang in opts.languages or LANGUAGES:
        if lang not in LANGUAGES:
            raise ValueError(lang)
        try:
            verify_gate()
            passed.append(run(lang))
        except Exception:  # noqa: BLE001 - retain failures and test remaining languages
            traceback.print_exc()
            failed.append(lang)
    if sha(vm) != runtime_hash:
        raise RuntimeError("VM changed during run")
    (out / "report.json").write_text(json.dumps({"passed": passed, "failed": failed}, indent=2) + "\n")
    print("passed", len(passed), "failed", failed, flush=True)
    sys.exit(bool(failed))
