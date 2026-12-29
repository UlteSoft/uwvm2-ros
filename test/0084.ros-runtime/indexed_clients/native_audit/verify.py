"""Offline consistency check for the fixed 2026-12-16 inventory. Requires no SDK or network."""

import csv
import gzip
import hashlib
import itertools
import json
import math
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
    "universal_robots": {"rtde"},
}
BODY = {"packet", "transport", "value", "body", "inline", "linked", "http", "abb_value", "rtde"}
BOUNDARY = {"abi", "dispatch", "signature", "exchange", "codec"}
STATIC = {"declaration", "compiled"}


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
            ctrl = r["isolated_control"]
            check(ctrl["outcome"] in ("match", "different", "different implementation", "unresolved"), n)
            if ctrl["outcome"] in ("match", "different"):
                check(
                    hashed(ctrl["serial"])
                    and hashed(ctrl["test_only"])
                    and (ctrl["outcome"] == "match") == (ctrl["serial"] == ctrl["test_only"]),
                    n,
                )
            check(
                n.startswith("Pro630Client/")
                and r["reason"] == "KeyError: 'Pro630Client'"
                and hashed(r["request"])
                and r["response"] == hashlib.sha256(b"\1KeyError").hexdigest(),
                n,
            )
        if level == "signature":
            check(bool(r["reason"]), n)
        if "rejection" in r:
            refusal = r["rejection"]
            check(
                level == "signature"
                and r["reason"].startswith("NotImplementedError:")
                and refusal["type"] == "NotImplementedError"
                and hashed(refusal["request"])
                and refusal["response"] == hashlib.sha256(b"\1NotImplementedError").hexdigest(),
                n,
            )
    if p == "hello_robot":
        if "rejection" in r:
            negative = r["rejection"]
            check(
                level == "dispatch"
                and negative["type"] == r["reason"]
                and negative["type"] in ("DeprecationWarning", "NotImplementedError")
                and hashed(negative["request"])
                and isinstance(negative["message"], str),
                n,
            )
        if "fixture" in r:
            sample = r["fixture"]
            check(
                level == "body"
                and "numerical" not in r
                and type(sample["result"]) is bool
                and type(sample["state_changed"]) is bool
                and isinstance(sample["events"], list)
                and all(isinstance(e, str) and e for e in sample["events"])
                and (sample["result"] or sample["state_changed"] or sample["events"])
                and sample["endpoint"] == r["observation"],
                n,
            )
        if "numerical" in r:
            samples = r["numerical"]
            check(
                level == "body"
                and n.startswith(
                    (
                        "Arm.",
                        "Lift.",
                        "Stepper.",
                        "Base.",
                        "GripperConversion.",
                        "RobotJoints.",
                        "Pimu.",
                        "PimuBase.",
                        "StepperHelpers.",
                        "StepperBase.",
                        "Stepper_Protocol_P4.",
                    )
                )
                and len(samples)
                == (5 if n.endswith((".effort_pct_to_current", ".current_to_effort_pct")) else 3),
                n,
            )
            check(
                hashlib.sha256(json.dumps(samples, sort_keys=True, allow_nan=False).encode()).hexdigest()
                == r["observation"],
                n,
            )

            def same(a, b):
                if isinstance(b, list):
                    return (
                        isinstance(a, list)
                        and len(a) == len(b) == 2
                        and all(same(x, y) for x, y in zip(a, b))
                    )
                if isinstance(b, dict):
                    return isinstance(a, dict) and a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
                return (
                    type(a) in (int, float)
                    and type(b) in (int, float)
                    and math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-10)
                )

            for case in samples:
                check(
                    hashed(case["request"])
                    and hashed(case["response"])
                    and same(case["value"], case["expected"]),
                    n,
                )
            check(r["request"] == samples[-1]["request"] and r["response"] == samples[-1]["response"], n)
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
        check(
            r["signatures"]
            and hashed(r["module_sha256"])
            and r["version"] == "1.6.6"
            and hashed(r["body_sha256"])
            and r["trace"] == "RTDE 54 sends 7 invalid 3 reads 3 missing"
            and r["implementation"] == "src/rtde_" + n.split("::")[0][4:-9].lower() + "_interface.cpp",
            n,
        )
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


def verify_constructor(receipts, actual):
    row = receipts["methods"]["elephant"]["Pro630Client/send_angles"]
    check(set(actual) == {"default", "restricted", "accepted"}, "constructor paths")
    outcomes = {
        "default": row["response"],
        "restricted": hashlib.sha256(b"\1ValueError").hexdigest(),
        "accepted": "a4ee7dbd54972b833c1e1d56f23ce30750454de2f23dd738630db6d11419f71c",
    }
    for name, r in actual.items():
        check(
            r
            == dict(
                closed=1,
                constructor=1,
                reader=1,
                messages=int(name == "accepted"),
                request=row["request"],
                response=outcomes[name],
            ),
            ("factory", name),
        )


def configured_clients(proof):
    subset = {k: v for k, v in proof["methods"]["elephant"].items() if v["level"] == "vendor_error"}
    configured = proof["configured_client"]
    check(len(subset) == 112 and configured.keys() == subset.keys(), "configured keys")
    expected = dict.fromkeys(
        (
            "angles_min angles_max coords_min coords_max before_open bool cross_instance empty_range "
            "existing extra foreign_validator inf inverted large length missing missing_validator nan "
            "narrow null other_model other_release text type wrong_device"
        ).split(),
        "ValueError",
    )
    expected.update(default="unchanged", source="PermissionError", vendor_unchanged="KeyError")
    check(expected == proof["client_controls"], "site calibration controls")
    output = []
    for n, r in sorted(configured.items()):
        orig = subset[n]
        check(orig["source"] == r["source"] and orig["request"] == r["request"] and hashed(r["request"]), n)
        if n == "Pro630Client/go_home":
            check(
                r["outcome"] == "six_axis_rejection"
                and "events" not in r
                and "observation" not in r
                and r["response"] == hashlib.sha256(b"\1ValueError").hexdigest(),
                n,
            )
        else:
            check(
                r["outcome"] == "match"
                and set(r["events"]) == {"frame"}
                and all(hashed(r[k]) for k in ("response", "observation"))
                and r["response"] == r["expected_response"]
                and r["observation"] == r["worker_observation"],
                n,
            )
        output.append(
            dict(
                name=n,
                source=r["source"],
                default=orig["reason"],
                site_test=r["outcome"],
                frames=str(len(r.get("events", []))),
                request=r["request"],
                response=r["response"],
            )
        )
    check(Counter(r["frames"] for r in output) == {"1": 110, "2": 1, "0": 1}, "configured frames")
    return output


def enum_checks(proof):
    data = proof["enums"]
    raw = proof["methods"]["elephant"]
    check(
        len(data) == 38
        and Counter(k for v in data.values() for k in v["slots"].values())
        == {
            "Joint": 20,
            "Axis": 7,
            "JogMode": 4,
            "AO": 2,
            "DO": 2,
            "JogDirection": 2,
            "TaskMode": 2,
            "AI": 1,
            "DI": 1,
        },
        "enum slots",
    )
    for name, case in data.items():
        required = {"slots", "named", "invalid"}
        if name == "Phoenix/jog_stop":
            required.add("axis")
        if name == "Phoenix/set_mode":
            required.add("step")
        check(
            set(case) == required
            and name in raw
            and raw[name]["level"] in ("value", "transport")
            and case["slots"],
            name,
        )
        expected = {
            (p + "/" + k): error
            for p in case["slots"]
            for k, error in (("boolean", b"\1TypeError"), ("unknown", b"\1ValueError"))
        }
        check(set(expected) == set(case["invalid"]), name)
        for tag, outcome in expected.items():
            invalid = case["invalid"][tag]
            check(
                hashed(invalid["request"]) and invalid["response"] == hashlib.sha256(outcome).hexdigest(),
                (name, tag),
            )
        for variant in required - {"slots", "invalid"}:
            record = case[variant]
            check(
                set(record) == {"request", "response", "observation"} and all(map(hashed, record.values())),
                name,
            )
        check(
            case["named"]["request"] != raw[name]["request"]
            and all(case["named"][k] == raw[name][k] for k in ("response", "observation")),
            name,
        )
    for prefix, total in (("Phoenix/", 148), ("MapNavigation/", 35)):
        check(
            sum(n.startswith(prefix) and v["level"] in ("value", "transport") for n, v in raw.items())
            == total,
            prefix,
        )


def arity_checks(data, keys):
    check(set(data) == keys and len(data) == 5187, "arity catalog")
    check(
        all(
            set(r) == {"accepted", "rejected", "trace"}
            and hashed(r["trace"])
            and all(type(r[k]) is int and r[k] >= 0 for k in ("accepted", "rejected"))
            and r["accepted"] > 0
            for r in data.values()
        ),
        "arity cases",
    )
    check(
        sum(r["accepted"] for r in data.values()) == 17868
        and sum(r["rejected"] for r in data.values()) == 24689
        and sum(r["rejected"] == 0 for r in data.values()) == 7,
        "arity shapes",
    )


def arity_timing(data):
    check(len(data) == len({r["group"] for r in data}) == len({r["cpu"] for r in data}), "arity measurements")
    for r in data:
        pairs = r["pairs"]
        check(
            r["group"] in ("atom", "core")
            and type(r["cpu"]) is int
            and r["cpu"] >= 0
            and r["calls"] == 5172
            and len(pairs) == 8
            and all(len(v) == 2 and all(type(num) is int and num > 0 for num in v) for v in pairs),
            "arity CPU run",
        )
        check(r["ratio"] == statistics.median(a / c for a, c in pairs), "arity ratio")


STRETCH_CASES = {
    "packet_cases": (46, 97, "81e0b3567a9773f0aa04f3285137c85b697559b43c0ef617c19eafbf14c9ab98"),
    "status_cases": (12, 24, "cbfe5afd674b64143fa9aa74abecd780a1e7346aa4e8b51a415c67a70529654d"),
    "component_cases": (52, 103, "ee8a7e68f66685c689a71b9edfc80b986a643d8f17991420eaa183c7a697a28b"),
    "array_cases": (13, 26, "762ff3eaf6b5e26580765a5c35f010a2adbe3bc969bb259d4c22288f3b3cf4e5"),
}


def elephant_states(records):
    group = {n: r for n, r in records.items() if "state_cases" in r}
    check(
        len(group) == 31 and sum(len(r["state_cases"]) for r in group.values()) == 51, "Elephant state matrix"
    )
    for name, r in group.items():
        samples = r["state_cases"]
        check(r["level"] == ("transport" if samples[0]["events"] else "value"), name)
        for k in ("request", "response", "observation", "inputs", "events"):
            check(samples[0][k] == r[k], name)
        for case in samples:
            check(all(hashed(case[k]) for k in ("request", "response", "observation")), name)
            check(case["events"] or case["result"] is not None or case["prior"] != case["after"], name)
        check(len({content_hash(x) for x in samples}) == len(samples), name)
    check(
        content_hash(group) == "e44c0527d236ce9c13cffb7675c1757f4c15d2d9ebb38de569b7750b996a160e",
        "Elephant component receipts",
    )


def stretch_cases(records):
    seen = set()
    for key, (count, samples, pin) in STRETCH_CASES.items():
        group = {k: v for k, v in records.items() if key in v}
        check(len(group) == count and not (seen & group.keys()), key)
        seen.update(group)
        check(sum(len(row[key]) for row in group.values()) == samples, key)
        for name, row in group.items():
            raw = row[key]
            if isinstance(raw, dict):
                start = "expected" if ".rpc_" in name else "positional"
                cases = [raw[start]] + [v for k, v in raw.items() if k != start]
            else:
                cases = raw
            check(row["level"] == "body" and len({c["observation"] for c in cases}) == len(cases), name)
            for k in ("request", "response", "observation"):
                check(cases[0][k] == row[k] and all(hashed(c[k]) for c in cases), name)
            if key == "packet_cases" and ".pack_" in name:
                check(
                    raw["positional"]["capture"] == [0]
                    and raw["keyword"]["capture"] == ["s"]
                    and raw["positional"]["offset"] == 3
                    and raw["keyword"]["offset"] == 7,
                    name,
                )
            if key == "packet_cases" and ".rpc_" in name:
                check(
                    raw["unexpected"]["events"] == ["print"]
                    and raw["expected"]["opcode"] != raw["unexpected"]["opcode"],
                    name,
                )
            if key == "array_cases":
                check(
                    all(
                        hashlib.sha256(
                            json.dumps(c["expected"], sort_keys=True, allow_nan=False).encode()
                        ).hexdigest()
                        == c["observation"]
                        for c in cases
                    ),
                    name,
                )
        check(content_hash(group) == pin, key)


def stretch_timing(data, cores=None):
    evidence = data["checks"]
    check(
        content_hash(evidence) == "b707ba86e26f68ef7229e33c3c9170009e4eadda06759cb29c69d570f7813ce0",
        "Stretch exact wire, socket and deadline controls",
    )
    times = data["timings"]
    if cores is not None:
        check(set(times) == {"core", "atom"}, "missing hybrid core measurement")
    for kind, row in times.items():
        check(kind in ("core", "atom") and (cores is None or row["cpu"] in cores[kind]), "core selection")
        for metric, count in (("binder", 2732), ("request", 1072), ("float8", 400), ("bytes4096", 6)):
            t = row[metric]
            check(
                t["clock"] == "thread_time_ns"
                and t["calls_per_sample"] == count
                and len(t["pairs"]) == 15
                and all(
                    len(pair) == 2 and all(type(x) is int and x > 0 for x in pair) for pair in t["pairs"]
                ),
                metric,
            )
            med = [statistics.median(v) / count for v in zip(*t["pairs"])]
            check(t["median_ns"] == med and t["speedup"] == med[0] / med[1], metric)


def verify_release_hosts(hosts, baseline, pins, limits):
    vm = limits["vm"]
    verify_host(hosts, set(pins["carriers"]), vm["x86_64"], dict(pins, vm=vm))
    for arch, row in hosts.items():
        check(row["qemu"] == baseline[arch]["qemu"] and row["vm"] != baseline[arch]["vm"], arch)
        check(all(r.get("vm") == vm[arch] for r in row["lookups"]), "lookup VM identity")


def verify_release_memory(matrices, hosts, source, limits):
    check(
        set(limits["vm"]) == set(ARCHES) and all(limits["vm"][a] != hosts[a]["vm"] for a in ARCHES),
        "release VM identity",
    )
    verify_memory(matrices, {a: dict(hosts[a], vm=limits["vm"][a]) for a in ARCHES}, source)
    check(
        all(not c["reused"] for r in matrices.values() for c in r["cases"]),
        "release memory must be a fresh run",
    )


def method_cases(receipts):
    records = []
    for platform in ("elephant", "hello_robot"):
        for name, entry in sorted(receipts["methods"][platform].items()):
            for key in (*STRETCH_CASES, "state_cases"):
                if key not in entry:
                    continue
                samples = entry[key]
                for case, sample in samples.items() if isinstance(samples, dict) else enumerate(samples, 1):
                    records.append(
                        dict(
                            platform=platform,
                            name=name,
                            kind=key,
                            case=str(case),
                            source=entry["source"],
                            request=sample["request"],
                            response=sample["response"],
                            observation=sample["observation"],
                            sample_hash=content_hash(sample),
                            full_equivalence="UNVERIFIED",
                        )
                    )
    check(
        len({(r["platform"], r["name"]) for r in records}) == 154 and len(records) == 301, "new method cases"
    )
    return records


def performance_rows(release, measurements):
    result = []
    for kind in sorted(release["groups"]):
        for test, group, label, reference in [
            ("standard", release["groups"][kind], "main", "wasmtime"),
            ("extended", release["groups"][kind], "repeat", "wasmtime"),
            ("followup", measurements["recheck"][kind], "rows", "wasmtime"),
            ("paired", measurements["groups"][kind], "rows", "before"),
            ("paired-repeat", measurements["groups"][kind], "followup", "before"),
        ]:
            for row in sorted(group[label], key=lambda r: r["case"]):
                ns = row["median_ns"]
                if reference not in ns:
                    continue
                result.append(
                    dict(
                        group=kind,
                        cpu=str(group["cpu"]),
                        run=test,
                        case=row["case"],
                        reference=reference,
                        clock=row["clock"],
                        samples=str(len(row["ns"]["vm"])),
                        vm_ns=str(ns["vm"]),
                        reference_ns=str(ns[reference]),
                        ratio=format(ns["vm"] / ns[reference], ".6f"),
                        wasm=row["wasm"],
                    )
                )
    return result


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
    arity_checks(proof["arity"], keys)
    configured_clients(proof)
    enum_checks(proof)
    check(sum("fixture" in r for r in methods["hello_robot"].values()) == 163, "Stretch component cases")
    stretch_cases(methods["hello_robot"])
    elephant_states(methods["elephant"])
    transitions = {k: v for k, v in methods["hello_robot"].items() if "transition" in v}
    check(
        len(transitions) == 21
        and content_hash(transitions) == "1e477f37411c1054ab9fe0eb29428a60722a80febef130f8937bcc10dc0523f7",
        "Stretch event transitions",
    )
    check(sum("rejection" in r for r in methods["elephant"].values()) == 10, "Elephant refusals")
    check(set(proof["dispatch"]) == keys and len(keys) == 5187, "Elephant dispatch keys")
    check(
        all(
            set(r) == {"request", "response", "observation"} and all(map(hashed, r.values()))
            for r in proof["dispatch"].values()
        ),
        "dispatch receipts",
    )
    check(
        Counter(len(r["numerical"]) for r in methods["hello_robot"].values() if "numerical" in r)
        == {3: 62, 5: 4},
        "Stretch conversions",
    )
    check(
        Counter(r["rejection"]["type"] for r in methods["hello_robot"].values() if "rejection" in r)
        == {"NotImplementedError": 46, "DeprecationWarning": 8},
        "Stretch refusals",
    )
    check(
        Counter(
            r["isolated_control"]["outcome"]
            for r in methods["elephant"].values()
            if r["level"] == "vendor_error"
        )
        == {"match": 109, "unresolved": 1, "different implementation": 2},
        "pro630 controls",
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
                contract_preview=old["embedded_lookup"],
                embedded=str(r["level"] != "legacy"),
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
            "packet": 3127,
            "prior_fixture": 938,
            "transport": 1098,
            "dispatch": 445,
            "abi": 677,
            "signature": 179,
            "specification": 337,
            "inline": 319,
            "legacy": 260,
            "body": 627,
            "value": 259,
            "declaration": 117,
            "http": 113,
            "vendor_error": 112,
            "compiled": 101,
            "linked": 21,
            "abb_value": 18,
            "rtde": 11,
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


# These roots cover the case parameters, expected outcomes, every Wasm
# dependency, and the full platform registry at the audited revision.
MEMORY_CASES = {
    "software": (106, "aee496c255b30f5fd9733606a843e79943a976e4d15cd906d699e8e82683c1fb"),
    "arm-mte": (166, "ab3a84e4e4fc4aeaae52fa362c8dc7738ef05b48db2428b3fd703725873efffc"),
}


def content_hash(record):
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def verify_memory(matrices, hosts, source):
    expected = {f"{arch}-software" for arch in ARCHES} | {"aarch64-arm-mte"}
    check(set(matrices) == expected and hashed(source), "memory targets")
    for platform, r in matrices.items():
        arch, backend = platform.split("-", 1)
        check(
            r["runtime"] == hosts[arch]["vm"]
            and r["backend"] == backend
            and r["complete"] is True
            and r["source"] == source
            and not r.get("subset"),
            platform,
        )
        if arch in ARCHES[2:]:
            q = r["emulator"]
            check(
                q["binary"] == hosts[arch]["qemu"] and q["mode"] == "linux-user" and q["cpu"] == "max",
                platform,
            )
            if backend == "arm-mte":
                check(int(q["hwcap2"], 16) & (1 << 18), "QEMU MTE capability")
        else:
            check("emulator" not in r, platform)
        count, expected_hash = MEMORY_CASES[backend]
        cases = r["cases"]
        check(len(cases) == count * 2, platform)
        for mode in ENGINES:
            manifest = []
            for case in cases:
                if case["mode"] != mode:
                    continue
                check(
                    case["passed"] is True
                    and case["status"] == case["expect"]
                    and type(case["status"]) is int
                    and type(case["reused"]) is bool
                    and case["sha256"] == r["inputs"].get(case["file"]),
                    (platform, case["file"], mode),
                )
                manifest.append(
                    {
                        k: v
                        for k, v in case.items()
                        if k not in ("mode", "status", "passed", "sha256", "reused")
                    }
                )
            check(
                len(manifest) == count and content_hash([manifest, r["inputs"]]) == expected_hash,
                (platform, mode, "memory inputs"),
            )


def verify_limits(data):
    """Cross-check each host, trap class and engine without counting missing cases as passes."""
    check(set(data["vm"]) == set(ARCHES) and all(hashed(v) for v in data["vm"].values()), "limit VMs")
    check(len(set(data["vm"].values())) == 5 and data["qemu_aot"] == "debug", "VM identity")
    check(all(hashed(data.get(k)) for k in ("clang", "wrapper", "linker")), "limit compiler")
    check(set(data["dependencies"]) == set(ARCHES[2:]), "ARM runtime libraries")
    for files in data["dependencies"].values():
        check(
            len(files) == 4
            and set(files) >= {"libatomic.so.1", "libm.so.6", "libc.so.6"}
            and all(hashed(d) for d in files.values()),
            "ARM runtime hashes",
        )
    fixtures = {"robot_state": (0, 0)}
    for kind in ("source", "destination", "length", "empty", "wrap"):
        fixtures["state-wide-" + kind] = (121, 64)
    for width, op in itertools.product((32, 64), ("read", "write")):
        for prefix, suffix, status in [
            ("tag", "", 122),
            ("tag", "-bulk", 122),
            ("bounds", "-end", 121),
            ("bounds", "-empty", 121),
        ]:
            fixtures[f"state-{prefix}-{width}-{op}{suffix}"] = (status, width)
    expected = set(itertools.product(ARCHES, fixtures, TARGETS, ("c", "c++"), ENGINES, ("software",)))
    expected.update(
        itertools.product(("aarch64",), ("robot_state",), TARGETS, ("c", "c++"), ENGINES, ("arm-mte",))
    )
    artifacts = {}
    for row in data["rows"]:
        case, target, lang = row["case"]
        key = (row["host"], case, target, lang, row["mode"], row["backend"])
        check(key in expected, key)
        expected.remove(key)
        check((row["status"], row["width"]) == fixtures[case] and hashed(row["output"]), key)
        binary = row["sha256"]
        check(hashed(binary) and artifacts.setdefault((case, target, lang), binary) == binary, key)
    check(not expected and len(artifacts) == 132, "incomplete guest set")
    if "prior_bulk" in data:
        previous = data["prior_bulk"]
        check(len(previous) == 72, "prior compiler observations")
        expected = {
            k
            for k in artifacts
            if not k[0].startswith("state-wide-") and k[0].endswith(("-bulk", "-end", "-empty"))
        }
        for row in previous:
            key = tuple(row["case"])
            check(key in expected and row["sha256"] == artifacts[key] and hashed(row["log"]), key)
            expected.remove(key)
            status = fixtures[key[0]][0]
            if key[0].startswith("state-tag-32-"):
                check(row["aot"] == -6 and row["llvm_assertion"] is True, key)
            else:
                check(row["aot"] == status and row["llvm_assertion"] is False, key)
            check(row["int"] == status, key)
        check(not expected, "prior missing observations")


def verify_limit_repeat(first, second):
    verify_limits(first)
    verify_limits(second)

    def comparable(manifest):
        # Runtime logs can include host paths. Compare the input hashes,
        # validated diagnostic class, status, entry point and backend.
        out = {k: v for k, v in manifest.items() if not k.startswith("prior_")}
        out["rows"] = [{k: v for k, v in row.items() if k != "output"} for row in out["rows"]]
        return out

    check(comparable(first) == comparable(second), "changed boundary result or toolchain")


def verify_workspaces(data, inputs, hosts):
    check(
        data["vm"] == inputs["executables"]["vm"]
        and data["qemu_aot"] == "debug"
        and data["source"] == inputs["runtime"]["state_workspace_guest.c"]
        and hashed(data["compiler"])
        and data["qemu"] == {a: hosts[a]["qemu"] for a in ARCHES[2:]},
        "state inputs",
    )
    modes = [(a, "software") for a in ARCHES] + [("aarch64", "arm-mte")]
    expected = set(itertools.product(modes, TARGETS, ("c", "c++"), ENGINES))
    binaries = {}
    for r in data["rows"]:
        key = ((r["arch"], r["backend"]), r["target"], r["lang"], r["engine"])
        check(
            key in expected
            and type(r["status"]) is int
            and r["status"] == 0
            and hashed(r["wasm"])
            and r["wasm"] == binaries.setdefault(key[1:3], r["wasm"]),
            key,
        )
        expected.remove(key)
    check(not expected and len(set(binaries.values())) == 6, "state guest coverage")


def wire_comparisons():
    names = {
        f"wire{i}-{w}-shared{suffix}"
        for i in (0, 1)
        for w, adm in ((32, 7), (64, 16))
        for suffix in ("", "-byte", "-mte", f"-adm{adm}")
    }
    return names | {
        "atomic640-32-shared-adm7",
        "atomic640-32-shared",
        "atomic640-64-shared-adm16",
        "atomic640-64-shared",
    }


def verify_comparisons(data, prior, release):
    check(
        data["vm"] == release["vm"] and data["before"] == prior["vm"] and data["vm"] != data["before"],
        "VM pair",
    )
    check(
        data["wasmtime"] == release["wasmtime"]
        and set(data["groups"]) == set(data["recheck"]) == set(release["groups"]),
        "comparison groups",
    )
    cases = {
        "mixed1-32-shared",
        "rmw320-32-shared",
        "rmw320-64-shared",
        "rmw641-64-shared-byte",
        "atomic641-32-shared",
        "rmw321-64-shared-byte",
        "rmw640-32-shared-byte",
    }
    for kind, selected, pin in [
        ("groups", wire_comparisons(), "a267543604654ede017fec395705cdf7109b5061ddd1afd2ab143ad556b78907"),
        ("recheck", cases, "f39efc4f5b252e6f21d161f57e70e2030a2515c49ff5695a13f2bf10263ee8aa"),
    ]:
        direct = kind == "groups"
        engines = {"vm", "before" if direct else "wasmtime"}
        rounds, batches = (3, 11) if direct else (6, 17)
        for group, report in data[kind].items():
            cpu, rows = report["cpu"], report["rows"]
            check(
                type(cpu) is int and cpu >= 0 and (direct or cpu == release["groups"][group]["cpu"]),
                "wrong pinned CPU",
            )
            check(len(rows) == len(selected) and {r["case"] for r in rows} == selected, "case list")
            check(content_hash({r["case"]: r["wasm"] for r in rows}) == pin, "comparison guest bytes")
            if direct:
                slow = {
                    r["case"]: r["wasm"]
                    for r in rows
                    if r["case"].startswith("wire") and r["median_ns"]["vm"] > r["median_ns"]["before"]
                }
                repeated = report.get("followup", [])
                check(
                    len(repeated) == len(slow) and {r["case"]: r["wasm"] for r in repeated} == slow,
                    "missing slower wire repeat",
                )
                check(all(r not in rows for r in repeated), "reused wire timings")
                rows = [*rows, *repeated]
            for row in rows:
                name = row["case"]
                wire = name.startswith("wire")
                count = 16000 if wire else (4096 * 1024 if name.startswith("mixed") else 4096 * 128)
                check(
                    row["rounds"] == rounds
                    and row["ops"] == count
                    and row["frame_bytes"] == (24 if wire else 0)
                    and row["clock"] == ("thread" if direct else "monotonic"),
                    name,
                )
                check(set(row["ns"]) == set(row["median_ns"]) == engines, name)
                for engine, values in row["ns"].items():
                    check(
                        len(values) == rounds * batches * 2
                        and all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in values)
                        and round(statistics.median(values), 4) == row["median_ns"][engine],
                        name,
                    )


def verify_benchmarks(root, pins):
    baseline = load(root / "memory-benchmark.json.gz")
    verify_kernels(baseline, pins["vm"]["x86_64"])
    if "release_vm" not in pins:
        return
    release = load(root / "release-benchmark.json.gz")
    verify_kernels(release, pins["release_vm"]["x86_64"])
    check(set(baseline["groups"]) == set(release["groups"]), "benchmark CPU set")
    for kind, g in release["groups"].items():
        for run in ("main", "repeat"):
            check(
                {r["case"]: r["wasm"] for r in g[run]}
                == {r["case"]: r["wasm"] for r in baseline["groups"][kind][run]},
                "baseline guest change",
            )
    verify_comparisons(load(root / "memory-comparison.json.gz"), baseline, release)


def verify_kernels(data, vm):
    check(
        data["vm"] == vm and hashed(data["wasmtime"]) and data["version"].startswith("wasmtime "),
        "memory engines",
    )
    groups = data["groups"]
    check(
        set(groups) in ({"core", "atom"}, {"host"})
        and len({v["cpu"] for v in groups.values()}) == len(groups),
        "bench CPU groups",
    )
    cases = {}
    for width in ("32", "64"):
        for shared in ("", "-shared"):
            for suffix in ("", "-byte", "-mte", "-adm7" if width == "32" else "-adm16"):
                for idx in ("0", "1"):
                    for op in ("kernel", "mixed", "wire", "atomic32", "atomic64", "rmw32", "rmw64"):
                        if op == "mixed" and idx == "0" or op.startswith(("atomic", "rmw")) and not shared:
                            continue
                        label = op + idx + "-" + width + shared + suffix
                        cases[label] = (op == "wire", suffix in ("", "-byte") and op != "wire")
    check(len(cases) == 144, "kernel definitions")
    hashes = {}
    for group, details in groups.items():
        for kind in ("main", "repeat"):
            rows = details[kind]
            expected = (
                set(cases)
                if kind == "main"
                else {
                    "rmw640-32-shared-byte",
                    "rmw321-64-shared-byte",
                    "atomic640-32-shared-adm7",
                    "atomic640-32-shared",
                }
            )
            check(len(rows) == len(expected) and {r["case"] for r in rows} == expected, (group, kind))
            rounds, batches = (2, 9) if kind == "main" else (6, 17)
            for r in rows:
                name = r["case"]
                wire, cross = cases[name]
                if kind == "repeat" and name.startswith("atomic"):
                    cross = False
                thread = wire or (kind == "repeat" and not cross)
                engines = {"vm", "wasmtime"} if cross else {"vm"}
                count = 16000 if wire else 4096 * (128 if name.startswith(("atomic", "rmw")) else 1024)
                key = (kind, name)
                check(
                    hashed(r["wasm"])
                    and r["wasm"] == hashes.setdefault(key, r["wasm"])
                    and r["clock"] == ("thread" if thread else "monotonic")
                    and r["ops"] == count
                    and r["frame_bytes"] == (24 if wire else 0)
                    and r["rounds"] == rounds
                    and set(r["ns"]) == set(r["median_ns"]) == engines,
                    key,
                )
                for k, values in r["ns"].items():
                    check(
                        len(values) == rounds * batches * 2
                        and all(math.isfinite(x) and x > 0 for x in values)
                        and round(statistics.median(values), 4) == r["median_ns"][k],
                        (key, k),
                    )


def verify_replay(original, replayed):
    check(set(original) == set(replayed), "incomplete checkpoint replay")
    for target, manifest in original.items():
        expected = dict(manifest, cases=[dict(case, reused=True) for case in manifest["cases"]])
        check(
            all(case["reused"] is False for case in manifest["cases"])
            and content_hash(expected) == content_hash(replayed[target]),
            (target, "changed memory result"),
        )


def selected_case(target, file):
    software = {"limits-0-0-0", "workers-32-12-1-1-1"}
    arm = {"arm-0-1-32-7-input", "arm-0-1-64-7-input"}
    wanted = {
        "workers-64-16-1-1-0",
        "workers-64-4-1-0-1",
        "atomic-64-store-bounds",
        "atomic-32-load-unaligned",
    } | (arm if target == "aarch64-arm-mte" else software)
    native = target in ("x86_64-software", "i686-software")
    return native or file.removesuffix(".wasm") in wanted


def verify_selected(original, trials):
    """A targeted rerun cannot silently substitute a previous cached status."""
    check(set(original) == set(trials), "selected host set")
    total = 0
    for target, record in trials.items():
        cases = [dict(r, reused=not selected_case(target, r["file"])) for r in original[target]["cases"]]
        check(
            content_hash(record) == content_hash(dict(original[target], cases=cases)),
            (target, "selected rerun"),
        )
        total += sum(not r["reused"] for r in cases)
    check(total == 472, "fresh memory cases")


def verify_resume(data, matrices):
    full = matrices["x86_64-software"]
    stripped = [{k: v for k, v in case.items() if k != "reused"} for case in full["cases"]]
    check(
        data
        == dict(
            reference=content_hash(dict(full, cases=stripped)),
            unchanged=[],
            recovered=[[f"limits-0-0-{i}.wasm", "int"] for i in (0, 8, 16)],
        ),
        "invalidated checkpoints",
    )


def verify_paired(data, simulation):
    expected = simulation["trajectories"]
    check(len(data) == len(expected) == 74, "paired trajectories")
    for r, item in zip(data, expected):
        pairs = r["pairs"]
        check(
            r["model"] == item["model"]
            and r["profile"] == item["profile"]
            and r["cpu"] == simulation["cpu"]
            and hashed(r["packet"])
            and r["steps"] == 400
            and len(pairs) == 8
            and all(len(pair) == 2 and all(type(v) is int and v > 0 for v in pair) for pair in pairs)
            and r["ratio"] == statistics.median(b / a for a, b in pairs),
            "paired step timing",
        )


def verify_simulation(data):
    # Frozen pre-optimization reference from the same MuJoCo build and asset trees.
    runs = data["trajectories"]
    check(
        len(runs) == 74
        and content_hash(runs) == "ef7cdd50ba9bfdf2f3636e47d9eba00e02bd1382ed37dc83b1d53e1a99a9ef61",
        "changed model, trajectory or provenance",
    )
    check(
        content_hash(data["tests"]) == "6b81feafcedc2e86626b238e197e262ecfb174bbba756e885042646d4bd621a0",
        "state checks",
    )
    check(
        content_hash(data["digit"]) == "c8217d4b41b770a89eca33f23f387bd3d48fecb683181f04458b6b1ac7430921",
        "Digit reference packets",
    )
    check(type(data["cpu"]) is int and data["cpu"] >= 0, "simulation CPU")
    for kind in ("timing", "baseline"):
        if kind == "baseline" and kind not in data:
            continue
        times = data[kind]
        check(len(times) == len(runs), "simulation timing coverage")
        for r, t in zip(runs, times):
            check(
                all(
                    t[k] == r.get(k)
                    for k in ("profile", "source", "model", "engine", "revision", "steps", "joints")
                )
                and t["rounds"] == 4
                and t["bytes"] > 0,
                r["profile"],
            )
            for key in ("step", "step_sdk"):
                samples = t["runs_ns"][key]
                check(
                    len(samples) == 4
                    and all(math.isfinite(v) and v > 0 for v in samples)
                    and statistics.median(samples) == t[key + "_ns"],
                    (kind, key),
                )
            check(t["ratio"] == t["step_sdk_ns"] / t["step_ns"], "simulation ratio")
    rows = data["motion"]
    groups = {r["group"] for r in rows}
    check(groups in ({"core", "atom"}, {"host"}), "motion CPU classes")
    profiles = ("mj-bd-atlas", "mj-bd-stretch", "mj-agility-digit-v3", "mj-unitree-g1")
    check(
        Counter((r["group"], r["profile"]) for r in rows) == Counter(itertools.product(groups, profiles)),
        "motion profiles",
    )
    for group in groups:
        check(len({r["cpu"] for r in rows if r["group"] == group}) == 1, group)
    check(len({r["cpu"] for r in rows}) == len(groups), "motion CPUs")
    for r in rows:
        pairs = r["pairs"]
        check(
            len(pairs) == 8
            and r["iterations"] == 3000
            and all(type(v) is int and v > 0 for pair in pairs for v in pair)
            and r["speedup"] == statistics.median(a / b for a, b in pairs),
            "packing time",
        )


def verify_profiles(generic, profiles, inputs, languages):
    vm = inputs["executables"]["vm"]["x86_64"]
    rows = generic["rows"]
    check(
        generic["vm"] == profiles["vm"] == vm
        and not profiles["failed"]
        and profiles["contract"] == inputs["sdk"]["src/platform/platform_contracts.json"],
        "generic and profiles inputs",
    )
    check(
        len(rows) == len(languages) == 32 and {r["language"] for r in rows} == languages, "generic languages"
    )
    direct = {"c", "c++", "objc", "objcpp", "go", "rust", "zig", "as", "wat"}
    for r in rows:
        is_guest = r["language"] in direct
        values = ["success", "guest rejected"] if is_guest else [2, 13]
        check(
            r["route"] == ("wasm" if is_guest else "carrier")
            and hashed(r["guest"])
            and r["runs"] == dict.fromkeys(ENGINES, values),
            r["language"],
        )
    check(len({r["guest"] for r in rows if r["route"] == "carrier"}) == 1, "generic relay")
    expected = []
    initial = {}

    def verify_measurement(row):
        p = row["platform"]
        check(
            row["runs"] == {"int": 0, "aot": 0}
            and hashed(row["sha256"])
            and row["source"] == inputs["sdk"][f"include/u2rosv2/platform/{p}/wat/robot.wat"]
            and row["values"] == dict.fromkeys(ENGINES, row["expected"])
            and set(row["elapsed_ns"]) == set(ENGINES)
            and all(type(t) is int and t > 0 for t in row["elapsed_ns"].values()),
            p,
        )

    for r in sorted(profiles["rows"], key=lambda r: r["platform"]):
        verify_measurement(r)
        p = r["platform"]
        check(initial.setdefault(p, r)["sha256"] == r["sha256"], p)
        expected.append([p, r["profile"], r["expected"]])
    check(
        len(profiles["controls"]) == len(initial) == 36
        and {r["platform"] for r in profiles["controls"]} == set(initial),
        "complete module coverage",
    )
    for control in profiles["controls"]:
        verify_measurement(control)
        first = initial[control["platform"]]
        check(
            first["sha256"] != control["sha256"]
            and all(control[k] == first[k] for k in ("profile", "expected", "values")),
            "full SDK control",
        )
    check(
        len(expected) == 785
        and content_hash(expected) == "0ea30685b2c072a494e9c67de36b637abbd88cbac7931cd140b6bc888ed93feb",
        "profile corpus",
    )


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
    fresh = load(root / "stretch-perf.json")
    stretch_timing(fresh, load(root / "core-timing.json") if (root / "core-timing.json").exists() else None)
    timing(load(root / "timing.json"))
    arity_timing(load(root / "arity-timing.json"))
    if (root / "repeat.json").is_file():
        replica = load(root / "repeat.json")
        stretch_timing(replica["stretch"], replica.get("pinned"))
        check(replica["stretch"]["checks"] == fresh["checks"], "Stretch replay")
        timing(replica["timing"])
        arity_timing(replica["arity"])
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


def lookup_timing(data):
    check(
        data["iterations"] == [1, 128]
        and data["names"] == 8807
        and data["hits"] == 8547
        and data["clock"] == "CLOCK_THREAD_CPUTIME_ID"
        and data["compiler"]
        and hashed(data["binary"]),
        "benchmark configuration",
    )
    groups = set()
    for trial in data["trials"]:
        group = trial["group"]
        pairs = trial["pairs"]
        check(
            group in ("core", "atom") and group not in groups and len(pairs) == 8 and trial["cpu"] >= 0,
            "benchmark samples",
        )
        groups.add(group)
        check(
            all(len(pair) == 2 and all(type(x) is int and x > 0 for x in pair) for pair in pairs),
            "benchmark duration",
        )
        old = statistics.median(a / data["names"] for a, b in pairs)
        new = statistics.median(b / data["names"] / 128 for a, b in pairs)
        ratio = statistics.median(128 * a / b for a, b in pairs)
        print(
            f"{group} CPU {trial['cpu']}, C lookup {old:.2f} -> {new:.2f} ns, median paired ratio {ratio:.2f}x"
        )


def compare_languages(a, b):
    # Paths, timestamps and generated assembly IDs can affect binary hashes.
    fields = ("platform", "language", "bindings", "methods", "names", "cross_model", "engines")
    check(
        len(a) == len(b) and all(all(r.get(k) == s.get(k) for k in fields) for r, s in zip(a, b)),
        "language rerun differs",
    )


def verify_languages(samples, rows, extra, base):
    check(
        sha(base) == "8671a2ceeae573c11e5f0f20aa8fae968042ecfd281ef3460ae4c93d0c0c1053", "reference methods"
    )
    expected = {}
    with base.open() as f:
        for r in csv.DictReader(f):
            expected.setdefault((r["platform"], r["language"]), set()).add(r["method"])
    counts = Counter(r["platform"] for r in rows)
    counts["abb"] += sum(r["name"].startswith("RWSClient::") for r in extra)
    check(sum(counts.values()) == 8807 and sum(r["embedded"] == "True" for r in rows) == 8509, "label totals")
    check(
        len(samples) == len(expected) == 1152
        and len(counts) == 36
        and len({lang for p, lang in expected}) == 32,
        "language matrix",
    )
    seen = set()
    for row in samples:
        p, t = key = row["platform"], row["language"]
        check(key in expected and key not in seen and row["names"] == counts[p], key)
        seen.add(key)
        check(len(row["methods"]) == 4 and set(row["methods"]) == expected[key], key)
        check(row["bindings"] and all(hashed(h) for h in row["bindings"].values()), key)
        check(any(path.startswith(t + "/") for path in row["bindings"]), key)
        kind = (
            "guest"
            if t in {"wat", "as", "rust", "go", "zig"}
            else "capture"
            if t in {"lua", "ruby", "php", "cl", "perl", "r", "tcl", "js", "typescript"}
            else None
            if t == "py"
            else "binary"
        )
        check({k for k in ("guest", "capture", "binary") if k in row} == ({kind} if kind else set()), key)
        if kind:
            check(hashed(row[kind]), key)
        if t == "wat":
            check(row["engines"] == ["int", "aot"], key)
        check(row.get("cross_model", 0) == (45195 if key == ("elephant", "wat") else 0), key)
    check(seen == set(expected) and sum(r["names"] for r in samples) == 281824, "all language lookups")


def retry_fields(original, receipts):
    """Retain initial rows and accept matching AOT receipts solely for Go timeouts."""
    combined = []
    used = set()
    for row in original["rows"]:
        if row["passed"] is True:
            combined.append(row)
            continue
        name = row["platform"]
        check(
            row["language"] == "go"
            and row.get("engines") == ["int"]
            and row.get("lossless") is True
            and row["passed"] is False,
            (name, "not a Go AOT retry"),
        )
        check(name in receipts and name not in used, (name, "missing retry"))
        used.add(name)
        r = receipts[name]
        check(
            r.get("guest") == row["guest"]
            and r.get("vm") == original["vm"]
            and r.get("exit_code") == 0
            and type(r.get("exit_code")) is int
            and hashed(r.get("failure"))
            and hashed(r.get("command"))
            and type(r.get("elapsed_ns")) is int
            and r["elapsed_ns"] > 0,
            (name, "invalid retry"),
        )
        combined.append(dict(row, passed=True, engines=["int", "aot"]))
    check(used == set(receipts) and used, "unexpected retries")
    return dict(original, rows=combined)


def verify_fields(payload, csv_path, vm, contracts):
    if "typed_initial" in payload or "go_retries" in payload:
        check("typed_initial" in payload and "go_retries" in payload, "retry metadata")
        check(
            retry_fields(payload["typed_initial"], payload["go_retries"]) == payload["typed"], "retry merge"
        )
    check(
        sha(csv_path) == "80dafd2e13a1016c8ccf3cb8d6a5cab8a50862f97549043801d2223075174458", "baseline fields"
    )
    with csv_path.open() as f:
        initial = list(csv.DictReader(f))
    baseline = {(r["platform"], r["field"]): r for r in initial}
    check(len(initial) == len(baseline) == 262, "unique field names")
    reference = payload["reference"]
    check(not reference["failed"] and reference["contracts"] == contracts, "reference contract")
    indexes = {r["platform"]: r for r in reference["rows"]}
    check(len(indexes) == len(reference["rows"]) == 36, "reference platforms")
    check(sum(len(r["sdk_fields"]) for r in indexes.values()) == 111, "observation readers")
    for name in ("typed", "projected", "field_matrix"):
        check(
            payload[name]["reference"] == "8985541aa9b99d1635258c8aaad861a7f5749d7c6889f344981224e94af5b66d"
            and payload[name]["vm"] == vm,
            name,
        )
    byte_keys = set("py c_int c_aot c++_int c++_aot lua ruby php perl cl r tcl js typescript".split())
    byte_rows = payload["field_matrix"]["rows"]
    check(len(byte_rows) == 36 and {r["platform"] for r in byte_rows} == indexes.keys(), "byte matrix")
    for r in byte_rows:
        p = r["platform"]
        src = indexes[p]
        check(
            len(src["fields"]) == len(r["fields"]) == src["preserved"]
            and r["preserved"] == dict.fromkeys(byte_keys, src["preserved"]),
            p,
        )
        for case, obs in zip(src["fields"], r["fields"]):
            key = p, case["field"]
            check(key in baseline and case["field"] == obs["field"], key)
            orig = baseline.pop(key)
            h = orig["input_sha256"]
            check(
                orig["topic"] == src["topic"]
                and orig["output_sha256"] == case["input"] == case["output"] == obs["input"] == h
                and obs["outputs"] == dict.fromkeys(byte_keys, h),
                key,
            )
    check(not baseline, "fields missing")
    for name, langs in (
        ("typed", "as rust go zig java kotlin csharp fsharp visual-basic nim d odin"),
        ("projected", "ada swift pascal wat fortran moonbit objc objcpp"),
    ):
        samples = payload[name]["rows"]
        expected = set(itertools.product(indexes, langs.split()))
        check(len(samples) == len(expected) == len({(r["platform"], r["language"]) for r in samples}), name)
        for r in samples:
            p, t = r["platform"], r["language"]
            check((p, t) in expected and r["passed"] is True and r["lossless"] is True, (p, t))
            src = indexes[p]
            check(
                r["cases"] == 1 + len(src["fields"]) + len(src["extra_frames"])
                and r["edits"] == len(src["sdk_fields"]),
                (p, t),
            )
            if t in ("wat", "go", "as", "rust", "zig"):
                check(hashed(r["guest"]) and r["engines"] == ["int", "aot"], (p, t))


def coverage(rows, additional):
    by_platform = {}
    for r in rows:
        p = r["platform"]
        counts = by_platform.setdefault(p, Counter())
        counts["catalog"] += 1
        old = r["contract_preview"] == "True"
        enabled = r["embedded"] == "True"
        counts["old_preview"] += int(old)
        counts["recovered"] += int(enabled and not old)
        counts["newly_rejected"] += int(not enabled and old)
        counts["rejected"] += int(not enabled)
        counts["accepted"] += int(enabled)
    for row in additional:
        if row["name"].startswith("RWSClient::"):
            by_platform["abb"]["supplement"] += 1
            by_platform["abb"]["accepted"] += 1
    keys = "catalog old_preview recovered newly_rejected rejected supplement accepted".split()
    return [dict(platform=p, **{k: str(c[k]) for k in keys}) for p, c in sorted(by_platform.items())]


def limitations(receipts):
    rows = []
    for p, items in sorted(receipts["methods"].items()):
        for n, r in sorted(items.items()):
            if r["level"] == "vendor_error":
                ctrl = r["isolated_control"]
                reason = r["reason"]
                comparison = ctrl["outcome"] + (" " + ctrl["error"] if "error" in ctrl else "")
            elif "rejection" in r:
                reason = r["reason"]
                comparison = "matching rejection"
            else:
                continue
            rows.append(
                dict(platform=p, name=n, reason=reason, offline_control=comparison, source=r["source"])
            )
    return rows


# These fingerprints cover the *complete* normalized, deterministic comparisons,
# including the exact excluded names, request bytes, status codes and timeouts.
# They must be reviewed when either vendor package or test fixture changes.
LAYER_PINS = {
    "objects": "a547ccb8879c510760e8cd9bade1082d7997c43c3e3b03e6fd12b4644e70e219",
    "layer-checks": "685f6b73005dc93746ebaada87bbf029a3c503b5d0c9821529c0ee05012b0c68",
    "doosan": "80496d274f571b84bb95f55ceb3f372cbf48ffbb9a379e62473a496d4bf43b17",
    "kinova": "b60a19f0e3d8b3bd3782126a41e4b0c0d36b050401eba238a53745f5f27c00e9",
}
PACKET_LIST = "ethcomm.Ethernet_Communication_SendPacketList"
UNSTABLE = {
    PACKET_LIST: ("packet_status_variable", 8796),
    "c/_connect_rt_control": ("connection_variable", 1),
    "ethcomm.Ethernet_Communication_BroadcastSendPacket": ("packet_variable", 2944),
    "usbcomm.SendPacket": ("packet_variable", 4396),
}


def verify_layer_run(run):
    check(set(run) == set(LAYER_PINS), "layer artifacts")
    for name, pin in LAYER_PINS.items():
        stable = {k: v for k, v in run[name].items() if k not in UNSTABLE}
        check(content_hash(stable) == pin, (name, "vendor fixture or result changed"))
        if name in ("objects", "layer-checks"):
            check(stable == run[name], name)
    check(len(run["doosan"]) == 369 and len(run["kinova"]) == 308, "layer sizes")
    for key, (status, n) in UNSTABLE.items():
        platform = "doosan" if key.startswith("c/") else "kinova"
        check(key in run[platform], key)
        pair = run[platform][key]
        if platform == "doosan":
            check(pair.get("target") == key[2:] and pair.get("kind") == "scalar", key)
        for side in ("native", "wrapped"):
            entry = pair.get(side, {})
            if status == "connection_variable" and entry == {"error": "process", "status": -14}:
                continue
            check(entry.get("size") == n and hashed(entry.get("sha")), (key, side))
            if platform == "doosan":
                check(entry.get("hex") == "00" and entry["sha"] == hashlib.sha256(bytes(1)).hexdigest(), key)
            else:
                check(entry.get("setup") == (1 if key.startswith("eth") else None), key)
            if key == PACKET_LIST:
                check(entry.get("code") in (1, 2003, 2004, 2005), (key, side))
                if side == "wrapped":
                    check(
                        entry.get("request")
                        == "64ad36eb9fd12139581f2a33a44b0d12955e9aed75217b952082c22793bd8373",
                        key,
                    )
            if side == "wrapped":
                check(hashed(entry.get("request")) and hashed(entry.get("response")), (key, side))


def layer_outcome(name, pair):
    if name in UNSTABLE:
        return UNSTABLE[name][0]
    if "excluded" in pair:
        return {
            "firmware": "firmware_skipped",
            "requires device": "device_required",
            "missing": "symbol_missing",
        }[pair["excluded"]]
    direct, sdk = pair["native"], pair["wrapped"]
    if "error" in direct or "error" in sdk:
        check(direct == sdk == {"error": "process", "status": -14}, (name, "unexpected exit"))
        return "timed_out"
    check(direct == {k: v for k, v in sdk.items() if k not in ("request", "response")}, name)
    check(hashed(direct["sha"]) and hashed(sdk["request"]) and hashed(sdk["response"]), name)
    if name == "c/_MultiJog":
        check(pair["target"] == "_multi_jog", name)
        return "alias"
    if name.startswith("c/"):
        check(pair["target"] == name[2:], name)
    return "same_reply"


def layer_tables(runs, rows):
    check(len(runs) >= 2, "at least two vendor comparisons required")
    for run in runs:
        verify_layer_run(run)
    first = runs[0]
    expected = {(r["platform"], r["name"]): r["target"] for r in rows if r["level"] == "abi"}
    check(set(expected) == {(p, n) for p in ("doosan", "kinova") for n in first[p]}, "ABI method set")
    layers = []
    progress = []
    for r in rows:
        group = r["group"]
        if group == "prior_fixture":
            continue
        p, name = r["platform"], r["name"]
        detail = r["level"]
        if (p, name) in expected:
            a = first[p][name]
            target = a.get("target", name.split(".")[-1])
            check(target == expected[p, name] and group == "boundary_only", (p, name))
            detail = layer_outcome(name, a)
            for sample in runs[1:]:
                b = sample[p][name]
                check(detail == layer_outcome(name, b), (p, name))
                check(name in UNSTABLE or a == b, (name, "unstable reply"))
            if detail == "same_reply":
                group = "offline_pair"

            def result(pair, side):
                val = pair.get(side, {})
                if "error" in val:
                    return "exit=" + str(val["status"])
                if "code" in val:
                    return "code=" + str(val["code"])
                if "hex" in val:
                    return "hex=" + val["hex"]
                return val.get("sha", "")

            layers.append(
                dict(
                    platform=p,
                    name=name,
                    target=target,
                    result=detail,
                    kind=a.get("kind", "int" if "code" in a.get("native", {}) else ""),
                    **{
                        f"{side}_{number}": result(sample[p][name], side)
                        for number, sample in enumerate(runs, 1)
                        for side in ("native", "wrapped")
                    },
                    full_equivalence="UNVERIFIED",
                )
            )
        progress.append(
            dict(
                platform=p,
                name=name,
                group=group,
                detail=detail,
                target=r["target"],
                reason=r["reason"],
                source=r["source"],
                full_equivalence="UNVERIFIED",
            )
        )
    check(len(progress) == 7831 and len(layers) == 677, "inventory coverage")
    check(
        Counter(r["platform"] for r in layers if r["result"] == "same_reply")
        == {"doosan": 319, "kinova": 246},
        "exact comparisons",
    )
    remaining = [r for r in progress if r["group"] not in ("offline_pair", "vendor_code")]
    check(len(remaining) == 1673, "remaining count")
    return {"vendor-libraries.csv": layers, "progress.csv": progress, "remaining.csv": remaining}


def verify_driver_bench(trials):
    check(len(trials) >= 2, "two driver measurements required")
    expected = {
        "usbcommand.GetAPIVersion": 4000,
        "c/_get_robot_state": 4000,
        "c/_movej": 1500,
        "c/_movesj": 180,
    }
    for trial in trials:
        check(len(trial) == 2 and {t["group"] for t in trial} == {"core", "atom"}, "CPU groups")
        check(len({t["cpu"] for t in trial}) == 2, "distinct CPUs")
        for item in trial:
            cases = item["results"]
            check({n: r["n"] for n, r in cases.items()} == expected, "driver benchmark methods")
            check(
                content_hash({n: r["digest"] for n, r in cases.items()})
                == "eb23ba864cd818d83e9e49e49bae0638974ebcc86d809737e3ac8e9e2a525a41",
                "driver traces",
            )
            for name, r in cases.items():
                a, b = r["before_ns"], r["after_ns"]
                check(len(a) == len(b) == 10 and all(type(t) is int and t > 0 for t in a + b), name)
                check(statistics.median(a) / statistics.median(b) == r["speedup"], name)
    check(len({content_hash(t) for t in trials}) == len(trials), "duplicated timing trial")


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
    tables = layer_tables(load(root / "vendor-runs.json.gz"), rows)
    tables["method-cases.csv"] = method_cases(receipts)
    if "release_vm" in inputs["executables"]:
        tables["performance.csv"] = performance_rows(
            load(root / "release-benchmark.json.gz"), load(root / "memory-comparison.json.gz")
        )
    for file, expected_rows in tables.items():
        with (root / file).open() as stream:
            check(list(csv.DictReader(stream)) == expected_rows, file)
    verify_driver_bench(load(root / "driver-bench.json"))
    print(
        "677 vendor labels, 565 repeatable exact-symbol offline replies, 1673 pending in the 7831 inventory."
    )
    with (root / "abb-extra.csv").open() as f:
        check(list(csv.DictReader(f)) == supplemental(receipts["extra"]), "ABB supplement")
    with (root / "names.csv").open() as f:
        check(list(csv.DictReader(f)) == rows, "name evidence")
    with (root / "platforms.csv").open() as f:
        check(list(csv.DictReader(f)) == aggregate(rows), "platform totals")
    with (root / "coverage.csv").open() as f:
        check(list(csv.DictReader(f)) == coverage(rows, supplemental(receipts["extra"])), "lookup coverage")
    verify_constructor(receipts, load(root / "factory.json"))
    with (root / "configured.csv").open() as stream:
        check(list(csv.DictReader(stream)) == configured_clients(receipts), "configured clients")
    with (root / "limitations.csv").open() as f:
        check(list(csv.DictReader(f)) == limitations(receipts), "vendor limitations")
    dataset = load(root / "languages.json.gz")
    verify_languages(dataset, rows, supplemental(receipts["extra"]), base.with_name("methods.csv"))
    if (root / "languages-repeat.json.gz").exists():
        second = load(root / "languages-repeat.json.gz")
        verify_languages(second, rows, supplemental(receipts["extra"]), base.with_name("methods.csv"))
        compare_languages(dataset, second)
    verify_fields(
        load(root / "field-receipts.json.gz"),
        base.with_name("fields.csv"),
        receipts["regression"]["vm"],
        receipts["regression"]["contracts"],
    )
    matrices = load(root / "memory.json.gz")
    measurements = load(root / "simulation.json.gz")
    verify_simulation(measurements)
    verify_paired(load(root / "paired.json.gz"), measurements)
    if (root / "simulation-repeat.json.gz").exists():
        repeat = load(root / "simulation-repeat.json.gz")
        verify_simulation(repeat)
        check(
            measurements.get("baseline") == repeat.get("baseline") and measurements["cpu"] == repeat["cpu"],
            "simulation repeat",
        )
    verify_workspaces(load(root / "state-workspaces.json"), inputs, load(root / "hosts.json"))
    check(
        ("release_vm" in inputs["executables"]) == (root / "state-limits.json.gz").is_file(), "release inputs"
    )
    if (root / "state-limits.json.gz").is_file():
        limits = load(root / "state-limits.json.gz")
        verify_limits(limits)
        check(limits["vm"] == inputs["executables"]["release_vm"], "wrong release")
        if (root / "state-limits-repeat.json.gz").exists():
            verify_limit_repeat(limits, load(root / "state-limits-repeat.json.gz"))
        if "prior_bulk" in limits:
            check(limits["prior_vm"] == inputs["executables"]["vm"]["x86_64"], "original VM digest")
        verify_release_memory(
            load(root / "release-memory.json.gz"),
            load(root / "hosts.json"),
            inputs["runtime"]["run_ros_memory_types.py"],
            limits,
        )
        verify_release_hosts(
            load(root / "release-hosts.json.gz"), load(root / "hosts.json"), inputs["executables"], limits
        )
        print("Second VM build: 1392 fresh memory checks, 1260 expected faults and 72 workspace successes.")
        print("Same release on all five hosts: 360 carriers, 30 lookups and 30 negative controls.")
    verify_benchmarks(root, inputs["executables"])
    if (root / "memory-replay.json.gz").exists():
        verify_replay(matrices, load(root / "memory-replay.json.gz"))
    if (root / "memory-selected.json.gz").is_file():
        verify_selected(matrices, load(root / "memory-selected.json.gz"))
        print("472 memory cases rerun separately, including 48 emulated cases.")
    verify_resume(load(root / "resume.json"), matrices)
    verify_memory(matrices, load(root / "hosts.json"), inputs["runtime"]["run_ros_memory_types.py"])
    verify_profiles(
        load(root / "generic.json"), load(root / "profiles.json.gz"), inputs, {r["language"] for r in dataset}
    )
    lookup_timing(load(root / "lookup-timing.json"))
    timings(root)
    verify_host(
        load(root / "hosts.json"),
        {r["platform"] for r in rows},
        receipts["regression"]["vm"],
        inputs["executables"],
    )
    print("Verified", len(rows), "labels,", dict(Counter(r["group"] for r in rows)))
    print("32 languages x 36 platforms, 281824 lookup results and 4608 SDK domain method checks.")
    print("262 fields x 32 languages verified.")
    print(
        "1392 memory checks, checkpoint replay, 128 generic runs, 785 profiles x 2 engines, 74 trajectories x 1000 steps."
    )
    print("72 C/C++ state runs with memory 0 and five secondary workspaces.")
    print("360 carrier runs, 30 lookup runs and 30 trap controls. Archive checks only.")


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent)
