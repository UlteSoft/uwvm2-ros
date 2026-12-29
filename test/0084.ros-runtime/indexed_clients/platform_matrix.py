"""Run a distinct SDK client against each platform on the real VM."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import LANGUAGES, SCRIPT_LANGS, compiled, direct, scripts
from relay import EXPECTED, generate, operation, serve_streamed, verify_output
from run_scene_vm import sha, verify_gate


def execute(args, entry, lang, guest):
    verify_gate()
    name = entry["platform"]
    folder = args.output / name / "clients" / lang
    folder.mkdir(exist_ok=False, parents=True)
    env = dict(os.environ)
    env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(folder / "tmp")
    (folder / "tmp").mkdir()
    info = dict(
        platform=name,
        language=lang,
        module=entry["extension_module"],
        operation=operation(entry),
        sample=entry["wire_sample"],
        vm=args.vm_hash,
    )
    try:
        if lang in direct.LANGUAGES:
            if lang == "rust":
                env["WRRS"] = str(args.prefixes / name / "bin/wrrs")
            info["route"] = "wasm"
            info["runs"] = direct.run(
                lang, folder, args.sdk, env, args.runtime, guest, args.go_frontend, entry
            )
        else:
            info.update(route="carrier", relay=sha(guest), calls_per_instance=len(EXPECTED))
            builder = scripts if lang in SCRIPT_LANGS else compiled
            argv = builder.build(lang, folder, args.sdk, env, entry)
            info["runs"] = [
                dict(engine=engine, calls=serve_streamed([(argv, env, folder)], args.runtime, guest, engine, entry)[0])
                for engine in ("int", "aot")
            ]
        if {x["engine"] for x in info["runs"]} != {"int", "aot"}:
            raise ValueError("both engines required")
        info["passed"] = True
    except Exception as error:
        (folder / "exception.log").write_text(traceback.format_exc())
        info.update(passed=False, error=type(error).__name__)
    (folder / "result.json").write_text(json.dumps(info, indent=2) + "\n")
    print("PASS" if info["passed"] else "FAIL", name, lang, flush=True)
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("runtime", "sdk", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--prefixes", type=Path)
    parser.add_argument("--languages", nargs="+", choices=LANGUAGES, default=LANGUAGES)
    parser.add_argument("--platforms", nargs="+")
    parser.add_argument("--go-frontend", choices=("standard", "tinygo", "both"), default="tinygo")
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    verify_gate()
    args.sdk, args.output, args.runtime = (p.resolve() for p in (args.sdk, args.output, args.runtime))
    verify_output(args.output)
    if "rust" in args.languages and not args.prefixes:
        parser.error("rust needs per-platform --prefixes")
    contracts = args.sdk / "src/platform/platform_contracts.json"
    data = json.loads(contracts.read_text())["platforms"]
    platforms = args.platforms or list(data)
    if len(set(platforms)) != len(platforms) or len(set(args.languages)) != len(args.languages):
        parser.error("duplicate platform or language")
    args.output.mkdir(exist_ok=False, parents=True)
    args.vm_hash = sha(args.runtime)
    jobs = []
    for name in platforms:
        entry = data[name]
        if name != entry["platform"]:
            raise ValueError(name)
        directory = args.output / name
        guest = generate(args.sdk, directory / "relay", entry=entry)
        stream = None
        if set(args.languages) - set(direct.LANGUAGES):
            stream = generate(args.sdk, directory / "stream", repeats=len(EXPECTED), entry=entry)
        jobs.extend((args, entry, lang, guest if lang in direct.LANGUAGES else stream)
                    for lang in args.languages)
    with ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(lambda params: execute(*params), jobs))
    if args.vm_hash != sha(args.runtime):
        raise RuntimeError("runtime changed")
    failed = [(row["platform"], row["language"]) for row in results if not row["passed"]]
    (args.output / "summary.json").write_text(
        json.dumps(
            dict(
                vm=args.vm_hash,
                contract=sha(contracts),
                platforms=platforms,
                languages=list(args.languages),
                total=len(results),
                failed=failed,
            ),
            indent=2,
        )
        + "\n"
    )
    print("tested", len(results), "failed", len(failed), flush=True)
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main())
