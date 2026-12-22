"""Add exact-name probes to the high-level client harnesses, without changing SDK sources."""

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import method_typed as harness
from evidence import ROOT, SDK, check, guard
from lookup_names import expected_names

source = harness.source
groups = expected_names()
targets = ["as", "rust", "go", "zig", "nim", "d", "odin", "moonbit"]
work = Path(os.environ["Z"])


def batches(platform):
    table = groups[platform]
    some = next(k for k, v in table.items() if v)
    negative = [k for k, v in table.items() if not v] + ["", "not.in.lookup", some + "," + some, some + "!"]
    return [(True, [k for k, v in table.items() if v]), (False, negative)]


def instrument(t, entry):
    original = source(t, entry)
    code = []
    for order, (value, labels) in enumerate(batches(entry["platform"])):
        arg = ",".join(map(json.dumps, labels))
        valid = str(value).lower()
        if t == "odin":
            for k in range(0, len(labels), 64):
                payload = ",".join(map(json.dumps, labels[k : k + 64]))
                code.append(
                    f'{{\nlabels := [?]string{{{payload}}}\nfor label in labels {{ if r.has_native_method(label) != {valid} do panic("lookup") }}\n}}'
                )
            continue
        code.append(
            {
                "rust": f"for name in &[{arg}] {{ assert!(wros_robot::has_native_method(name)=={valid}); }}",
                "zig": f"for ([_][]const u8{{{arg}}}) |n| {{ if (r.hasNativeMethod(n) != {valid}) @trap(); }}",
                "as": f"{{const ns: string[]=[{arg}];for (let j=0;j<ns.length;j++) if (r.hasNativeMethod(ns[j])!={valid}) unreachable();}}",
                "go": f"for _,label:=range []string{{{arg}}} {{if robot.HasNativeMethod(label)!={valid} {{panic(label)}}}}",
                "d": f"foreach(label; [{arg}]) if(hasNativeMethod(label)!={valid})return 1;",
                "nim": f"for label in [{arg}]:\n  if hasNativeMethod(label) != {valid}: quit(1)",
                "moonbit": f'let names{order} : Array[String] = [{arg}]\nfor label in names{order} {{ if has_native_method(label) != {valid} {{ abort("lookup") }} }}',
            }[t]
        )
    text = original.rstrip()
    end = {"nim": "", "d": "return 0; }"}.get(t, "}")
    check(not end or text.endswith(end), (t, text[-55:]))
    return text.removesuffix(end) + "\n" + "\n".join(code) + "\n" + end + "\n"


def run():
    guard()
    entries = json.loads((SDK / "src/platform/platform_contracts.json").read_bytes())["platforms"]
    out = ROOT / "typed-names"
    out.mkdir(exist_ok=True)
    (out / "capture.cjs").write_text(harness.NODE)
    args = SimpleNamespace(output=out, clients=work / "build/main", prefixes=out / "prefixes", sdk=SDK)
    args.prefixes.mkdir(exist_ok=True)
    langs = sys.argv[1:] or targets
    if "rust" in langs:
        # The driver derives its include path from the resolved executable.
        # Preserve shared toolchain inodes inside this run, never across runs.
        if not any(args.prefixes.iterdir()):
            subprocess.run(["cp", "-a", str(work / "build/prefixes") + "/.", args.prefixes], check=True)
        for name in entries:
            dest = args.prefixes / name
            rel = Path("include/u2rosv2/platform") / name / "rust"
            for src in (SDK / rel).glob("*.rs"):
                target = dest / rel / src.name
                target.unlink(missing_ok=True)
                shutil.copyfile(src, target)

    def one(team):
        name, t = team
        row = harness.run_job(args, entries[name], t)
        if row:
            row["names"] = len(groups[name])
            (out / name / t / "result.json").write_text(json.dumps(row))
        return bool(row)

    tasks = [
        (p, t)
        for p in sorted(entries, key=lambda p: -len(groups[p]))
        for t in langs
        if not (out / p / t / "result.json").exists()
    ]
    for p, t in tasks:
        old = out / p / t
        if old.is_dir():
            import time

            old.rename(old.with_name(t + ".partial-" + str(time.time_ns())))
    with patch.object(harness, "source", instrument), ThreadPoolExecutor(4) as pool:
        states = list(pool.map(one, tasks))
    check(all(states), "typed client failures")


if __name__ == "__main__":
    run()
