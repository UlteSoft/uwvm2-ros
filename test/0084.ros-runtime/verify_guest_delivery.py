"""Check the retained SDK, offline bundle, dual-engine and signed deployment reports.

Run the individual disk and module verifiers first. This final check rejects
different inventories, repeated approvals and changed outputs across reports.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

from verify_guest_storage import verify as storage
from verify_guest_toolchains import read_csv
from verify_industrial_deployment import HOSTS, PROFILES, TARGETS, require, sha, valid


def load(path):
    return json.loads(path.read_bytes())


def verify(lab):
    proof, work = lab / "proof", lab / "work"
    plans = read_csv(proof / "sdk-matrix.csv")
    native = {(r["platform"], r["selection"].split("/")[0], "linux-" + h): r["linux-" + h]
              for r in plans for h in HOSTS}
    rejected = {k for k, v in native.items() if v.startswith("reject:")}
    require(len(native) == 6080 and sum(v == "plan" for v in native.values()) == 5336, "default plans")
    pairs = read_csv(proof / "approved-pairs.csv")
    paired = {(r["platform"], r["language"], r["deployment_host"]): r for r in pairs}
    require(len(pairs) == len(rejected) == 744 and paired.keys() == rejected, "SDK coverage drift")
    index = load(work / "unpacked-744/index.json")
    require(len(index["selections"]) == len(pairs), "pack count")
    seen = set()
    for item in index["selections"]:
        k = item["platform"], item["language"], item["deployment_host"]
        row = paired[k]
        require(k not in seen and item["build_host"] == row["build_host"] == "linux-x86_64" and
                item["compiler"] == row["compiler_selection_sha256"] and
                item["c"] == row["c_compiler_selection_sha256"], "incorrect producer")
        metadata = work / "unpacked-744/objects" / item["vm"][:2] / item["vm"]
        require(sha(metadata) == item["vm"] and load(metadata)["runtime_sha256"] == row["vm_sha256"],
                "incorrect target VM")
        seen.add(k)
    fresh = work / "offline-round-1"
    rebuilt = [json.loads(x) for x in (fresh / "rebuild.jsonl").read_text().splitlines()]
    require(len(rebuilt) == 20 and {(r["language"], r["target"]) for r in rebuilt} ==
            {(k[1], k[2]) for k in rejected}, "missing frontend/target rebuilds")
    for item in rebuilt:
        lang, target = item["language"], item["target"]
        row = paired["abb", lang, target]
        image = fresh / lang / target.removeprefix("linux-") / "guest.wasm"
        require(item["exit_code"] == 0 and item["compiler"] == row["compiler_selection_sha256"] and
                item["vm"] == row["vm_sha256"] and item["wasm"] == sha(image) and
                item["same_wasm"] is (item["wasm"] == row["wasm32_sha256"]), "rebuild receipt")

    primary, arm, restored = [load(proof / (k + ".json")) for k in ("approved", "rust-signed", "restored-signed")]
    signed = primary + arm + restored
    require((len(primary), len(arm), len(restored)) == (230, 90, 5) and
            len({r["attempt"] for r in signed}) == len({r["approval"] for r in signed}) == 325,
            "incorrect or repeated deployment receipts")
    for host in HOSTS:
        bin_hash = sha(work / "policy-deploy" / host / "wros-deployer")
        require({r["deployer"] for r in signed if r["host"] == host} == {bin_hash}, "deployer drift")
        require({r["language"] for r in primary if r["host"] == host and r["target"] == TARGETS[0]
                 and r["profile"] == PROFILES[0]} == {k[1] for k in native}, "language gap")
    for r in signed:
        require(all(valid(r[k]) for k in ("wasm", "signed", "rights", "runtime", "manifest", "driver", "log")),
                "missing signed evidence")
    engines = load(proof / "engines.json")
    require(len(engines) == 750 and Counter(r["engine"] for r in engines) == {"int": 375, "aot": 375},
            "engine inventory")
    engine_keys = {(r["host"], r["target"], r["profile"], r["engine"], r["language"]): r["guest"]
                   for r in engines}
    for r in arm:
        mode = "int" if r["engine"] == "interpreter" else r["engine"]
        require(engine_keys[r["host"], r["target"], r["profile"], mode, "rust"] == r["wasm"], "Rust module drift")
    disks = load(proof / "guest-storage.json")
    require(len(disks) == 54 and len({r["disk_sha256"] for r in restored}) == 5, "disk coverage")
    package_hashes = [storage(work, Path(name)) for name in ("guest-prebuilt-744.tar.zst", "robot-state-guest.tar.zst")]
    for name in ("guest-prebuilt-744.tar.zst", "robot-state-guest.tar.zst"):
        require((work / name).stat().st_size > 0, "empty archive")
    return dict(baseline_native_default_plans=Counter("plan" if v == "plan" else "reject" for v in native.values()),
                offline_pairs_by_language=Counter(r["language"] for r in pairs),
                offline_pairs_by_target=Counter(r["deployment_host"] for r in pairs),
                signed_by_host=Counter(r["host"] for r in signed), engines=Counter(r["engine"] for r in engines),
                kit_sha256=sha(work / "unpacked-744/index.json"), archives=package_hashes,
                offline_rebuilds=rebuilt, reports={p: sha(proof / p) for p in
                ("approved.json", "rust-signed.json", "restored-signed.json", "engines.json",
                 "approved-pairs.csv", "guest-storage.json")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    results = verify(args.lab)
    args.output.write_text(json.dumps(results, indent=2) + "\n")
    print("Verified 744 paired toolchains, 20 offline rebuilds, 325 signed sessions and 750 engine runs")
