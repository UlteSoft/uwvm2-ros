"""Offline consistency check for the fixed 2026-12-16 inventory. Requires no SDK or network."""

import csv
import gzip
import hashlib
import itertools
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

ARCHES = ("x86_64", "i686", "aarch64", "armhf", "arm")
TARGETS = ("wasm32", "wasm64", "wasm64_adm16")
ENGINES = ("int", "aot")
CATALOG_SHA = "d317931f984c77f790989037c17ef570a62847dfac95841036a24865c93a3c0c"
LEVELS = {
    "elephant": {"packet", "transport", "value", "signature", "vendor_error"},
    "hello_robot": {"dispatch", "body"},
    "franka": {"compiled", "linked"},
    "doosan": {"abi", "inline"},
    "kinova": {"abi"},
    "abb": {"legacy", "http", "declaration", "abb_value"},
    "fanuc": {"exchange", "codec", "specification"},
    "universal_robots": {"binding"},
}
BODY = {"packet", "transport", "value", "body", "inline", "linked", "http", "abb_value"}
BOUNDARY = {"abi", "dispatch", "signature", "exchange", "codec"}
STATIC = {"declaration", "compiled", "binding"}


def check(cond, message):
    if not cond:
        raise ValueError(message)


def hashed(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def sha(file):
    h = hashlib.sha256()
    with file.open("rb") as f:
        for data in iter(lambda: f.read(1 << 20), b""):
            h.update(data)
    return h.hexdigest()


def unique(pairs):
    d = dict(pairs)
    check(len(d) == len(pairs), "duplicate JSON key")
    return d


def load(file):
    raw = file.read_bytes()
    if file.suffix == ".gz":
        raw = gzip.decompress(raw)
    return json.loads(raw, object_pairs_hook=unique)


def classify(level):
    if level in BODY:
        return "vendor_code"
    if level in BOUNDARY:
        return "boundary_only"
    if level in STATIC:
        return "static_only"
    return level


def verify_receipt(p, n, r):
    level = r["level"]
    check(level in LEVELS.get(p, {"specification"}), (p, n, level))
    if level in {"packet", "transport", "value", "body", "abi", "inline", "dispatch"}:
        check(all(hashed(r.get(k)) for k in ("request", "response", "observation")), n)
    if p == "elephant":
        check(r["source"].startswith("pymycobot-v4.0.8/pymycobot/"), n)
        if level == "packet":
            check(r["events"] and set(r["events"]) == {"frame"}, n)
        if level == "transport":
            check(r["events"] and set(r["events"]) != {"frame"}, n)
        if level == "value":
            check(not r["events"], n)
        if level == "vendor_error":
            check(
                n.startswith("Pro630Client/")
                and r["reason"] == "KeyError: 'Pro630Client'"
                and hashed(r["request"])
                and r["response"] == hashlib.sha256(b"\1KeyError").hexdigest(),
                n,
            )
        if level == "signature":
            check(bool(r["reason"]), n)
    if p == "hello_robot":
        check(hashed(r["module_sha256"]) and r["version"] and r["source"], n)
    if p == "abb":
        check((level == "legacy") == (r["kind"] not in ("public_member", "header")), n)
        if level in ("abb_value", "http"):
            check(hashlib.sha256(r["trace"].encode()).hexdigest() == r["observation"], n)
            check(r["revision"] == "3a5914ef383a18e99c14f90831528ffda943cf97", n)
        if level == "abb_value":
            check(r["kind"] == "public_member" and r["trace"].startswith("value:") and len(r["trace"]) > 6, n)
        if level == "http":
            lines, error, _ = r["trace"].partition("exception:")
            check(
                r["kind"] == "public_member"
                and r["requests"] == len(lines.splitlines()) > 0
                and r["exception"] is bool(error)
                and all(
                    l.startswith(("GET /", "POST /", "DELETE /", "PUT /"))
                    or (
                        n.startswith("POCOClient::http")
                        and l
                        == n.split("::http")[1].upper()
                        + " fixture "
                        + ("fixture" if n.endswith(("Post", "Put")) else "")
                    )
                    for l in lines.splitlines()
                ),
                n,
            )
    if p == "franka":
        check(r["versions"] and all(r["versions"].values()), n)
        if level == "linked":
            check(
                r["cases"] and all(sym in r["versions"]["0.20.4"] and hashed(h) for sym, h in r["cases"]), n
            )
    if p == "kinova":
        check(
            n.split(".")[1] == r["target"]
            and r["checked_arguments"] >= 0
            and r["tail_control"] is n.endswith(("GetAPIVersion", "OpenRS485_Read")),
            n,
        )
    if p == "doosan":
        check((level == "inline") == n.startswith("cpp/") and r["target"], n)
        edits = r["changed_inputs"]
        check(
            bool(edits) == (r["array_elements"] > 0)
            and len(set(edits.values())) == len(edits)
            and all(hashed(v) and v != r["observation"] for v in edits.values()),
            n,
        )
    if p == "universal_robots":
        check(r["signatures"] and hashed(r["module_sha256"]), n)
    if level in ("exchange", "codec"):
        check(r["versions"] and (level == "exchange") == all(v["route"] for v in r["versions"].values()), n)
        for version in r["versions"].values():
            check(version["cases"] and all(hashed(a) and hashed(b) for a, b in version["cases"]), n)


def supplemental(extra):
    groups = Counter(r["level"] for r in extra.values())
    check(groups == {"http": 32, "abb_value": 2, "declaration": 26}, "new ABB members")
    rows = []
    for name, item in sorted(extra.items()):
        check(item["declaration"], name)
        for path, line, owner, method, signature in item["declaration"]:
            check(
                path.startswith(
                    ("abb_librws/include/abb_librws/", "abb_egm_rws_managers/include/abb_egm_rws_managers/")
                )
                and line > 0
                and signature
                and name == owner.split("::")[-1] + "::" + method,
                name,
            )
        verify_receipt("abb", name, dict(item, kind="public_member"))
        first = item["declaration"][0]
        rows.append(
            dict(
                name=name,
                level=item["level"],
                source=f"{first[0]}:{first[1]}",
                target=first[2] + "::" + first[3],
                full_equivalence="UNVERIFIED",
            )
        )
    return rows


def supporting(proof):
    spot = proof["spot"]
    check(
        spot["contracts"] == proof["regression"]["contracts"]
        and spot["scope"] == "OFFLINE_PARTIAL"
        and spot["robot_connection"] is False
        and len(spot["cases"]) == 42
        and len({(r["method"], r["case"]) for r in spot["cases"]}) == 42
        and all(hashed(r["sha256"]) for r in spot["cases"]),
        "Spot evidence",
    )
    service = proof["services"]["methods"]
    check(
        Counter(x["status"] for x in service) == {"PASS": 1054, "COMPAT_PASS": 2}
        and sum(x["cases"] for x in service) == 2670
        and len({(x["platform"], x["name"]) for x in service}) == 1056
        and all(hashed(x["sha256"]) and hashed(x["signature"]) for x in service),
        "service evidence",
    )
    methods = {(r["platform"], r["method"]) for r in proof["regression"]["methods"]}
    methods.update(("boston_dynamics", r["method"]) for r in spot["cases"])
    methods.update((r["platform"].split(".", 1)[0], r["name"]) for r in service if r["status"] == "PASS")
    return methods


def inventory(baseline, proof):
    rows = {}
    for item in baseline:
        key = (item["platform"], item["catalog_name"])
        check(key not in rows, key)
        rows[key] = item
    check(len(rows) == 8769, "catalog length")
    todo = {key for key, row in rows.items() if row["vendor_sdk_offline"] == "UNTESTED"}
    check(
        len(todo) == 7831 and sum(row["embedded_lookup"] == "True" for row in baseline) == 963,
        "original totals",
    )
    check(not (proof["extra"].keys() & {n for p, n in rows if p == "abb"}), "extra ABB name in baseline")
    observed = supporting(proof)
    methods = proof["methods"]
    check(all(details for details in methods.values()), "empty method set")
    check(
        {(p, n) for p, details in methods.items() for n in details} == todo,
        "missing, extra or previously counted entry",
    )
    keys = {n for p, n in rows if p == "elephant"}
    check(set(proof["dispatch"]) == keys and len(keys) == 5187, "Elephant dispatch keys")
    check(
        all(
            set(r) == {"request", "response", "observation"} and all(map(hashed, r.values()))
            for r in proof["dispatch"].values()
        ),
        "dispatch receipts",
    )
    drfl = methods["doosan"].values()
    kinova = methods["kinova"].values()
    check(
        sum(len(r["changed_inputs"]) for r in drfl) == 460
        and sum(r["array_elements"] for r in drfl) == 19318
        and sum(bool(r["array_elements"]) for r in drfl) == 221,
        "DRFL array arguments",
    )
    check(
        sum(r["checked_arguments"] for r in kinova) == 345 and sum(r["tail_control"] for r in kinova) == 4,
        "Kinova arguments",
    )
    prior = proof["regression"]
    fixtures = prior["methods"]
    check(
        len({(r["platform"], r["method"]) for r in fixtures})
        == len(fixtures)
        == prior["total_methods"]
        == 1277,
        "vendor fixtures",
    )
    check(
        sum(r["cases"] for r in fixtures) == prior["total_cases"] == 2306
        and all(r["status"] == "PASS" for r in fixtures),
        "regression status",
    )
    check({r["platform"] for r in fixtures} == {p for p, n in rows}, "vendor platforms")
    contracts = prior["elephant_contracts"]["rows"]
    check(len(contracts) == len(keys) and {r["name"] for r in contracts} == keys, "Elephant contract keys")
    for row in contracts:
        if row["name"] in methods["elephant"]:
            check(row["source"] == methods["elephant"][row["name"]]["source"], row["name"])
    check(sum(bool(r["cycle"]) for r in contracts) == 419, "cyclic methods")
    output = []
    for (p, n), old in rows.items():
        if (p, n) in todo:
            r = methods[p][n]
            verify_receipt(p, n, r)
            if r["level"] == "specification":
                check(old["from_domain_spec"] == "True", n)
        else:
            check(
                old["vendor_sdk_offline"] == "FIXTURE_PASS" and (p, old["vendor_sdk_method"]) in observed,
                (p, n),
            )
            r = dict(level="prior_fixture", target=old["vendor_sdk_method"])
        output.append(
            dict(
                platform=p,
                name=n,
                embedded=old["embedded_lookup"],
                group=classify(r["level"]),
                level=r["level"],
                source=r.get("source", ""),
                target=r.get("target", ""),
                reason=r.get("reason", ""),
                full_equivalence="UNVERIFIED",
            )
        )
    check(
        Counter(r["level"] for r in output)
        == {
            "packet": 3071,
            "prior_fixture": 938,
            "transport": 937,
            "dispatch": 831,
            "abi": 677,
            "signature": 488,
            "specification": 337,
            "inline": 319,
            "legacy": 260,
            "body": 241,
            "value": 167,
            "declaration": 117,
            "http": 113,
            "vendor_error": 112,
            "compiled": 101,
            "linked": 21,
            "abb_value": 18,
            "binding": 11,
            "exchange": 6,
            "codec": 4,
        },
        "unexpected evidence levels in fixed snapshot",
    )
    return output


def verify_host(hosts, platforms, vm, pins):
    check(
        set(pins["carriers"]) == platforms
        and set(pins["vm"]) == set(ARCHES)
        and set(pins["lookup"]) == {t + s for t in TARGETS for s in ("", "-negative")},
        "input manifest",
    )
    check(set(hosts) == set(ARCHES), "host set")
    common = {}
    for arch, r in hosts.items():
        check(arch == r["host"] and hashed(r["vm"]) and r["vm"] == pins["vm"][arch], "VM")
        if arch == "x86_64":
            check(vm == r["vm"], "regression VM")
        check(hashed(r["qemu"]) if arch in ARCHES[2:] else r["qemu"] is None, arch)
        records = r["runs"]
        check(
            len(records) == 72
            and {(e["platform"], e["engine"]) for e in records} == set(itertools.product(platforms, ENGINES)),
            arch,
        )
        for e in records:
            check(
                e["exit_code"] == 0
                and hashed(e["wasm"])
                and e["wasm"] == pins["carriers"][e["platform"]]
                and common.setdefault(e["platform"], e["wasm"]) == e["wasm"],
                e,
            )
        checks = r["lookups"]
        check(
            len(checks) == 12
            and {(e["target"], e["engine"], e["negative"]) for e in checks}
            == set(itertools.product(TARGETS, ENGINES, [False, True])),
            arch,
        )
        for e in checks:
            key = e["target"], e["negative"]
            check(
                hashed(e["error"]) and (e["error"] != hashlib.sha256(b"").hexdigest()) == e["negative"], key
            )
            check(type(e["negative"]) is bool and e["exit_code"] == (120 if e["negative"] else 0), key)
            image = pins["lookup"][e["target"] + ("-negative" if e["negative"] else "")]
            check(hashed(e["wasm"]) and common.setdefault(key, e["wasm"]) == e["wasm"] == image, e)
    check(len({common[t, n] for t, n in itertools.product(TARGETS, [True, False])}) == 6, "guest images")


def timing(t):
    check(
        t["declarations"] == 27625
        and t["shapes"] == 1366
        and t["outcomes"] == {"accepted": 1715, "rejected": 7847},
        "signature matrix",
    )
    for k, n in [("binder", 4098), ("request", 1072)]:
        x = t[k]
        check(
            x["calls_per_sample"] == n
            and len(x["pairs"]) == 15
            and all(len(pair) == 2 and min(pair) > 0 for pair in x["pairs"]),
            k,
        )
        a, b = [statistics.median(z) / n for z in zip(*x["pairs"])]
        check([a, b] == x["median_ns"] and a / b == x["speedup"], k)


def timings(root):
    series = []
    timing(load(root / "timing.json"))
    if (root / "repeat.json").is_file():
        replica = load(root / "repeat.json")
        timing(replica["timing"])
        if "pinned" in replica:
            series.append(replica["pinned"])
        check(
            replica["digests"]
            == {
                k: sha(root / k) for k in ("names.csv", "platforms.csv", "evidence.json.gz", "abb-extra.csv")
            },
            "second run differs",
        )
    if (root / "core-timing.json").is_file():
        series.append(load(root / "core-timing.json"))
    for data in series:
        check(data["core"] and data["atom"] and not set(data["core"]) & set(data["atom"]), "CPU types")
        trials = data["trials"]
        check(len(trials) == 4, "pinned trials")
        p, e = trials[0]["cpu"], trials[1]["cpu"]
        check(
            p in data["core"] and e in data["atom"] and [r["cpu"] for r in trials] == [p, e, e, p],
            "affinity sequence",
        )
        for trial in trials:
            timing(trial["measurement"])


def aggregate(rows):
    results = []
    for p in sorted(set(r["platform"] for r in rows)):
        items = [r for r in rows if r["platform"] == p]
        count = Counter(r["group"] for r in items)
        keys = [
            "prior_fixture",
            "vendor_code",
            "boundary_only",
            "vendor_error",
            "static_only",
            "legacy",
            "specification",
        ]
        check(sum(count[k] for k in keys) == len(items), p)
        results.append(dict(platform=p, labels=str(len(items)), **{k: str(count[k]) for k in keys}))
    return results


def verify(root):
    expected = {f.name for f in root.iterdir() if f.is_file() and f.name != "SHA256SUMS"}
    seen = set()
    for line in (root / "SHA256SUMS").read_text().splitlines():
        h, name = line.split("  ", 1)
        check(name in expected and name not in seen and sha(root / name) == h, name)
        seen.add(name)
    check(seen == expected, "artifact set")
    base = root.parent / "ros-review-1216/native-methods.csv"
    check(sha(base) == CATALOG_SHA, "previous inventory changed")
    inputs = load(root / "inputs.json")
    check(
        inputs["catalog"] == CATALOG_SHA and inputs["runners"]["verify.py"] == sha(root / "verify.py"),
        "source snapshot",
    )
    receipts = load(root / "evidence.json.gz")
    check(
        inputs["sdk"]["src/platform/platform_contracts.json"] == receipts["regression"]["contracts"],
        "contracts",
    )
    for name, h in receipts["regression"]["elephant_contracts"]["sdk"].items():
        check(inputs["sdk"]["platform/elephant/" + name] == h, name)
    with base.open() as f:
        rows = inventory(list(csv.DictReader(f)), receipts)
    with (root / "abb-extra.csv").open() as f:
        check(list(csv.DictReader(f)) == supplemental(receipts["extra"]), "ABB supplement")
    with (root / "names.csv").open() as f:
        check(list(csv.DictReader(f)) == rows, "name evidence")
    with (root / "platforms.csv").open() as f:
        check(list(csv.DictReader(f)) == aggregate(rows), "platform totals")
    timings(root)
    verify_host(
        load(root / "hosts.json"),
        {r["platform"] for r in rows},
        receipts["regression"]["vm"],
        inputs["executables"],
    )
    print("Verified", len(rows), "labels,", dict(Counter(r["group"] for r in rows)))
    print("360 carrier runs, 30 lookup runs and 30 trap controls. Archive checks only.")


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent)
