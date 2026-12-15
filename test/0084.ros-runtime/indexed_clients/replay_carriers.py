"""Batch the actual 25 host language argument streams for replay by each VM."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import EXPECTED, generate, operation, platform_cases, verify_output
from run_scene_vm import verify_gate, sha
from run_ros_sdk_matrix import flags
from run import LANGUAGES
from direct import LANGUAGES as DIRECT


def captures(build, entry):
    platform = entry["platform"]
    samples = [
        dict(args=list(args), code=rc) for args, rc in zip(platform_cases(entry), EXPECTED, strict=True)
    ]
    data = []
    digests = {}
    for lang in sorted(set(LANGUAGES) - set(DIRECT)):
        found = [
            p
            for batch in ("main", "second")
            if (p := build / batch / platform / "clients" / lang / "result.json").is_file()
        ]
        if len(found) != 1:
            raise ValueError((platform, lang, found))
        source = found[0]
        result = json.loads(source.read_text())
        if (
            result["platform"] != platform
            or result["language"] != lang
            or not result["passed"]
            or result["module"] != entry["extension_module"]
            or result["operation"] != operation(entry)
            or result["route"] != "carrier"
            or result["runs"] != [dict(engine=m, calls=samples) for m in ("int", "aot")]
        ):
            raise ValueError((source, "capture"))
        digests[lang] = sha(source)
        data.extend((r["args"], r["code"]) for r in result["runs"][0]["calls"])
    if len(digests) != 25 or len(data) != 200:
        raise ValueError(platform)
    return data, digests


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", type=Path, required=True)
    p.add_argument("--build", type=Path, required=True)
    args = p.parse_args()
    verify_gate()
    build = args.build.resolve()
    verify_output(build)
    sdk = args.sdk.resolve()
    out = build / "carriers-input"
    out.mkdir(exist_ok=False)
    source = sdk / "src/platform/platform_contracts.json"
    platforms = json.loads(source.read_text())["platforms"]
    index = {}
    rows = []
    for platform, entry in sorted(platforms.items()):
        data, checks = captures(build, entry)
        binary = generate(sdk, build / "carriers" / platform, entry=entry, captured=data)
        dst = out / f"carriers-{platform}.wasm"
        dst.hardlink_to(binary)
        index[platform] = dict(inputs=checks, calls=len(data), guest=sha(dst))
        for engine in ("int", "aot"):
            params = flags(entry["extension_module"], dst.name, engine)
            rows.append(" ".join([f"carriers-{platform}-{engine}", "0", *params]))
    (out / "argv").write_text("\n".join(rows) + "\n")
    (out / "captures.json").write_text(
        json.dumps(dict(contracts=sha(source), sources=index), sort_keys=True, indent=2)
    )
    (out / "manifest.json").write_text(json.dumps({p.name: sha(p) for p in out.iterdir()}, sort_keys=True))


if __name__ == "__main__":
    main()
