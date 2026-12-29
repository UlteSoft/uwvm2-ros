"""Reconcile individual SDK results. Coverage and upstream fidelity have separate verdicts."""

import argparse
import csv
import hashlib
from itertools import product
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import LANGUAGES, SCRIPT_LANGS, COMPILED
from state_readers import TEMPLATES
from field_scripts import CODE
import field_clients
import field_readers
from upstream_matrix import REFERENCE
from observation_cases import edits
from relay import EXPECTED, operation, platform_cases, verify_output
from run_ros_sdk_matrix import ENGINES, TARGETS
from run_scene_vm import verify_gate, sha
from check_robot_release import changed


def check(ok, name):
    if not ok:
        raise ValueError(name)


def exact(rows, expected, name):
    """Reject duplicates even when the set of distinct keys happens to match."""
    rows = list(rows)
    expected = set(expected)
    actual = set(rows)
    if len(rows) != len(actual) or actual != expected:
        raise ValueError(
            (
                name,
                "duplicates",
                len(rows) - len(actual),
                "missing",
                sorted(expected - actual)[:3],
                "unexpected",
                sorted(actual - expected)[:3],
            )
        )


def load(path):
    return json.loads(path.read_text())


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def csv_file(path, rows):
    with path.open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def key(row):
    return row["platform"], row["language"]


def package_lang(lang):
    return "cpp" if lang == "c++" else lang


def packages(build, registry, sdk, vm):
    root = build / "examples"
    plans = load(root / "plans.json")
    exact(map(key, plans), product([*registry, "generic", "robot_state"], LANGUAGES), "package plans")
    known = {}
    for row in plans:
        name, lang = key(row)
        manifest = root / name / package_lang(lang) / "files.json"
        files = load(manifest)
        check(
            "error" not in row and sha(manifest) == row["manifest"] and len(files) == row["files"] > 0,
            manifest,
        )
        if name in registry and lang == "wat":
            check(f"include/u2rosv2/platform/{name}/wat/observation.wat" in files, manifest)
        for path, digest in files.items():
            if path not in known:
                source = (sdk / path).resolve()
                check(source.is_relative_to(sdk), path)
                known[path] = sha(source)
            check(known[path] == digest, ("stale SDK file", path))
    examples = load(root / "examples.json")
    check(examples["vm"] == vm, "package VM")
    exact(
        ((*key(x), x["target"]) for x in examples["rows"]),
        product([*registry, "generic"], ("c", "cpp"), TARGETS),
        "package examples",
    )
    for x in examples["rows"]:
        name, lang = key(x)
        folder = root / name / lang
        source = sdk / "src/examples" if name == "generic" else folder / "src/examples" / name
        check(
            x["compile"] == 0
            and x["runs"] == dict.fromkeys(ENGINES, 0)
            and sha(folder / (x["target"] + ".wasm")) == x["wasm"]
            and sha(source / lang / ("main." + lang)) == x["source"],
            x,
        )
    return {key(r): r["manifest"] for r in plans}, len(known), len(examples["rows"])


def service_packages(build, sdk, registry):
    from packaged_examples import SERVICE_FILES, SHARED

    shared = sdk / SHARED
    sys.path.insert(0, str(shared))
    try:
        from service_bindings import describe_all, emit
    finally:
        sys.path.pop(0)
    entries = describe_all(shared / "ros_services.json", shared / "vendor_methods.json")
    check(len(entries) == 1708 and {v["base_platform"] for v in entries.values()} == set(registry),
          "installed service coverage")
    selected = {p: {k: item for k, item in entries.items() if item["base_platform"] == p} for p in registry}
    root = build / "examples"
    checks = load(root / "service-packages.json")
    exact(map(key, checks), product(registry, LANGUAGES), "packaged service clients")
    components = {f: sha(shared / f) for f in SERVICE_FILES}
    for row in checks:
        p, lang = key(row)
        d = root / p / package_lang(lang)
        fragment, index = d / "service.inc", d / "service.inc.json"
        manifest = load(d / "files.json")
        for f, digest in components.items():
            check(manifest.get((SHARED / f).as_posix()) == sha(d / SHARED / f) == digest, (d, f))
        check(fragment.read_bytes() == emit(lang, selected[p]).encode(), fragment)
        check(index.read_bytes() == (json.dumps(selected[p], indent=1) + "\n").encode(), index)
        check(row == dict(platform=p, language=lang, methods=len(selected[p]), catalog=sha(index),
                          fragment=sha(fragment), manifest=sha(d / "files.json")), d)
    return checks


def bundles(build, registry, vm):
    for label, layouts, languages in (
        ("c", ("private", "shared"), ("c", "c++")),
        ("rust", ("mixed",), ("rs",)),
    ):
        bundle = build / (label + "-bundle")
        manifest = bundle / "manifest.json"
        cases = load(manifest)
        result = load(build / (label + "-run/results.json"))
        check(
            result["complete"] is True and result["runtime"] == vm and result["manifest"] == sha(manifest),
            label,
        )
        exact(
            ((r["layout"], r["platform"], r["target"], r["language"]) for r in cases),
            product(layouts, registry, TARGETS, languages),
            label,
        )
        exact((r["binary"] for r in result["cases"]), (r["binary"] for r in cases), label)
        for row in cases:
            layout, p, t, l = (row[k] for k in ("layout", "platform", "target", "language"))
            binary = f"{layout}-{p}-{t}-{l}.wasm"
            check(
                row["binary"] == binary
                and row["module"] == registry[p]["extension_module"]
                and row["sha256"] == sha(bundle / binary),
                binary,
            )
        for r in result["cases"]:
            check(r["status"] == dict.fromkeys(ENGINES, 0), r)


def profiles(build, registry, sdk, vm, contract):
    data = load(build / "profiles/results.json")
    check(data["contract"] == contract and data["vm"] == vm and data["failed"] == [], "profile stage")
    indexed = {(p, r["name"]): (i, r) for p, e in registry.items() for i, r in enumerate(e["profiles"])}
    check(len(indexed) == sum(len(e["profiles"]) for e in registry.values()), "duplicate profile")
    exact(((r["platform"], r["profile"]["name"]) for r in data["rows"]), indexed, "profiles")
    for row in data["rows"]:
        name = row["platform"]
        i, profile = indexed[name, row["profile"]["name"]]
        check(
            row["profile"] == profile
            and row["runs"] == dict.fromkeys(ENGINES, 0)
            and sha(build / "profiles" / name / str(i) / "guest.wasm") == row["sha256"]
            and sha(sdk / "include/u2rosv2/platform" / name / "wat/robot.wat") == row["source"],
            row,
        )
    return len(indexed)


def extension_results(build, registry, vm, contract):
    bundles(build, registry, vm)
    clients = {(p, l): "wasm" for p, l in product(registry, ("c", "c++", "rust"))}
    layouts = {"go": TARGETS, "as": ("as32", "as64"), "zig": ("zig32", "zig64")}
    groups = {"main": ("wat", "go", "as", "zig", *COMPILED), "second": SCRIPT_LANGS, "standard": ("go",)}
    for name, languages in groups.items():
        root = build / name
        summary = load(root / "summary.json")
        check(
            summary["vm"] == vm
            and summary["contract"] == contract
            and not summary["failed"]
            and summary["total"] == len(registry) * len(languages),
            name,
        )
        exact(summary["languages"], languages, name)
        exact(summary["platforms"], registry, name)
        exact(
            ((p.parents[2].name, p.parent.name) for p in root.glob("*/clients/*/result.json")),
            product(registry, languages),
            name,
        )
        for p, l in product(registry, languages):
            folder = root / p / "clients" / l
            row = load(folder / "result.json")
            entry = registry[p]
            check(
                row["passed"] is True
                and key(row) == (p, l)
                and row["module"] == entry["extension_module"]
                and row["operation"] == operation(entry)
                and row["vm"] == vm
                and row["sample"] == entry["wire_sample"],
                folder,
            )
            relay = root / p / "relay/relay.wasm"
            runs = row["runs"]
            if l in layouts or l == "wat":
                check(row["route"] == "wasm", folder)
                bases = ("probe",) if name == "standard" else layouts.get(l, ())
                files = [
                    f"{prefix}-{variant}.wasm" for prefix in bases for variant in ("narrow", "wide", "tagged")
                ]
                if l == "wat":
                    files = ["relay.wasm"]
                exact(((r["engine"], r["file"]) for r in runs), product(ENGINES, files), folder)
                for r in runs:
                    check(r["sha256"] == sha(relay if l == "wat" else folder / r["file"]), folder)
            else:
                if "calls_per_instance" in row:
                    check(row["calls_per_instance"] == len(EXPECTED), folder)
                    relay = root / p / "stream/relay.wasm"
                check(row["route"] == "carrier" and row["relay"] == sha(relay), folder)
                exact((r["engine"] for r in runs), ENGINES, folder)
                calls = [
                    dict(args=list(a), code=c) for a, c in zip(platform_cases(entry), EXPECTED, strict=True)
                ]
                for r in runs:
                    check(r["calls"] == calls, folder)
            if name != "standard":
                check((p, l) not in clients, folder)
                clients[p, l] = row["route"]
    exact(clients, product(registry, LANGUAGES), "extension coverage")
    return clients


def generic(build, vm):
    root = build / "generic"
    data = load(root / "results.json")
    check(data["vm"] == vm, "generic VM")
    exact((r["language"] for r in data["rows"]), LANGUAGES, "generic")
    routes = {}
    for row in data["rows"]:
        lang = row["language"]
        direct = lang in ("c", "c++", "rust", "go", "wat", "zig", "as", "objc", "objcpp")
        want = ["success", "guest rejected"] if direct else [2, 13]
        guest = root / lang / "abi.wasm" if direct else root / "relay.wasm"
        check(
            row["runs"] == dict.fromkeys(ENGINES, want)
            and row["route"] == ("wasm" if direct else "carrier")
            and sha(guest) == row["guest"],
            row,
        )
        routes[lang] = row["route"]
    return routes


def state_results(build, logs, vm, sdk):
    sys.path.insert(0, str(sdk / "platform"))
    from robot_state import ROUTES, RobotState

    root = build / "corpus"
    rows = load(root / "receipts.json")
    check(rows["vm"] == vm, "state VM")

    def identity(x):
        return x["language"], x["tag"], x["engine"]

    exact(map(identity, rows["runs"]), product(LANGUAGES, ROUTES, ENGINES), "state frames")
    by_key = {identity(x): x for x in rows["runs"]}
    tags = sorted(ROUTES)
    attachment = ("c", "c++", "rust")
    for i, tag in enumerate(tags):
        route = ROUTES[tag]
        api = RobotState(tag)
        name = route["name"]
        raw = (build / "samples" / (name + ".bin")).read_bytes()
        for e, frame in (("int", raw), ("aot", changed(api, raw))):
            check(api.encode(api.decode(frame)) == frame, tag)
            guest = sha(root / f"{name}-{e}.wasm")
            for l in LANGUAGES:
                row = by_key[l, tag, e]
                path = root / l / e / (name + ".bin")
                check(
                    row["profile"] == route["id"]
                    and row["wasm"] == guest
                    and root / row["file"] == path
                    and sha(path) == row["sha256"]
                    and path.read_bytes() == frame,
                    path,
                )
            for l, t in product(attachment, TARGETS):
                folder = build / (("state" if e == "int" else "round2") + f"-{l}-{t}")
                check(
                    (folder / f"{i}.packet").read_bytes()
                    == bytes.fromhex(route["sha256"]) + bytes(1) + frame,
                    folder,
                )
                check((folder / f"{i}.wasm").is_file(), folder)
    for group, l, t in product(("abi", "round2"), attachment, TARGETS):
        path = logs / f"{group}-{l}-{t}"
        lines = path.read_text().splitlines()
        exact(
            (s for s in lines if s.startswith("PASS ")),
            (f"PASS {i} {e} {tag}" for i, tag in enumerate(tags) for e in ENGINES),
            path,
        )
        check(lines.count("CASE rust-provisioned-success PASS") == 2 * len(tags), path)
    readers = (*TEMPLATES, "wat")
    check(
        (logs / "reader-prepare").read_text().strip()
        == f"{len(by_key)} verified frames {len(readers)} reader programs per engine",
        "reader generation",
    )
    exact(
        (logs / "readers").read_text().splitlines(),
        (f"PASS {l} {e}" for l, e in product(readers, ENGINES)),
        "reader results",
    )
    for l, e in product(readers, ENGINES):
        path = logs / f"readers-{l}-{e}"
        check(path.read_text().splitlines()[-1] == f"PASS {l} {e}", path)
        check((build / "readers" / l / e / "frames").resolve() == (root / l / e).resolve(), path)
    scripts = ("js", "php", "ruby", "lua", "perl")
    detail = (logs / "detail").read_text().splitlines()
    n = len(scripts) + 1
    check(len(detail) == n * len(ENGINES), "detail length")
    for index, e in enumerate(ENGINES):
        block = detail[index * n : (index + 1) * n]
        check(re.fullmatch(r"[1-9]\d* rows [1-9]\d* checks PASS", block[0]), e)
        checks = [json.loads(s) for s in block[1:]]
        exact((r["language"] for r in checks), scripts, e)
        for row in checks:
            check(
                row["profiles"] == len(tags) and row["valid"] >= len(tags) and row["rejected"] >= len(tags),
                row,
            )
    exact([*readers, *attachment, *scripts, "py"], LANGUAGES, "state SDK coverage")
    modes = {l: "vm-frame+sdk-reader" for l in LANGUAGES}
    modes.update(dict.fromkeys(attachment, "wasm+driver"))
    modes.update(dict.fromkeys(("wat", "as"), "vm-frame+wasm-reader"))
    return ROUTES, modes


def upstream(build, registry, vm, contract):
    ref = build / "reference/report.json"
    report = load(ref)
    extra = load(build / "fields/report.json")
    check(report["contracts"] == contract and not report["failed"], ref)
    check(extra["reference"] == sha(ref) and extra["vm"] == vm, "field matrix")
    for data in (report, extra):
        exact((x["platform"] for x in data["rows"]), registry, "upstream results")
    sizes = {r["platform"]: len(r["fields"]) + 1 + len(r["extra_frames"]) for r in report["rows"]}
    for group, langs, wasm in (
        ("typed", field_clients.LANGS, field_clients.WASM),
        ("projected", field_readers.LANGS, ("wat",)),
    ):
        result = load(build / group / "results.json")
        check(result["reference"] == sha(ref) and result["vm"] == vm, group)
        exact(map(key, result["rows"]), product(registry, langs), group)
        for item in result["rows"]:
            name, lang = key(item)
            check(item["passed"] is True and item["cases"] == sizes[name], item)
            check(
                item["lossless"] is True and item["edits"] == len(registry[name]["observation"]["readings"]),
                item,
            )
            if lang in wasm:
                path = build / group / name / lang / ("test.wasm" if lang == "wat" else "probe.wasm")
                check(item["engines"] == list(ENGINES) and item["guest"] == sha(path), path)
    exact(
        [*CODE, "c", "c++", "js", "typescript", "py", *field_clients.LANGS, *field_readers.LANGS],
        LANGUAGES,
        "field coverage",
    )
    by_name = {r["platform"]: r for r in extra["rows"]}
    languages = ("py", "c_int", "c_aot", "c++_int", "c++_aot", "js", "typescript", *CODE)
    for row in report["rows"]:
        p = row["platform"]
        entry = registry[p]
        other = by_name[p]
        readings = len(entry["observation"]["readings"])
        check(other["edits"] == readings and row["edits"] == readings * (1 + len(row["extra_frames"])), p)
        check(len(set(row["extra_frames"])) == len(row["extra_frames"]), p)

        cases = row["fields"]
        raw = load(build / "reference" / (p + ".vectors.json"))
        originals = list(map(bytes.fromhex, raw + row["extra_frames"]))
        trials = originals + [e.expected for e in edits(entry["observation"], originals[-1])]
        packed = b"".join(len(b).to_bytes(4, "little") + b for b in trials)
        for lang in ("c", "c++"):
            check((build / "fields" / p / lang / "expected.bin").read_bytes() == packed, (p, lang))
        check(
            [hashlib.sha256(bytes.fromhex(s)).hexdigest() for s in raw]
            == [row["sample"], *[x["input"] for x in cases]],
            p,
        )
        check(
            cases
            and row["sources"]
            and row["recognized"]
            == row["listed_records"]
            == row["declared_records"]
            == entry["official_api"]["total_records"]
            and row["full_vendor_acceptance"] == "UNTESTED",
            p,
        )
        exact((x["field"] for x in cases), (r["field"] for r in other["fields"]), p)
        for case, r in zip(cases, other["fields"], strict=True):
            check(case["field"] == r["field"] and case["input"] == r["input"], p)
            exact(r["outputs"], languages, p)
            check(case["output"] == r["outputs"]["py"] and len(set(r["outputs"].values())) == 1, (p, case))
            check(
                case["result"]
                == (
                    "preserved"
                    if case["input"] == case["output"]
                    else "rejected"
                    if case["output"] is None
                    else "changed"
                ),
                case,
            )
        held = sum(c["result"] == "preserved" for c in cases)
        check(held == row["preserved"] and dict.fromkeys(languages, held) == other["preserved"], p)
        row["compared_outputs"] = list(languages)
        row["typed_projection_checks"] = list(field_clients.LANGS)
        row["reader_codecs"] = list(field_readers.READERS)
        row["sdk_c_bridge_codecs"] = list(field_readers.BRIDGES)
        row["objc_backends"] = list(field_readers.OBJC)
        row["all_output_digests_equal"] = True
        row["projection_verdict"] = "PRESERVED_TESTED_FIELDS" if held == len(cases) else "LOSS_OBSERVED"
    return report["rows"]


def native_messages(build, sdk, registry, refs):
    report = load(build / "native-messages/native.json")
    check(report["reference"] == sha(build / "reference/report.json"), "native reference")
    exact((x["platform"] for x in report["rows"]), set(registry) - set(REFERENCE), "native codecs")
    deps = report["dependencies"]
    check(
        deps["unitree_go/BmsState_.hpp"]
        == sha(sdk / "src/platform/unitree/upstream/sdk2/include/unitree/idl/go2/BmsState_.hpp"),
        "Unitree source",
    )
    index = {r["platform"]: r for r in refs}
    for row in report["rows"]:
        p = row["platform"]
        r = index[p]
        obs = registry[p]["observation"]
        codec = "ros1" if obs["format"] == "ros1" else "cdr"
        frames = list(
            map(bytes.fromhex, load(build / "reference" / (p + ".vectors.json")) + r["extra_frames"])
        )
        if obs["mode"] == 3:
            frames = [f for f in frames if len(f) != 32]
        frames += [e.expected for e in edits(obs, frames[-1])]
        binary = build / "native-messages" / (p + ".bin")
        check(binary.read_bytes() == b"".join(len(b).to_bytes(4, "little") + b for b in frames), binary)
        check(
            row["codec"] == codec
            and row["result"] == "PASS"
            and row["frames"] == row["truncated_rejected"] == len(frames)
            and row["guest_input"] == sha(binary)
            and row["native_header"] == (p == "unitree"),
            row,
        )
        r["native_message"] = row
    return report


def method_evidence(build, sdk, registry, vm, contract, methods):
    import method_clients, method_scripts, method_typed
    from method_clients import methods as domain_commands
    import struct

    batches = [
        ("wrappers/clients.json", method_clients.LANGS),
        ("scripted/scripts.json", method_scripts.LANGS),
        ("method-typed/typed.json", method_typed.LANGS),
    ]
    exact(["py", *(lang for _, langs in batches for lang in langs)], LANGUAGES, "method languages")
    results = []
    files = [path for path, _ in batches]
    sources = {}

    def add(p, lang, key, mode, digest):
        sub = sources[p, key]
        results.append(
            dict(
                platform=p,
                language=lang,
                method=key,
                record=sub["record"],
                route=sub["route"],
                sdk_check=mode,
                result="PASS",
                artifact_sha256=digest,
                vendor_reference=sub["upstream_reference"],
                full_vendor_method="UNVERIFIED",
            )
        )

    for r in methods["rows"]:
        sources[r["platform"], r["method"]] = r
        add(r["platform"], "py", r["method"], "python_capture", r["binding"])
    for path, langs in batches:
        data = load(build / path)
        check(data["contracts"] == contract, path)
        if path.startswith("wrappers/"):
            check(data["vm"] == vm, path)
        exact(((r["platform"], r["language"]) for r in data["rows"]), product(registry, langs), path)
        for row in data["rows"]:
            p, lang = row["platform"], row["language"]
            location = Path(build / path).parent / p / lang
            root = sdk / "include/u2rosv2/platform" / p
            names = [
                s["class_name"] + "." + s["method_snake"] for s in registry[p]["domain_sdk"]["subsystems"]
            ]
            exact(row["methods"], names, (p, lang, "methods"))
            check(len(names) == 4 and row["bindings"], (p, lang))
            for key, h in row["bindings"].items():
                file = (root / key).resolve()
                check(file.is_relative_to(root.resolve()) and sha(file) == h, (file, "binding"))
            expected = {str(f.relative_to(root)) for f in (root / lang).rglob("*") if f.is_file()}
            check(expected and expected <= row["bindings"].keys(), (p, lang, "sources"))
            if lang in method_scripts.LANGS:
                if lang == "typescript":
                    location = location.parent / "js"
                f = location / (lang + ".out")
                digest = sha(f)
                check(digest == row["capture"], f)
                observed = [line.split() for line in f.read_text().splitlines() if line.strip()]
                packets = []
                for sub, _, payload in domain_commands(registry[p]):
                    route = registry[p]["ident"] + "." + sub["route_kind"] + ".submit"
                    for seq in (1, 2):
                        packets.append([route, "151", "1", *map(str, struct.pack("<Q", seq) + payload)])
                check(observed == packets, (p, lang, "transport"))
                mode = "script_capture"
            elif lang == "wat":
                f = location / "guest.wasm"
                digest = sha(f)
                check(digest == row["guest"] and row["engines"] == list(ENGINES), f)
                mode = "wat_int_aot_capture"
            elif lang in field_clients.WASM:
                f = location / "probe.wasm"
                digest = sha(f)
                check(digest == row["guest"], f)
                mode = "wasm_node_capture"
            else:
                binary = "receiver.so" if lang in (*field_clients.JVM, *field_clients.DOTNET) else "probe"
                f = location / ("check" if lang in method_clients.LANGS else binary)
                digest = sha(f)
                check(digest == row["binary"], f)
                mode = "moonbit_capture" if lang == "moonbit" else "native_capture"
            for name in names:
                add(p, lang, name, mode, digest)
    exact(
        ((x["platform"], x["method"], x["language"]) for x in results),
        ((p, m, l) for p, m in sources for l in LANGUAGES),
        "method dispatch matrix",
    )
    return sorted(results, key=lambda r: (r["platform"], r["language"], r["method"])), files


def spot_evidence(build, contract):
    report = load(build / "spot-methods/spot.json")
    check(
        report["contracts"] == contract
        and report["capture"] == sha(build / "scripted/boston_dynamics/js/js.out"),
        "Spot inputs",
    )
    check(report["scope"] == "OFFLINE_PARTIAL" and report["robot_connection"] is False, "Spot scope")
    check(
        report["versions"] == {k: "5.2.0" for k in ("bosdyn-api", "bosdyn-core", "bosdyn-client")},
        "Spot versions",
    )
    expected = {
        "RobotCommandBuilder.synchro_velocity_command": ["capture", "zero", "signed"],
        "RobotCommandBuilder.claw_gripper_open_fraction_command": ["capture", "closed", "open"],
        "RobotCommandBuilder.synchro_stand_command": ["body-height"],
        "RobotCommandBuilder.synchro_sit_command": ["default"],
        "RobotCommandBuilder.synchro_se2_trajectory_point_command": ["odom-goal"],
        "RobotCommandBuilder.stop_command": ["immediate"],
        "RobotCommandBuilder.selfright_command": ["recovery"],
        "RobotCommandBuilder.safe_power_off_command": ["power-off"],
        "RobotCommandBuilder.battery_change_pose_command": ["right-hinge"],
        "RobotCommandBuilder.claw_gripper_open_command": ["open"],
        "RobotCommandBuilder.claw_gripper_close_command": ["close"],
        "RobotCommandBuilder.arm_joint_freeze_command": ["freeze"],
        "RobotCommandBuilder.follow_arm_command": ["follow"],
        "LeaseClient.list_leases": ["local-response"],
        "LeaseClient.acquire": ["local-response"],
        "LeaseClient.return_lease": ["echo"],
        "LeaseKeepAlive.__init__": ["background-retain", "failure-callback"],
        "LeaseKeepAlive.shutdown": ["return-once"],
        "LeaseKeepAlive._check_in": ["retain"],
        "EstopClient.register": ["endpoint"],
        "EstopEndpoint.force_simple_setup": ["simple-config"],
        "EstopKeepAlive._check_in": ["challenge-response"],
        "PowerClient.power_command": ["request-on"],
        "PowerClient.power_command_async": ["request-off"],
        "RobotStateClient.get_robot_metrics": ["local-response"],
        "RobotStateClient.get_robot_hardware_configuration": ["local-response"],
        "RobotCommandClient.robot_command": ["timed-command"],
        "RobotCommandClient.robot_command_feedback": ["id"],
        "RobotCommandClient.clear_behavior_fault": ["fault-id"],
        "LocalGridClient.get_local_grids": ["ordering"],
        "GraphNavClient.download_graph": ["unary"],
        "GraphNavClient.navigate_to": ["waypoint", "wallet-lease"],
        "Lease.create_newer": ["copy"],
        "Lease.compare": ["ordering"],
        "RobotStateClient.get_robot_state": ["local-response", "invalid-request"],
    }
    exact(
        ((r["method"], r["case"]) for r in report["cases"]),
        ((k, v) for k, values in expected.items() for v in values),
        "Spot cases",
    )
    check(fingerprint(report["cases"], ("method", "case", "protobuf", "sha256")) ==
          "2a4cd4c4ee60707c01c71f812c7e9689c141a375d3f0d87cd1425a093b121a53", "Spot protobuf cases")
    for r in report["cases"]:
        check(r["protobuf"].startswith("bosdyn.api.") and re.fullmatch("[0-9a-f]{64}", r["sha256"]), r)
    return report


def fingerprint(rows, keys):
    """Pin the unordered set of independent observations, including duplicates."""
    values = sorted(tuple(row[k] for k in keys) for row in rows)
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def spot_rpc_evidence(build, sdk):
    routes = [r for r in load(sdk / "platform/boston_dynamics/routes.json").values()
              if r["version"] == "spot-sdk@5.2.0"]
    rows = load(build / "spot-rpc.json")
    by_path = {r["endpoint"]: r for r in routes}
    check(len(routes) == len(by_path) == 264, "Spot route catalog")
    exact((r["path"] for r in rows), by_path, "Spot RPC paths")
    for r in rows:
        route = by_path[r["path"]]
        expected = "DENIED_OPERATOR" if route["policy"] == "operator" else "STUB_ROUNDTRIP"
        check(all(r[k] == route[k] for k in ("request", "response", "policy"))
              and r["cardinality"] == route["stream"] and r["status"] == expected, r["path"])
    # Pinned 5.2.0 protobuf requests and replies from spot_rpc.message, including unknown fields.
    check(fingerprint(rows, ("path", "digest")) ==
          "1af11adef25709ad19f4581356e64ebe63eeaa6ae3fe39fbd03e5d9a171d1b06", "Spot messages")
    denied = sum(r["status"] == "DENIED_OPERATOR" for r in rows)
    check(denied == 26, "Spot operator-only count")
    return dict(total=len(rows), stub_roundtrip=len(rows) - denied, denied_operator=denied)


def kortex_evidence(build, sdk):
    from collections import Counter

    base = sdk / "platform/kinova"
    releases = load(base / "native_api.json")
    routes = load(base / "routes.json")
    root = build / "kortex"
    exact((path.stem for path in root.glob("*.json")), releases, "Kortex versions")
    summary = {}
    totals = Counter()
    for version, api in releases.items():
        runs = load(root / (version + ".json"))
        check(runs["version"] == version and runs["wheel"] == api["wheel"]["sha256"]
              and runs["protobuf"] == ("5.27.2" if version == "3.4.0" else "3.20.0"), version)
        expected = {k: r["native"] for k, r in routes.items() if r["version"] == "kortex@" + version}
        rows = runs["routes"]
        exact((r["route"] for r in rows), expected, (version, "routes"))
        exact((r["method"] for r in rows if r["mode"] == "invoke"), api["methods"], (version, "methods"))
        for r in rows:
            native = expected[r["route"]]
            check(native["wheel_sha256"] == runs["wheel"] and r["mode"] == native["mode"], r["route"])
            if r["mode"] == "alive":
                continue
            name = native["service"] + "/" + native["method"]
            check(r["method"] == name and r["uid"] == native["uid"] == api["methods"][name]["uid"]
                  and r["service_version"] == 1 and r["calls"] == {"invoke": 2, "event": 1}[r["mode"]],
                  r["route"])
            for field in ("request_sha256", "response_sha256"):
                check(re.fullmatch("[0-9a-f]{64}", r[field]), r["route"])
            if r["mode"] == "event":
                check(api["methods"][name]["notification"] and
                      re.fullmatch("[0-9a-f]{64}", r["notification_sha256"]), r["route"])
        counts = Counter(r["mode"] for r in rows)
        summary[version] = dict(counts, wheel=runs["wheel"], protobuf=runs["protobuf"])
        totals.update(counts)
    check(len(releases) == 11 and totals == {"invoke": 3143, "event": 271, "alive": 79}, "Kortex coverage")
    return dict(versions=summary, totals=dict(totals), scope="OFFLINE_CLIENT")


def services_evidence(build, sdk, registry):
    import service_clients

    shared = sdk / "include/u2rosv2/platform/shared"
    sys.path.insert(0, str(shared))
    try:
        from service_bindings import describe_all, emit
    finally:
        sys.path.pop(0)

    src = shared / "ros_services.json"
    vendor = shared / "vendor_methods.json"
    catalog = load(src)
    strict = describe_all(src, vendor)
    entries = describe_all(src, vendor, allow_leju_compat=True)
    check(len(strict) == 1708 and len(entries) == 1710
          and all(entries.get(k) == v for k, v in strict.items())
          and {v["base_platform"] for v in entries.values()} == set(registry), "dispatch catalog")
    srv = load(build / "services.json")
    rows = srv["methods"]
    services = {k: v for k, v in entries.items() if "protocol" not in v}
    exact((r["selector"] for r in rows), services, "ROS selectors")
    exact(((r["platform"], r["name"]) for r in rows),
          ((p, n) for p, group in catalog.items() for n in group["methods"]), "ROS services")
    for r in rows:
        item = services[r["selector"]]
        p, n = r["platform"], r["name"]
        group = catalog[p]
        ros = group["methods"][n][0]
        check(all(r[k] == item[k] for k in ("platform", "name", "sha256", "revision"))
              and ros in (1, 2) and r["cases"] == 2 * ros, (p, n))
        if r["selector"] in strict:
            check(r["status"] == "PASS" and "layout" not in r and "strict" not in r, (p, n))
        else:
            layout = item["compatibility_layout"]
            check(p == "leju" and n in ("kuavo_sdk/srv/fkSrvFree", "kuavo_sdk/srv/twoArmHandPoseCmdFreeSrv")
                  and r["status"] == "COMPAT_PASS" and r["strict"] == "MISSING_DEPENDENCY"
                  and r["layout"] == layout and group["methods"][layout][2] == r["sha256"], (p, n))
    # These digests cover the individual independent rosbags byte comparisons, not just counts.
    check(fingerprint(rows, ("platform", "name", "signature")) ==
          "c88f49bd810b960f41b5e557f5cb09fcf4aee42d6e72205c22873f7ac705372c", "ROS request/response bytes")
    check(srv["summary"] == dict(passed=1054, compatibility=2, total=1056, cases=2670, catalog_sha256=sha(src))
          and len(rows) == 1056 and sum(r["cases"] for r in rows) == 2670, "ROS service totals")

    root = build / "service-clients"
    selected = root / "selected.json"
    check(selected.read_bytes() == (json.dumps(entries, sort_keys=True) + "\n").encode(), "selected bindings")
    selected_sha = sha(selected)
    harness = sha(Path(service_clients.__file__))
    clients = load(root / "results.json")
    exact((r["language"] for r in clients), LANGUAGES, "service client languages")
    for r in clients:
        lang = r["language"]
        folder = root / lang
        bindings = emit(lang, entries)
        file = service_clients.FORM[lang][0]
        check((folder / "bindings").read_bytes() == bindings.encode() and
              (folder / file).read_bytes() == service_clients.render(lang, entries, bindings).encode(), lang)
        check(r == load(folder / "receipt.json") == dict(
            language=lang, status="PASS", methods=len(entries), strict_methods=len(strict), platforms=len(registry),
            bindings=sha(folder / "bindings"), harness=harness, selected=selected_sha, source=sha(folder / file)), lang)
    return srv, clients



def vendor_methods_evidence(build, registry, vm, contract, sdk):
    data = load(build / "vendor-methods/vendor_methods.json")
    check(
        data["vm"] == vm
        and data["contracts"] == contract
        and data["platforms_covered"] == len(registry),
        "vendor methods metadata",
    )
    methods = data["methods"]
    check(
        len(methods) == data["total_methods"] == 1277
        and sum(r["cases"] for r in methods) == data["total_cases"] == 2306
        and fingerprint(methods, ("platform", "method", "scope", "cases")) ==
        "826bd71cbcfce63bd90db1714a6c812be1a8d6d4b6f678fec1b9e3a22914a8ed",
        "vendor methods counts",
    )
    queries = [r for r in methods if r["scope"] == "pymycobot_query_frame"]
    serial = [r for r in methods if r["platform"] == "elephant" and r["scope"] == "serial_frame"]
    check(data["versions"]["pymycobot"] == "4.0.8" and len(queries) == 394 and len(serial) == 17,
          "pymycobot version and case counts")
    check(fingerprint(queries, ("method", "implementation", "request", "has_reply", "is_async")) ==
          "6154894dee5be5a883d2868f898633f640c5e8a76cbda383a5d8aa0b2351ddd2", "pymycobot queries")
    check(fingerprint(serial, ("method", "request", "has_reply", "is_async")) ==
          "ca62c2181a6d1def325a23a60eebd3e0245cbb5913aaac721537e6c4da3c514e", "MyCobot frames")
    audit = data["elephant_contracts"]
    root = sdk / "platform/elephant"
    check(audit["release"] == "pymycobot@4.0.8" and audit["scope"] == "signature_and_argument_transport",
          "Elephant contract scope")
    files = ("elephant.py", "native_backend.py", "native_api.json", "catalog.json", "routes.json")
    check(audit["sdk"] == {name: sha(root / name) for name in files}, "Elephant SDK sources")
    check(hashlib.sha256(json.dumps(audit["source_files"], sort_keys=True).encode()).hexdigest() ==
          "52ce4e5bd2f03c4e629f5be5d3af9fb290575c207d24f5e6609482ba087e0ec2", "pymycobot source files")
    catalog = load(root / "native_api.json")[audit["release"]]["methods"]
    exact((r["name"] for r in audit["rows"]), catalog, "pymycobot signatures")
    check(fingerprint(audit["rows"], ("name", "source", "cycle", "rejected", "wire")) ==
          "b5092e42725b0becf943cd602bb545dac0a663c4432077bfe09f20deb4b0761c", "Elephant argument transport")
    exact({r["platform"] for r in methods}, registry, "vendor methods 36-platform coverage")
    exact(((r["platform"], r["method"]) for r in methods), {(r["platform"], r["method"]) for r in methods}, "vendor methods unique")
    for r in methods:
        check(r["status"] == "PASS" and r["cases"] >= 1, r)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("runtime", "sdk", "work", "output"):
        parser.add_argument("--" + k, type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument(
        "--require-lossless", action="store_true", help="fail if any tested wrapper changes the input"
    )
    parser.add_argument("--require-native-messages", action="store_true")
    parser.add_argument("--require-methods", action="store_true")
    parser.add_argument("--require-spot", action="store_true")
    parser.add_argument("--require-kortex", action="store_true")
    parser.add_argument("--require-services", action="store_true")
    parser.add_argument("--require-packaged-services", action="store_true")
    parser.add_argument("--require-vendor-methods", action="store_true")
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output)
    verify_output(args.work)
    sdk = args.sdk
    build = args.work / "build"
    logs = args.work / "logs"
    contracts = sdk / "src/platform/platform_contracts.json"
    contract = sha(contracts)
    registry = load(contracts)["platforms"]
    vm = sha(args.runtime)
    exact(
        (p.name for p in (sdk / "platform").iterdir() if (p / "platform.json").exists()),
        [*registry, "generic", "robot_state"],
        "uncovered platforms",
    )
    check(len(set(LANGUAGES)) == len(LANGUAGES) == 32 and len(registry) >= 36, "unexpected SDK scope")
    base = generic(build, vm)
    clients = extension_results(build, registry, vm, contract)
    count = profiles(build, registry, sdk, vm, contract)
    routes, modes = state_results(build, logs, vm, sdk)
    check(len(routes) >= 80 and count >= 785, "registry coverage fell below audit baseline")
    refs = upstream(build, registry, vm, contract)
    native = native_messages(build, sdk, registry, refs) if args.require_native_messages else None
    methods = load(build / "methods/methods.json")
    check(methods["contracts"] == contract, "method contracts")
    expected = {
        (p, s["class_name"] + "." + s["method_snake"]): s
        for p, e in registry.items()
        for s in e["domain_sdk"]["subsystems"]
    }
    exact(((r["platform"], r["method"]) for r in methods["rows"]), expected.keys(), "SDK domain calls")
    for r in methods["rows"]:
        p = r["platform"]
        sub = expected[p, r["method"]]
        ident = registry[p]["ident"]
        check(
            r["sdk_dispatch"] == "PASS"
            and r["vendor_method"] == "UNVERIFIED"
            and r["record"] == sub["record_name"]
            and r["route"] == f"{ident}.{sub['route_kind']}.submit"
            and r["schema_values"] == 35
            and r["binding"] == sha(sdk / "include/u2rosv2/platform" / p / "py" / (ident + "_robot.py")),
            r,
        )
    method_rows, method_inputs = (
        method_evidence(build, sdk, registry, vm, contract, methods) if args.require_methods else ([], [])
    )
    spot = spot_evidence(build, contract) if args.require_spot else None
    spot_rpc = spot_rpc_evidence(build, sdk) if (args.require_spot and (build / "spot-rpc.json").exists()) or args.require_vendor_methods else None
    kortex = kortex_evidence(build, sdk) if args.require_kortex else None
    services, service_clients = (
        services_evidence(build, sdk, registry) if args.require_services else (None, None)
    )
    vendor = (
        vendor_methods_evidence(build, registry, vm, contract, sdk) if args.require_vendor_methods else None
    )
    plans, files, examples = packages(build, registry, sdk, vm)
    check(vm == sha(args.runtime) and contract == sha(contracts), "inputs changed during verification")
    reference = {r["platform"]: r for r in refs}
    cells = []

    def add(lang, package, target, mode):
        ref = reference.get(package)
        probe = ""
        fidelity = ""
        if ref:
            if lang in field_readers.BRIDGES or lang == "fortran":
                probe = "sdk-c-bridge-codec"
            elif lang in field_readers.OBJC:
                probe = "objc+underlying-codec"
            elif lang in field_clients.LANGS:
                probe = "typed-codec"
            else:
                probe = "captured-codec"
            fidelity = ref["projection_verdict"]
        cells.append(
            dict(
                language=lang,
                package=package,
                target=target,
                path=mode,
                field_check=probe,
                variants=len(ref["fields"]) if ref else "",
                fidelity=fidelity,
                int="PASS",
                aot="PASS",
                package_manifest_sha256=plans[package, lang],
                full_vendor_acceptance="UNTESTED",
            )
        )

    for l in LANGUAGES:
        for p in registry:
            add(l, p, p, clients[p, l])
        add(l, "generic", "generic", base[l])
        for tag in sorted(routes):
            add(l, "robot_state", tag, modes[l])
    exact(
        ((x["language"], x["target"]) for x in cells),
        product(LANGUAGES, [*registry, "generic", *routes]),
        "cells",
    )
    from robot_state import RobotState

    route_info = []
    for name, route in sorted(routes.items()):
        info = RobotState(name).source
        route_info.append(
            dict(
                profile=name,
                wire=route["wire"],
                source=info["source"],
                input_sha256=sha(build / "samples" / (route["name"] + ".bin")),
                metadata={k: v for k, v in info.items() if k not in ("joints", "order", "assets")},
                full_vendor_acceptance="UNTESTED",
            )
        )
    totals = dict(
        languages=list(LANGUAGES),
        extensions=len(registry),
        generic=1,
        robot_state=len(routes),
        vm_sha256=vm,
        platform_contracts_sha256=contract,
        package_plans=len(plans),
        unique_package_files=files,
        example_builds=examples,
        profiles=count,
        cells=len(cells),
        engines=list(ENGINES),
        state_frames=len(routes) * len(LANGUAGES) * len(ENGINES),
        driver_invocations=len(routes) * len(ENGINES) ** 2 * len(TARGETS) * 3,
        listed_records=sum(x["listed_records"] for x in refs),
        field_variants=sum(len(x["fields"]) for x in refs),
        input_language_pairs=sum(len(x["fields"]) for x in refs) * len(LANGUAGES),
        typed_record_codecs=5 + len(CODE) + len(field_clients.LANGS),
        objc_backends=len(field_readers.OBJC),
        bridge_or_reader_codecs=len(field_readers.READERS) + len(field_readers.BRIDGES),
        lossless_languages=len(LANGUAGES) if all(x["preserved"] == len(x["fields"]) for x in refs) else None,
        extra_layouts=sum(len(x["extra_frames"]) for x in refs),
        edited_readings=sum(len(e["observation"]["readings"]) for e in registry.values()),
        sdk_python_methods=len(methods["rows"]),
        sdk_parameter_cases=sum(r["schema_values"] for r in methods["rows"]),
        field_preserved=sum(x["preserved"] for x in refs),
        extensions_with_loss=sum(x["projection_verdict"] == "LOSS_OBSERVED" for x in refs),
        full_vendor_acceptance="UNTESTED",
    )
    if native:
        totals["native_message_types"] = len(native["rows"])
        totals["native_message_frames"] = sum(x["frames"] for x in native["rows"])
        totals["native_truncated_rejected"] = sum(x["truncated_rejected"] for x in native["rows"])
    evidence = [
        "examples/plans.json",
        "examples/examples.json",
        "profiles/results.json",
        "generic/results.json",
        "c-run/results.json",
        "rust-run/results.json",
        "corpus/receipts.json",
        "reference/report.json",
        "fields/report.json",
        "typed/results.json",
        "methods/methods.json",
        "projected/results.json",
        *[f"{name}/summary.json" for name in ("main", "second", "standard")],
    ]
    if native:
        evidence.append("native-messages/native.json")
    evidence.extend(method_inputs)
    if spot:
        totals["spot_offline_methods"] = len({x["method"] for x in spot["cases"]})
        totals["spot_offline_cases"] = len(spot["cases"])
        evidence.append("spot-methods/spot.json")
    if spot_rpc:
        totals["spot_rpc_stubs"] = spot_rpc["total"]
        totals["spot_rpc_roundtrip"] = spot_rpc["stub_roundtrip"]
        totals["spot_rpc_denied_operator"] = spot_rpc["denied_operator"]
        evidence.append("spot-rpc.json")
    if kortex:
        totals["kortex_client_routes"] = sum(kortex["totals"].values())
        evidence.extend(f"kortex/{v}.json" for v in kortex["versions"])
    if args.require_packaged_services:
        packaged = service_packages(build, sdk, registry)
        totals["service_packages"] = len(packaged)
        totals["service_package_bindings"] = sum(r["methods"] for r in packaged)
        evidence.append("examples/service-packages.json")
    if services:
        totals["ros_service_contracts"] = services["summary"]["passed"]
        totals["ros_service_compatibility"] = services["summary"]["compatibility"]
        totals["ros_service_cases"] = services["summary"]["cases"]
        totals["named_rpc_strict_bindings"] = service_clients[0]["strict_methods"]
        totals["named_rpc_strict_language_pairs"] = sum(r["strict_methods"] for r in service_clients)
        totals["named_rpc_bindings"] = service_clients[0]["methods"]
        totals["named_rpc_platforms"] = service_clients[0]["platforms"]
        totals["named_rpc_language_pairs"] = sum(r["methods"] for r in service_clients)
        evidence.extend(("services.json", "service-clients/results.json", "service-clients/selected.json"))
    if vendor:
        totals["vendor_offline_platforms"] = vendor["platforms_covered"]
        totals["vendor_offline_methods"] = vendor["total_methods"]
        totals["vendor_offline_cases"] = vendor["total_cases"]
        evidence.append("vendor-methods/vendor_methods.json")
    args.output.mkdir(exist_ok=False, parents=True)
    if method_rows:
        csv_file(args.output / "methods.csv", method_rows)
        totals["sdk_method_language_pairs"] = len(method_rows)
        totals["sdk_method_languages"] = len({r["language"] for r in method_rows})
        totals["sdk_dispatch_methods"] = len({(r["platform"], r["method"]) for r in method_rows})
    csv_file(args.output / "cells.csv", cells)
    save(
        args.output / "audit.json",
        dict(
            summary=totals,
            inputs={s: sha(build / s) for s in evidence},
            cells_sha256=sha(args.output / "cells.csv"),
            extensions=refs,
            sdk_methods=methods["rows"],
            methods_sha256=sha(args.output / "methods.csv") if method_rows else None,
            spot=spot,
            spot_rpc=spot_rpc,
            kortex=kortex,
            services=services,
            service_clients=service_clients,
            vendor_methods=vendor,
            native_dependencies=native["dependencies"] if native else None,
            robot_state=route_info,
        ),
    )
    print(json.dumps(totals, ensure_ascii=False))
    if args.require_lossless and totals["extensions_with_loss"]:
        print("FAIL: field loss in", totals["extensions_with_loss"], "extensions", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
