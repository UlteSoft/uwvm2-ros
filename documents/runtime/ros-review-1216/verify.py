"""Offline review of the archived evidence. Uses the Python standard library only."""

from collections import Counter
import csv
import gzip
import hashlib
from itertools import product
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARCH = ("x86_64", "i686", "aarch64", "armhf", "arm")
ENGINES = ("int", "aot")


def check(condition, label):
    if not condition:
        raise ValueError(label)


def raw(name):
    data = (ROOT / name).read_bytes()
    return gzip.decompress(data) if name.endswith(".gz") else data


def read(name):
    return json.loads(raw(name))


def rows(name):
    return list(csv.DictReader(raw(name).decode().splitlines()))


def index(items, *fields):
    items = list(items)
    table = {tuple(row[k] for k in fields): row for row in items}
    check(len(items) == len(table), ("duplicate", fields))
    return table


def integrity():
    checks = {}
    for line in (ROOT / "SHA256SUMS").read_text().splitlines():
        expected, rel = line.split(maxsplit=1)
        path = (ROOT / rel).resolve()
        check(path.is_relative_to(ROOT) and path not in checks, rel)
        check(hashlib.sha256(path.read_bytes()).hexdigest() == expected, rel)
        checks[path] = expected
    paths = {p for p in ROOT.rglob("*") if p.is_file() and p.name != "SHA256SUMS" and "__pycache__" not in p.parts}
    check(paths == set(checks), "unlisted or missing files")


def fields(sdk, platforms, languages):
    proof = read("field-receipts.json.gz")
    summary = read("fields.json")
    detail = index(rows("fields.csv"), "platform", "field")
    check(len(detail) == 262 and not proof["reference"]["failed"], "field inventory")
    changed = [r for r in detail.values() if r["original"] != "preserved"]
    check(len(changed) == 152 and len({r["platform"] for r in changed}) == 23, "repaired fields")
    reference = index(proof["reference"]["rows"], "platform")
    direct = index(proof["field_matrix"]["rows"], "platform")
    check(set(reference) == set(direct) == set(product(platforms)), "missing field platform")
    observed = {"lua", "ruby", "perl", "php", "cl", "r", "tcl", "js", "typescript", "py"}
    keys = observed | {"c_int", "c_aot", "c++_int", "c++_aot"}
    sizes = {}
    for (platform,), row in reference.items():
        sizes[platform] = 1 + len(row["fields"]) + len(row["extra_frames"])
        for src, out in zip(row["fields"], direct[platform,]["fields"], strict=True):
            f = detail.pop((platform, src["field"]))
            check(row["topic"] == f["topic"] and out["field"] == src["field"], f)
            check(f["new"] == src["result"] == "preserved", f)
            check(src["input"] == src["output"] == out["input"] == f["input_sha256"] == f["output_sha256"], f)
            check(set(out["outputs"]) == keys and set(out["outputs"].values()) == {src["input"]}, f)
    check(not detail, "unmatched field")
    observed.update(("c", "c++"))
    for name in ("typed", "projected"):
        batch = proof[name]
        check(batch["vm"] == sdk["vm"] and batch["reference"] == summary["reference"], name)
        table = index(batch["rows"], "platform", "language")
        subset = {lang for _, lang in table}
        check(not observed.intersection(subset) and set(table) == set(product(platforms, subset)), name)
        observed.update(subset)
        for (p, lang), case in table.items():
            check(case["passed"] and case["lossless"] and case["cases"] == sizes[p], (p, lang))
            check(case["edits"] == direct[p,]["edits"], (p, lang))
            if "guest" in case:
                check(tuple(case["engines"]) == ENGINES and len(case["guest"]) == 64, (p, lang))
    check(observed == languages and summary["language_variants"] == len(languages) * 262, "field languages")
    old = index(proof["typed_initial"]["rows"], "platform", "language")
    replays = index(proof["typed"]["replays"], "platform", "language")
    check(len(replays) == 22 and set(replays) == {k for k, x in old.items() if not x["passed"]}, "Go replay keys")
    for key, replay in replays.items():
        check(replay["guest"] == old[key]["guest"] and tuple(replay["engines"]) == ENGINES, key)
    print("Fields 262/262, 32 languages, 8384 checks")


def sdk_checks():
    sdk = read("sdk.json")
    source = read("sdk-receipts.json.gz")
    platforms = {r["platform"] for r in rows("platforms.csv")}
    languages = set(sdk["language_set"])
    check((len(platforms), len(languages)) == (36, 32), "SDK dimensions")
    fields(sdk, platforms, languages)
    clients = index(source["service-clients/results.json"], "language")
    check(set(clients) == set(product(languages)), "service clients")
    for x in clients.values():
        check(x["status"] == "PASS" and (x["strict_methods"], x["methods"]) == (1708, 1710), x)
    methods = index(rows("methods.csv"), "platform", "method", "language")
    expected = {(p, m) for p, m, _ in methods}
    check(Counter(p for p, _ in expected) == {p: 4 for p in platforms}, "method names")
    check(len(methods) == 4608 and all(r["result"] == "PASS" for r in methods.values()), "method outcomes")
    check(set(methods) == {(p, m, l) for p, m in expected for l in languages}, "method coverage")
    packages = index(rows("packages.csv"), "platform", "language")
    check(set(packages) == set(product(platforms, languages)), "extension packages")
    check(sum(int(x["methods"]) for x in packages.values()) == 54656, "package methods")
    examples = read("examples.json.gz")
    cases = index(examples["rows"], "platform", "language", "target")
    check(set(cases) == set(product(platforms | {"generic"}, ("c", "cpp"),
                                    ("wasm32", "wasm64", "wasm64_adm16"))), "example coverage")
    check(examples["vm"] == sdk["vm"] and all(x["compile"] == 0 and x["runs"] == dict.fromkeys(ENGINES, 0)
          for x in cases.values()), "example outcomes")
    vendor = source["vendor-methods/vendor_methods.json"]
    methods = index(vendor["methods"], "platform", "method")
    check(len(methods) == 1277 and sum(r["cases"] for r in methods.values() if r["status"] == "PASS") == 2306,
          "vendor fixtures")
    queries = [r for r in methods.values() if r["scope"] == "pymycobot_query_frame"]
    check(len(queries) == 394 and len({x["implementation"] for x in queries}) == 217, "query frames")
    check(len(index(vendor["elephant_contracts"]["rows"], "name")) == 5187, "Elephant signatures")
    spot = index(source["spot-methods/spot.json"]["cases"], "method", "case")
    check(len(spot) == 42 and len({k for k, _ in spot}) == 35, "Spot fixtures")
    inventory = index(rows("native-methods.csv"), "platform", "catalog_name")
    check(Counter(x["vendor_sdk_offline"] for x in inventory.values()) == {"FIXTURE_PASS": 938, "UNTESTED": 7831},
          "vendor name evidence")
    print("SDK 4608 methods, 54656 strict selectors, 222 examples, 938/8769 vendor names with fixtures")
    return platforms, languages


def hosts(platforms, languages):
    summary = read("hosts.json")
    table = index(rows("hosts.csv"), "host", "group", "test", "engine")
    check(len(table) == summary["total"] == 4704, "host rows")
    check(all(r["expected"] == r["actual"] and len(r["guest"]) == 64 for r in table.values()), "host status")
    for arch in ARCH:
        groups = Counter(g for h, g, _, _ in table if h == arch)
        expected = dict(software=212, carriers=72, frames=216, dispatch=72, codecs=288)
        if arch == "aarch64":
            expected.update({"arm-mte": 332, "tagged": 72})
        check(groups == expected, (arch, groups))
    cells = index(rows("targets/host-languages.csv.gz"), "host", "platform", "language")
    check(set(cells) == set(product(ARCH, platforms, languages)), "host language coverage")
    for (h, p, lang), r in cells.items():
        if r["route"] == "host_arguments":
            key = ("carriers", p)
            check(len(r["capture_sha256"]) == 64, "capture")
        elif r["route"] == "wasm_frame":
            key = ("frames", ("wat-" if lang == "wat" else "send-" + lang + "-") + p)
        else:
            check(r["route"] == "wasm_codec", r)
            key = ("codecs", lang + "-" + p)
        for engine in ENGINES:
            check(r[engine] == "PASS" and table[(h, *key, engine)]["guest"] == r["module_sha256"], r)
    access = rows("memory-access.csv")
    check(len(access) == 3128 and all(r["status"] == "0" for r in access), "indexed memory cases")
    changes = rows("worker-comparison.csv")
    check(len(changes) == 288 and all(x["after"] == "37" for x in changes), "worker cases")
    print("Hosts 5, language routes 5760/5760, memory and host runs 4704, access runs 3128")


if __name__ == "__main__":
    integrity()
    hosts(*sdk_checks())
    print("Archive consistency OK. This check does not execute the VM or certify devices.")

