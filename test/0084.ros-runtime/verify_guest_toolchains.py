"""Reconcile the rejected native plans with actual dual-host compiler/VM selections.

The lab contains a read-only installation tree, SDK test modules and logs.
The archived CSV only attests to the observed build and deployment split.
"""
import argparse
import csv
import json
from functools import lru_cache
from pathlib import Path

from verify_industrial_deployment import HOSTS, ROOT, require, sha, valid


def read_csv(path):
    with path.open(newline="") as fp:
        return list(csv.DictReader(fp))


def inventory(lab, previous):
    configs = {(r["platform"], r["language"], "linux-" + h)
               for r in previous for h in HOSTS}
    require(len(configs) == 6080, "expected 38 platforms, 32 languages and 5 hosts")
    actual = {}
    for host in HOSTS:
        for line in (lab / "proof" / ("binding-" + host + ".jsonl")).read_text().splitlines():
            r = json.loads(line)
            key = r["platform"], r["language"], r["host"]
            require(r["host"] == "linux-" + host and r["status"] == "installed" and
                    r["count"] > 0 and valid(r["sha256"]) and key not in actual, f"invalid selection {key}")
            actual[key] = r["sha256"]
    require(actual.keys() == configs, "incomplete bindings installation")
    return actual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("--sessions", type=Path, required=True)
    parser.add_argument("--baseline", type=Path,
                        default=ROOT / "documents/runtime/industrial-sdk-complete-1214.csv")
    parser.add_argument("--repeat", type=Path, help="independent replay_guest_toolchains output directory")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    lab = args.lab
    previous = read_csv(args.baseline)
    bindings = inventory(lab, previous)
    rejected = {(r["platform"], r["language"], "linux-" + h)
                for r in previous for h in HOSTS if r["linux-" + h].startswith("reject:")}
    pairs = read_csv(lab / "proof/accepted-pairs.csv")
    require(len(pairs) == len(rejected) == 744 and rejected ==
            {(r["platform"], r["language"], r["deployment_host"]) for r in pairs},
            "missing, duplicate or extra precompiled pairing")
    receipts = json.loads(args.sessions.read_text())
    kits = json.loads((lab / "proof/target-kits.json").read_text())
    repeats = {}
    if args.repeat:
        for line in (args.repeat / "runs.jsonl").read_text().splitlines():
            record = json.loads(line)
            key = record["platform"], record["language"], record["host"]
            require(key in rejected and key[0] != "robot_state" and key not in repeats, "unexpected repeat")
            repeats[key] = record
        require(len(repeats) == 740, "incomplete repeat")
    out = []
    seen = set()
    digest = lru_cache(None)(sha)
    for pair in pairs:
        p, language, target = pair["platform"], pair["language"], pair["deployment_host"]
        name = p, language, target
        arch = target.removeprefix("linux-")
        prefix = lab / "work/install/review" / p
        app = lab / "work/apps" / p / language
        result = json.loads((app / "result.json").read_text())
        image = app / "guest.wasm"
        wasm = digest(image)
        producer = prefix / language / "binary"
        require(pair["build_host"] == "linux-x86_64" and
                result["sdk"] == pair["compiler_selection_sha256"] == digest(producer / "selection.json") and
                pair["c_compiler_selection_sha256"] ==
                ("" if language == "rust" else digest(prefix / "c/binary/selection.json")),
                f"compiler identity {name}")
        kit = kits[target]
        require(kit["runtime_sha256"] == pair["vm_sha256"] ==
                digest(Path(kit["directory"]) / "bin/uwvm2-ros") == digest(lab / "work/host" / arch / "uwvm2-ros"),
                f"VM identity {name}")
        require(result["platform"] == p and result["language"] == language and result["target"] == "wasm32"
                and wasm == result["sha256"] and image.read_bytes().startswith(b"\0asm\1\0\0\0")
                and "function signature mismatch" not in (app / "build.log").read_text(errors="replace"),
                f"build mismatch {name}")
        if p == "robot_state":
            matching = [r for r in receipts if r["host"] == arch and r["language"] == language
                        and r["target"] == "wasm32" and r["wasm"] == wasm]
            require(len(matching) == 1 and valid(matching[0]["signed"]), f"signed deployment {name}")
            evidence, proof = "signed-site-replay", matching[0]["log"]
        else:
            require((app / ("target-" + arch)).read_text() == wasm, f"VM execution marker {name}")
            evidence, proof = "platform-guest-exit-0", sha(app / ("vm-" + arch))
        seen.add((p, language))
        repeat = ""
        if args.repeat and p != "robot_state":
            record = repeats.pop(name)
            require(record["vm"] == pair["vm_sha256"] and record["module"] == wasm
                    and type(record["exit_code"]) is int and record["exit_code"] == 0
                    and record["log"] == sha(args.repeat / p / language / arch / "vm.log"),
                    f"repeat mismatch {name}")
            repeat = "exit-0"
        out.append(dict(pair, wasm32_sha256=wasm, execution=evidence, log_sha256=proof, repeat=repeat,
                        source_selection_sha256=bindings[name]))
    require(len(seen) == 260, "unexpected count of platform-specific compiler builds")
    with args.output.open("w", newline="") as fp:
        writer = csv.DictWriter(fp, list(out[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(sorted(out, key=lambda r: (r["platform"], r["language"], r["deployment_host"])))
    print(f"bindings={len(bindings)} producer_builds={len(seen)} paired_runs={len(out)}")


if __name__ == "__main__":
    main()
