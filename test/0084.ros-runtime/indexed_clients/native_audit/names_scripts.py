"""Run name discovery in the scripting SDKs alongside real domain calls."""

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import method_scripts as harness
from domain_methods import evaluate, sdk_binding
from evidence import ROOT, SDK, check, guard
from names_typed import batches, groups
from run_scene_vm import sha

script, js = harness.script, harness.js


def probes(entry, t):
    body = []
    for value, labels in batches(entry["platform"]):
        # Keep literal and parser limits independent of the registry size.
        for i in range(0, len(labels), 128):
            keys = list(map(json.dumps, labels[i : i + 128]))
            data = ",".join(keys)
            valid = str(value).lower()
            vals = " ".join(keys)
            body.append(
                {
                    "js": f"for (const label of [{data}]) if (M.hasNativeMethod(label)!=={valid}) throw new Error(label);",
                    "php": f"foreach ([{data}] as $n) if (M\\Robot::hasNativeMethod($n)!=={valid}) exit(8);",
                    "lua": f"for _,k in ipairs({{{data}}}) do assert(m.has_native_method(k)=={valid}) end",
                    "ruby": f"[{data}].each {{ |k| raise k unless M.has_native_method(k)=={valid} }}",
                    "perl": f"for my $k ({data}) {{die $k if UwRosV2::PlatformRobot::has_native_method($k)!={int(value)};}}",
                    "cl": f"""(dolist (s '({vals})) (assert (eq (not (null (has-native-method s))) {"t" if value else "nil"})))""",
                    "tcl": f"foreach k [list {vals}] {{ if {{ [::uwrosv2_robot::has_native_method $k] != {int(value)} }} {{ error $k }} }}",
                    "r": f"for (label in c({data})) stopifnot(wros_has_native_method(label)=={valid.upper()})",
                }[t]
            )
    return "\n".join(body) + "\n"


def run():
    guard()
    entries = json.loads((SDK / "src/platform/platform_contracts.json").read_bytes())["platforms"]
    out = ROOT / "script-names"
    out.mkdir(exist_ok=True)
    args = SimpleNamespace(sdk=SDK, output=out)

    def blocked(*_):
        raise AssertionError("unexpected transport")

    sys.modules["_uwros_runtime"] = SimpleNamespace(raw=blocked, address=blocked)
    sys.path.insert(0, str(SDK / "include/u2rosv2/universal/py"))
    (out / "shared").mkdir(exist_ok=True)
    shutil.copyfile(SDK / "include/u2rosv2/platform/shared/reader.mjs", out / "shared/reader.mjs")
    todo = [e for p, e in entries.items() if not (out / p / "result.json").exists()]
    if not todo:
        return
    for e in todo:
        d = out / e["platform"]
        if d.is_dir():
            import time

            d.rename(d.with_name(d.name + ".partial-" + str(time.time_ns())))
    with patch.object(harness, "js", lambda e, t: js(e, t) + probes(e, "js")):
        files = [harness.prepare(args, e) for e in todo]
    subprocess.run(
        ["node", "-e", harness.TSC, SDK / "src/compilers/typescript/compiler/typescript.js", *files],
        cwd=out,
        check=True,
        timeout=320,
    )

    def test(e):
        rows = harness.evaluate(args, e)
        p = e["platform"]
        for r in rows:
            r["names"] = len(groups[p])
        (out / p / "result.json").write_text(json.dumps(rows + [pys[p]]))
        print("PASS", p, flush=True)

    pys = {}
    for e in todo:
        p = e["platform"]
        api = sdk_binding(args, e)
        for valid, labels in batches(p):
            for k in labels:
                check(api.has_native_method(k) is valid, (p, k))
        pys[p] = dict(
            platform=p,
            language="py",
            names=len(groups[p]),
            methods=evaluate(e, api),
            binding=sha(Path(api.__file__)),
        )
    with (
        patch.object(harness, "script", lambda e, t: script(e, t) + probes(e, t)),
        ThreadPoolExecutor(4) as pool,
    ):
        list(pool.map(test, todo))


if __name__ == "__main__":
    run()
