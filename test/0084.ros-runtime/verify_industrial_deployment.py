"""Reconcile the read-only signed-deployment regression matrix.

The archived report contains hashes and selected fields, not trust roots. Use
--lab with a retained private checkout of the test artifacts to compare the
raw receipts, serial transcripts and release ELF files. This cannot validate
the identity of physical equipment or replace on-site acceptance.
"""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
HOSTS = ("x86_64", "i686", "aarch64", "armhf", "arm")
TARGETS = ("wasm32", "wasm64", "wasm64_adm16")
FRONTENDS = ("c++", "objective-c", "objective-c++")
FEATURES = "simple32 simple64 onebyte multi atomic32 atomic64 adm16 adm16mte adm7 mixed".split()
PROFILES = ("tesla-optimus-site-full", "agility-digit-observation",
            "boston-dynamics-atlas-site-full", "boston-dynamics-stretch-site-full",
            "agility-digit-site-full")
CONTRACTS = [f"driver/joint-state/{name}@1.0.0:read:/state" for name in PROFILES]
NEGATIVE = {
    "approval": ("drift", "stale"), "preflight": ("noapproval",),
    "permissions": ("idle", "scope", "wrong", "missingcall", "lowrisk"),
    "verification": ("badbinary",), "supervision": ("trap", "offline", "uid", "partial"),
}
FAILURE = {case: stage for stage, cases in NEGATIVE.items() for case in cases}
FAILURE.update(cancel="supervision", lost="supervision")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def valid(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def matrix():
    for host in HOSTS:
        yield host, "final-probe-0"
        yield host, "final-features-0"
        for i, selected in enumerate(FRONTENDS):
            yield host, f"final-fleet-{i}"
            yield host, f"final-rust-{i}"
            languages = ("c", "rust", *FRONTENDS) if host in HOSTS[:2] else (selected,)
            for language in languages:
                yield host, f"aot-{language}-{i}"
    for label in ("cancel-0", "final-commission-0", "ack-0", "ack-1", "ack-2", "age-ack-0", "age-ack-1", "age-ack-2"):
        yield "x86_64", label


def check_log(directory, run):
    path = directory / "serial.log"
    require(sha(path) == run["serial_sha256"], f"serial hash mismatch in {path}")
    text = path.read_text(errors="replace")
    require("LAB_COMPLETE" in text and "STATE_SIGNED_FAILED" not in text, f"incomplete {path}")
    receipts = [json.JSONDecoder().raw_decode(text[m.start():])[0]
                for m in re.finditer(r'^\{\s*"schema": "wros-deploy/2"', text, re.M)]
    require(len(receipts) == len(run["receipts"]), f"receipt count in {path}")
    results = re.findall(r"^RESULT (\S+) rc=(\d+)", text, re.M)
    label = run["suite"]
    if label == "cancel-0":
        for case in ("lost", "cancel"):
            require(f"CLEAN {case}" in text and f"LOCKED {case}" in text, f"cleanup {case}")
    elif label.startswith(("ack-", "age-ack-", "final-commission-")):
        for record in receipts:
            require("Verified observation " + record["attempt_id"] in text, f"SDK check in {path}")
        if label.startswith(("ack-", "age-ack-")):
            frames = [json.loads(s) for s in (directory / "jazzy.log").read_text().splitlines()
                      if s.startswith("{")]
            require(frames == run["frames"], f"site data differs in {path}")
    else:
        regular = [(name, status) for name, status in results if not name.endswith("-run")]
        require(regular == [(r["case"], str(r["exit"])) for r in run["receipts"]], f"result in {path}")
        reviewed = [(name, status) for name, status in results if name.endswith("-run")]
        require(reviewed == [(name, "0") for name in run.get("reviewed_run", [])], f"run in {path}")
    observed = sum("contract" in row for row in run["receipts"])
    require(text.count("SITE_DATA_PASS") == observed, f"site results in {path}")
    for record, row in zip(receipts, run["receipts"]):
        data = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
        require(hashlib.sha256(data).hexdigest() == row["receipt_sha256"], f"receipt hash in {path}")
        for key in ("attempt_id", "stage", "status"):
            require(record[key] == row[key], f"unexpected {key} in {path}")
        require(record["approval_sha256"] == row["approval"], f"approval in {path}")
        if record["status"] == "FAIL":
            require(record["error"] == row["error"], f"failure reason in {path}")
            continue
        flags = ("supervised", "require_signed", "deployer_attestation_enforced", "runtime_elf_verified")
        require(all(record[k] is True for k in flags) and not record["security_warnings"]
                and not record["dev_shm_present"] and not record["run_shm_present"]
                and record["cgroup"]["memory_swap_max"] == 0 and record["cgroup"]["memory_max"] > 0,
                f"supervision in {path}")
        vm, = record["vms"]
        require(vm["exit_code"] == 0 and vm["seccomp_enforced"] and vm["unassessed_count"] == 0
                and vm["wasm_sha256"] == row["guest_sha256"] and vm["engine"] == row["engine"]
                and vm["imports_count"] == row["imports"] and vm["permissions_count"] == row["permissions"]
                and vm["max_effective_risk"] == row["risk"] <= record["max_risk_threshold"]
                and record["runtime_sha256"] == row["runtime_sha256"]
                and record["manifest_sha256"] == row["manifest_sha256"], f"VM evidence in {path}")
        require(len(record["drivers"]) == record["observations_verified"] ==
                record["driver_elfs_verified"] == int("contract" in row), f"driver count in {path}")
        if "contract" in row:
            driver, = record["drivers"]
            require(driver["observation_delivered"] is True and driver["grant"] == row["contract"]
                    and driver["sha256"] == row["provider_sha256"], f"delivery in {path}")


def check_run(run, seen):
    host, label = run["host"], run["suite"]
    where = f"{host}/{label}"
    rows = run["receipts"]
    expected_contracts = []
    if label == "final-probe-0":
        expected = {"raw", "profile", "ao", "online"} | {name for cases in NEGATIVE.values() for name in cases}
        expected_contracts = CONTRACTS[:1]
    elif label == "final-features-0":
        expected = {f"{feature}-{engine}" for feature in FEATURES for engine in ("int", "aot")}
        require(sorted(run["reviewed_run"]) == sorted(f"{name}-run" for name in FEATURES), f"run {where}")
    elif label == "cancel-0":
        expected = {"cancel", "lost"}
    else:
        index = int(label[-1])
        require(run["target"] == TARGETS[index], f"target {where}")
        expected_contracts = CONTRACTS
        if label.startswith(("ack-", "age-ack-", "final-commission-")):
            expected = set(PROFILES)
            if label.startswith(("ack-", "age-ack-")):
                frames = run["frames"]
                require([f["profile"] for f in frames] == [name + "@1.0.0" for name in PROFILES]
                        and [f["source"] for f in frames] == ["Jazzy", "Digit fixture", *["Jazzy"] * 3]
                        and all(f["bytes"] > 0 and valid(f["digest"]) for f in frames), f"frames {where}")
                if label.startswith("age-ack-"):
                    require(all(f["age_checked"] is (f["source"] == "Jazzy") for f in frames), f"age {where}")
            else:
                require(run["delayed_read_guest_wall_seconds"] >= 185, f"delayed read {where}")
        else:
            expected = {f"abi-{index}-{i}" if index or i else "optimus" for i in range(len(PROFILES))}
    require(len(rows) == len(expected) and {row["case"] for row in rows} == expected, f"cases {where}")
    require([r["contract"] for r in rows if "contract" in r] == expected_contracts, f"contracts {where}")
    for row in rows:
        name, attempt = row["case"], row["attempt_id"]
        require(re.fullmatch("[a-f0-9]{32}", attempt) and attempt not in seen and valid(row["receipt_sha256"]),
                f"invalid or reused attempt in {where}")
        seen.add(attempt)
        if name in FAILURE:
            require(row["exit"] == 1 and row["stage"] == FAILURE[name] and row["status"] == "FAIL"
                    and row["error"] and "contract" not in row, f"expected refusal {where}/{name}")
            continue
        aot = label.startswith("aot-") or name.endswith("-aot") or name == "ao"
        require(row["exit"] == 0 and row["stage"] == "complete" and row["status"] == "PASS"
                and row["engine"] == ("aot" if aot else "interpreter")
                and all(valid(row[k]) for k in ("approval", "guest_sha256", "manifest_sha256", "runtime_sha256")),
                f"invalid completion {where}/{name}")
        if "contract" in row:
            require(row["permissions"] == 6 and row["risk"] == 6 and valid(row["provider_sha256"]),
                    f"unexpected observer scope {where}/{name}")
        else:
            require(row["permissions"] == row["risk"] == 0, f"unexpected grant {where}/{name}")


def check_bindings(report, path, lab):
    require(sha(path) == report["inventory_sha256"], "SDK matrix hash")
    with path.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    keys = {(r["platform"], r["language"]) for r in rows}
    require(len(keys) == len(rows) == 1216 and len({p for p, _ in keys}) == 38
            and len({lang for _, lang in keys}) == 32, "incomplete SDK matrix")
    installed = {}
    for row in rows:
        p, lang = row["platform"], row["language"]
        available = p != "robot_state" or lang in {"c", "c++", "objc", "objcpp", "py", "rust"}
        digest = row["source_inventory_sha256"]
        require(row["installed_host_configurations"] == ("5" if available else "0")
                and (valid(digest) if available else digest == "unsupported"), f"SDK {p}/{lang}")
        installed[p, "cpp" if lang == "c++" else lang] = digest
    for host in HOSTS:
        selection = report["install"][host]
        count = Counter(r["default_plan_" + host].split(":")[0] for r in rows)
        require(count == selection["default_plan"] and set(count) == {"plan", "reject"}
                and selection["bindings"] == 1190 and selection["unavailable"] == 26, f"plans {host}")
        if lab:
            path = lab / "proof" / f"binding-{host}.jsonl"
            require(sha(path) == selection["receipt_sha256"], f"installation receipts on {host}")
            records = [json.loads(s) for s in path.read_text().splitlines() if s.startswith("{")]
            require(len(records) == len(rows) and all(r["host"] == "linux-" + host for r in records)
                    and {(r["platform"], r["language"]): r.get("sha256", "unsupported")
                         for r in records} == installed, f"installed inventories on {host}")


def verify(report, bindings, lab=None):
    require(report["schema"] == "wros-industrial-qualification/1" and report["contracts"] == CONTRACTS
            and report["features"] == FEATURES and report["guest"] == list(TARGETS)
            and report["architecture"] == list(HOSTS), "wrong matrix")
    cgroup = report["cgroup"]
    require(cgroup["memory_max"] == 64 << 30 and cgroup["swap_max"] == 0
            and cgroup["events"]["oom_kill"] == 0, "cgroup evidence")
    check_bindings(report, bindings, lab)
    checks = report["elf_checks"]
    require([c["target"] for c in checks] == list(HOSTS), "ELF host set")
    for check in checks:
        host = check["target"]
        binaries = report["binaries"][host]
        require(check["hardware"] is False
                and check["sha256"] == {k: binaries[k] for k in ("uwvm2-ros", "state-driver", "wros-deployer")},
                f"wrong ELF set for {host}")
        if lab:
            for name in ("uwvm2-ros", "state-driver", "wros-deployer", "attachment-provisioner", "cosign"):
                parent = lab / "build" / host if name == "cosign" else lab / "build" / "closing" / host
                require(sha(parent / name) == binaries[name], f"binary changed for {host}/{name}")
    runs = report["runs"]
    require(Counter((r["host"], r["suite"]) for r in runs) == Counter(matrix()), "missing or repeated suites")
    seen = set()
    for run in runs:
        check_run(run, seen)
        if lab:
            check_log(lab / "build" / run["host"] / run["suite"], run)
    rows = [r for run in runs for r in run["receipts"]]
    outcomes = Counter(row["status"] for row in rows)
    delivered = Counter(row["engine"] for row in rows if "contract" in row)
    require(len(seen) == report["receipt_count"] and outcomes == report["outcomes"], "inconsistent totals")
    require(len(report["trajectory"]) == 71 and all(t["steps"] == 1000 for t in report["trajectory"]),
            "missing simulation")
    require(len(report["publisher_checks"]) == 4 and all(
        t["accepted"] == 2 and t["rejected"] == [
            "stale", "future", "unset", "duplicate", "backwards", "frame", "second", "ambiguous"]
        for t in report["publisher_checks"]), "publisher checks")
    for host in HOSTS[:2]:
        client = report["client"][host]
        require(client["live_jazzy"] == dict.fromkeys(TARGETS, 16)
                and client["full_registry"] == 160 and client["mujoco_live"] == 140, f"clients {host}")
    require(set(t["platform"] for t in report["publisher_checks"]) ==
            {name.removesuffix("-site-full") for name in PROFILES if name.endswith("-site-full")},
            "publisher coverage")
    require(len(report["frontend_sha256"]) == 75, "incomplete guest build set")
    if lab:
        for name, digest in report["test_provenance"].items():
            require(Path(name).name == name and sha(lab / "logs" / name) == digest, f"test log {name}")
        for name, digest in report["frontend_sha256"].items():
            require(Path(name).name == name and any((root / name).is_file() and sha(root / name) == digest
                    for root in (lab / "work" / "frontend", lab / "work" / "rustguest")), f"guest {name}")
    return dict(suites=len(runs), receipts=len(seen), outcomes=outcomes, observed=delivered,
                raw_evidence_checked=bool(lab), physical_hardware=False)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    docs = ROOT / "documents/runtime"
    cli.add_argument("--report", type=Path, default=docs / "industrial-fix-1214.json")
    cli.add_argument("--bindings", type=Path, default=docs / "industrial-bindings-1214.csv")
    cli.add_argument("--lab", type=Path, help="private lab directory with build/ and proof/")
    args = cli.parse_args()
    print(json.dumps(verify(json.loads(args.report.read_bytes()), args.bindings, args.lab)))
