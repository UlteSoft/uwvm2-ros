"""Reconcile read-only SDK, Linux deployment and simulation qualification.

With no arguments, check the archived report and CSV. Pass --lab to compare
with retained private test results. --check-disks also matches signed ELF
payloads to the test builds, using read-only debugfs access on the ext4 files.
Do not run against live devices or mounted filesystems.
"""
import argparse
from collections import Counter
import csv
import hashlib
import io
import itertools
import json
from pathlib import Path
import re
import statistics
import subprocess

from verify_industrial_deployment import (
    CONTRACTS, FAILURE, FEATURES, HOSTS, NEGATIVE, PROFILES, ROOT, TARGETS, require, sha, valid,
)

DOC = ROOT / "documents/runtime"
REPORT = DOC / "industrial-complete-1214.json"
MATRIX = DOC / "industrial-sdk-complete-1214.csv"
ENGINES = ("int", "aot")
READERS = set("ada as cl csharp d fortran fsharp go java js kotlin lua moonbit nim odin pascal "
              "perl php r ruby swift tcl typescript visual-basic wat zig".split())
OBJECTS = set("js typescript lua perl php ruby".split())
ROLES = {"c": "guest.h", "cpp": "guest.h", "objc": "guest.h", "objcpp": "guest.h",
         "rust": "wrrs", "py": "site", **{k: "object" if k in OBJECTS else "scalar" for k in READERS}}


def lines(path, prefix=""):
    return [json.loads(s) for s in path.read_text().splitlines() if s.startswith(prefix)]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def source_matrix(lab):
    proof = lab / "proof"
    table = {}
    for host in HOSTS:
        rows = lines(proof / f"binding-{host}.jsonl")
        require(len(rows) == 1216, host)
        for row in rows:
            require(row["status"] == "installed" and row["host"] == "linux-" + host and
                    valid(row["sha256"]) and row["count"] > 0, "installation evidence")
            key = row["platform"], row["language"]
            installed = table.setdefault(key, {})
            require(host not in installed, f"repeated installation record {key}")
            installed[host] = row["sha256"]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    hosts = ["linux-" + host for host in HOSTS]
    writer.writerow(["platform", "language", "interface", "installed_configs", "source_inventory_sha256",
                     "default_selection", *hosts])
    for plan in csv.DictReader((proof / "sdk-matrix.csv").read_text().splitlines()):
        lang = "cpp" if plan["language"] == "c++" else plan["language"]
        platform = plan["platform"]
        records = table.pop((platform, lang))
        require(len(records) == 5 and len(set(records.values())) == 1, f"source mismatch {platform}/{lang}")
        role = ROLES[lang] if platform == "robot_state" else "indexed"
        writer.writerow([platform, lang, role, len(records), records[HOSTS[0]], plan["selection"],
                         *[plan[key] for key in hosts]])
    require(not table, "unmatched installations")
    return out.getvalue()


def inspect_matrix(text):
    data = list(csv.DictReader(io.StringIO(text)))
    platforms = {r["platform"] for r in data}
    require(len(platforms) == 38 and "robot_state" in platforms and len(data) == 1216 and
            {(r["platform"], r["language"]) for r in data} == set(itertools.product(platforms, ROLES)),
            "incomplete SDK combinations")
    missing = Counter()
    for row in data:
        require(valid(row["source_inventory_sha256"]) and row["installed_configs"] == "5", "source evidence")
        require(row["interface"] == (ROLES[row["language"]] if row["platform"] == "robot_state" else "indexed"),
                "binding capability")
        for host in HOSTS:
            status = row["linux-" + host]
            if status != "plan":
                require(status.startswith("reject: "), "unexpected SDK planner outcome")
                missing[row["language"]] += 1
    return dict(platforms=len(platforms), languages=len(ROLES), installed=len(data) * len(HOSTS),
                default_planned=len(data) * len(HOSTS) - sum(missing.values()), default_missing=dict(missing),
                csv_sha256=hashlib.sha256(text.encode()).hexdigest())


def signed_payload(image, name, original):
    """Compare original ELF and signed prefix. The deployer verifies the actual signature."""
    command = ["/usr/sbin/debugfs", "-R", "cat " + name, image]
    data = subprocess.check_output(command, stderr=subprocess.PIPE)
    size = original.stat().st_size
    require(0 < len(data) - size < 65536 and data.endswith(b"~Module signature appended~\n") and
            hashlib.sha256(memoryview(data)[:size]).hexdigest() == sha(original), f"ELF mismatch {image}/{name}")
    return hashlib.sha256(data).hexdigest()


def suites():
    for host in HOSTS:
        yield host, "final-probe-0"
        yield host, "final-features-0"
        for i in range(3):
            yield host, f"final-fleet-{i}"
    for i in range(3):
        yield "x86_64", f"relay-{i}"


def roles(index):
    return [f"abi-{index}-{i}" if index or i else "optimus" for i in range(len(PROFILES))]


def check_alerts(path, text, receipts):
    events = [json.loads(s) for s in text.splitlines() if s.startswith('{"schema":"wros-observer-alert/1"')]
    require([e["event"] for e in events] == ["PROBE", "FAIL", "PROBE"] * 5, "alarm order")
    frames = lines(path / "jazzy.log", "{")
    require([f["source"] for f in frames] == ["Jazzy", "Digit fixture", *["Jazzy"] * 3] and
            text.count("OBSERVED ") == 5, "site data")
    for i, frame in enumerate(frames):
        profile = PROFILES[i] + "@1.0.0"
        require(frame["profile"] == profile and frame["age_checked"] == (frame["source"] == "Jazzy")
                and frame["bytes"] > 0 and valid(frame["digest"]), "timestamp evidence")
        failed, succeeded = receipts[2*i:2*i+2]
        before, fault, after = events[3*i:3*i+3]
        for event in (before, fault, after):
            require(event["profile"] == profile and event["hardware_id"] == "qualification-cell" and
                    event["site_uid"] == 24003 and re.fullmatch("[0-9a-f]{32}", event["event_id"]), profile)
        require(fault["attempt_id"] == failed["attempt_id"] and fault["reason"] and
                before["attempt_id"] is None and after["attempt_id"] is None and
                "INFO local alarm acknowledged " + fault["event_id"] in text and
                "Verified observation " + succeeded["attempt_id"] + " qualification-cell " + profile in text,
                "alarm or audit correlation")
    return dict(events=[e["event_id"] for e in events], frames=frames, alarm_sha256=digest(events))


def deployment(lab, host, suite, disks):
    index = int(suite[-1])
    relay = suite.startswith("relay-")
    path = lab / "work" / (suite if relay else f"matrix/{host}/{suite}")
    text = (path / "serial.log").read_text(errors="replace")
    require("LAB_COMPLETE" in text and "STATE_SIGNED_FAILED" not in text, f"incomplete {path}")
    receipts = [json.JSONDecoder().raw_decode(text[m.start():])[0]
                for m in re.finditer(r'^\{\s*"schema": "wros-deploy/2"', text, re.M)]
    results = re.findall(r"^RESULT (\S+) rc=(\d+)", text, re.M)
    run = dict(host=host, suite=suite, serial=sha(path / "serial.log"))
    contracts, expected, reviewed = {}, {}, []
    if relay:
        require(len(receipts) == 10 and not results, "relay receipts")
        run.update(check_alerts(path, text, receipts))
        results = [(role + suffix, rc) for role in roles(index) for suffix, rc in (("-reject", "1"), ("", "0"))]
        expected = {role + "-reject": "approval" for role in roles(index)}
        contracts = dict(zip(roles(index), CONTRACTS))
        labels = set(expected) | set(contracts)
    elif suite == "final-probe-0":
        expected = {name: FAILURE[name] for names in NEGATIVE.values() for name in names}
        labels = set(expected) | {"raw", "profile", "ao", "online"}
        contracts = {"online": CONTRACTS[0]}
    elif suite == "final-features-0":
        labels = {f"{f}-{e}" for f in FEATURES for e in ENGINES}
        reviewed = [(name, rc) for name, rc in results if name.endswith("-run")]
        require(reviewed == [(f + "-run", "0") for f in FEATURES], f"interactive review {path}")
        results = [(name, rc) for name, rc in results if not name.endswith("-run")]
    else:
        contracts = dict(zip(roles(index), CONTRACTS))
        labels = set(contracts)
    require(len(labels) == len(results) == len(receipts) and labels == {n for n, _ in results} and
            text.count("SITE_DATA_PASS") == len(contracts), f"suite coverage {path}")
    signed = json.loads((lab / "proof" / f"signed-{host}-{suite}.json").read_text())
    require(all(run[k] == signed[k] for k in ("host", "suite", "serial")), f"wrong signed image {path}")
    if disks:
        image, binaries = path / "signed.ext4", lab / "work/host" / host
        require(signed_payload(image, "/bin/runtime-signed", binaries / "uwvm2-ros") == signed["runtime"],
                "runtime mismatch")
        if contracts:
            role = "site" if suite == "final-probe-0" else roles(index)[0]
            require(signed_payload(image, f"/bundle/{role}/provider", binaries / "state-driver") == signed["driver"],
                    "driver mismatch")
        executable = subprocess.check_output(["/usr/sbin/debugfs", "-R", "cat /bin/wros-deployer", image],
                                             stderr=subprocess.PIPE)
        require(hashlib.sha256(executable).hexdigest() == sha(binaries / "wros-deployer"), "deployer mismatch")
    rows = []
    for (name, rc), receipt in zip(results, receipts):
        where = f"{host}/{suite}/{name}"
        row = dict(case=name, attempt=receipt["attempt_id"], stage=receipt["stage"], sha256=digest(receipt))
        rows.append(row)
        if name in expected:
            require(rc == "1" and receipt["status"] == "FAIL" and receipt["stage"] == expected[name]
                    and receipt["error"], f"expected refusal {where}")
            continue
        flags = ("supervised", "require_signed", "deployer_attestation_enforced", "runtime_elf_verified")
        require(rc == "0" and receipt["status"] == "PASS" and receipt["stage"] == "complete" and
                all(receipt[key] is True for key in flags) and not receipt["security_warnings"]
                and not receipt["dev_shm_present"] and not receipt["run_shm_present"]
                and receipt["cgroup"]["memory_swap_max"] == 0 and receipt["cgroup"]["memory_max"] > 0
                and receipt["runtime_sha256"] == signed["runtime"] and valid(receipt["approval_sha256"])
                and valid(receipt["manifest_sha256"]), f"supervision {where}")
        vm, = receipt["vms"]
        aot = name.endswith("-aot") or name == "ao" or suite == "final-fleet-2"
        count = int(name in contracts)
        require(vm["engine"] == ("aot" if aot else "interpreter") and vm["exit_code"] == 0 and
                vm["seccomp_enforced"] and vm["unassessed_count"] == 0 and valid(vm["wasm_sha256"]) and
                vm["permissions_count"] == vm["max_effective_risk"] == 6 * count <= receipt["max_risk_threshold"]
                and len(receipt["drivers"]) == receipt["observations_verified"] == receipt["driver_elfs_verified"]
                == count, f"VM or permissions {where}")
        row.update(engine=vm["engine"], guest=vm["wasm_sha256"])
        if count:
            driver, = receipt["drivers"]
            require(driver["observation_delivered"] is True and driver["grant"] == contracts[name] and
                    driver["sha256"] == signed["driver"], f"observation {where}")
            row.update(grant=driver["grant"])
    run.update(signed=signed, receipts=rows, reviewed=len(reviewed))
    return run


def check_runs(runs):
    require([(r["host"], r["suite"]) for r in runs] == list(suites()), "signed run inventory")
    rows = [item for run in runs for item in run["receipts"]]
    stages = Counter(row["stage"] for row in rows)
    expected = Counter({stage: len(cases) * 5 for stage, cases in NEGATIVE.items()})
    expected.update(approval=15, complete=210)
    require(stages == expected and all(valid(row["sha256"]) for row in rows), "receipt counts")
    attempts = [row["attempt"] for row in rows]
    events = [e for run in runs for e in run.get("events", [])]
    require(len(set(attempts)) == len(rows) == 290 and len(set(events)) == len(events) == 45 and
            all(re.fullmatch("[a-f0-9]{32}", value) for value in attempts + events), "correlation IDs")
    for run in runs:
        name, records = run["suite"], run["receipts"]
        require(valid(run["serial"]) and valid(run["signed"]["runtime"]) and
                run["signed"]["serial"] == run["serial"], "signed snapshot")
        contracts = [r["grant"] for r in records if "grant" in r]
        if name == "final-probe-0":
            require(contracts == CONTRACTS[:1] and len(records) == 17, "probe")
        elif name == "final-features-0":
            require(not contracts and len(records) == 20 and run["reviewed"] == 10 and
                    {r["case"] for r in records} == {f"{f}-{e}" for f in FEATURES for e in ENGINES},
                    "Wasm matrix")
        else:
            require(contracts == CONTRACTS, "unexpected observation grant")
            if name.startswith("relay-"):
                require(len(records) == 10 and len(run["events"]) == 15 and len(run["frames"]) == 5,
                        "alarm inventory")
    observed = sum("grant" in row for row in rows)
    require(observed == 95, "observation counts")
    return dict(systems=len(runs), receipts=len(rows), stages=dict(stages), observed=observed,
                reviewed=sum(run["reviewed"] for run in runs), local_events=len(events))


def streams(lab):
    logs, work = lab / "logs", lab / "work"
    trajectories = lines(work / "trajectory.jsonl")
    digit = work / "digit"
    meta = json.loads((digit / "first/manifest.json").read_text())
    require(meta == json.loads((digit / "repeat/manifest.json").read_text()) and
            sha(digit / "first/trajectory.bin") == sha(digit / "repeat/trajectory.bin") and
            meta["frames"] == 1000 and len(meta["revolute_names"]) == 34 and
            meta["rigid_bodies"] == 43 and meta["step_ns"] == 250000, "Digit USD replay")
    hashes = {r["profile"]: r["sha256"] for r in trajectories}
    require(len(hashes) == len(trajectories) == 70 and all(r["steps"] == 1000 for r in trajectories),
            "MuJoCo models")
    hashes[meta["profile"]] = meta["sha256"]
    rows = []
    for path in [logs / f"stream-{i}" for i in range(5)] + [logs / "feed"]:
        batch = lines(path, "{")
        require(path.read_text().count("CASE rust-provisioned-success PASS") == len(batch), "attachment result")
        rows.extend(batch)
    expected = set(itertools.product(hashes, HOSTS[:2], TARGETS, ENGINES))
    for row in rows:
        expected.remove((row["profile"], row["host"], row["target"], row["mode"]))
        require(row["frames"] == 1000 and row["sha256"] == hashes[row["profile"]]
                and valid(row["template"]), "missing or altered simulation frame")
    require(not expected and len(rows) == 852, "stream inventory")
    vendor = []
    for tag, count in (("g1", 29), ("go2", 12), ("h1", 19)):
        profile = "mj-unitree-" + tag
        trace = json.loads((work / "vendor-streams" / profile / "trace.json").read_text())
        require(trace["profile"] == profile and trace["source"] == "unitreerobotics/unitree_mujoco" and
                trace["joints"] == count and trace["steps"] == 1000 and valid(trace["model"]) and
                trace["model"] != hashes.get(profile) and valid(trace["sha256"]), "Unitree trace identity")
        vendor.append(trace)
        path = logs / ("vendor-" + tag)
        runs = lines(path, "{")
        require(len(runs) == path.read_text().count("CASE rust-provisioned-success PASS") == 12 and
                {(r["host"], r["target"], r["mode"]) for r in runs} ==
                set(itertools.product(HOSTS[:2], TARGETS, ENGINES)), "vendor path coverage")
        require(all(r["sha256"] == trace["sha256"] and r["profile"] == profile and
                    r["frames"] == trace["steps"] and valid(r["template"]) for r in runs), "vendor frames")
        rows.extend(runs)
    release = {}
    for host in HOSTS[:2]:
        log = (logs / ("release-" + host)).read_text()
        passed = re.findall(rf"^PASS {host} (\S+) (\S+) (\S+)$", log, re.M)
        profiles = set(profile for target, profile, mode in passed)
        require(len(profiles) == 10 and len(passed) == 60 and
                set(passed) == set(itertools.product(TARGETS, profiles, ENGINES)) and
                log.count("CASE rust-provisioned-success PASS") == 60, f"unbounded site reads {host}")
        release[host] = dict(reads=len(passed), profiles=sorted(profiles))
    guests = ("c", "c++", "objective-c", "objective-c++", "rust")
    remaining = set(itertools.product(HOSTS[:2], guests, PROFILES, TARGETS, ENGINES))
    templates, packets = {}, {}
    for host, language in itertools.product(HOSTS[:2], guests):
        log = logs / f"guest-{host}-{language}"
        require(log.read_text().count("CASE rust-provisioned-success PASS") == 30, "guest session count")
        for item in lines(log, "{"):
            require(item["host"] == host and item["language"] == language, "guest build labels")
            remaining.remove((host, language, item["profile"], item["target"], item["engine"]))
            key = "/".join((language, item["profile"], item["target"]))
            require(valid(item["guest"]) and templates.setdefault(key, item["guest"]) == item["guest"] and
                    valid(item["packet"]) and packets.setdefault(item["profile"], item["packet"]) == item["packet"],
                    "guest or payload drift")
    require(not remaining and len(templates) == 75, "guest session combinations")
    return dict(guest_templates=templates, observed_packets=packets, guest_sessions=len(templates)*4,
                mujoco=trajectories, unitree=vendor, digit=meta, streams=len(rows), frames=sum(r["frames"] for r in rows),
                run_sha256=digest(rows), release=release)


def languages(lab):
    logs = lab / "logs"
    scripts = lines(logs / "scripts-final")
    require(len(scripts) == 5 and {s["language"] for s in scripts} == OBJECTS - {"typescript"} and
            all((r["valid"], r["rejected"], r["profiles"]) == (133, 1259, 80) for r in scripts),
            "script decoder results")
    compiled = (logs / "compiled-serial").read_text().splitlines()
    other = re.findall(r"^PASS (\S+)$", (logs / "other-final").read_text(), re.M)
    require(all(s.startswith("PASS ") for s in compiled) and
            set(other) == {"cl", "r", "tcl", "jvm", "moonbit", "typescript"}, "native readers")
    actual = (set(s[5:] for s in compiled) | (set(other) - {"jvm"}) | OBJECTS | {"java", "kotlin", "as", "wat"})
    require(actual == READERS, "compiled reader inventory")
    vectors = (logs / "projection-final").read_text()
    require(vectors.count("1126 rows 30194 checks PASS") == 5 and
            re.findall(r"^DONE (\S+)$", vectors, re.M) == list(HOSTS), "native scalar checks")
    require("Java 1126 rows 30061 checks PASS" in (logs / "check-java").read_text(), "Java checks")
    for reader in ("asc/as32.wasm", "asc/as64.wasm", "observation.wasm"):
        require(reader + " 1126 rows 30194 checks PASS" in (logs / "check-wat").read_text(), reader)
    unit = (logs / "snapshot-tests").read_text()
    require("Ran 25 tests" in unit and unit.rstrip().endswith("OK"), "SDK tests")
    return dict(scripts=scripts, additional_readers=sorted(actual), sdk_tests=25, scalar_vectors=1126,
                native_per_host=30194, java=30061, wasm_per_reader=30194,
                vectors_sha256=sha(lab / "work/test/frames-final.tsv"))


def ratios(rows, reference):
    values = [(r["median_ns"]["vm"] / r["median_ns"][reference], r["case"]) for r in rows
              if reference in r["median_ns"]]
    worst, name = max(values)
    return dict(count=len(values), median=round(statistics.median(x for x, _ in values), 5),
                worst=round(worst, 5), worst_case=name, over_five_percent=sum(x > 1.05 for x, _ in values))


def performance(lab):
    proof = lab / "proof"
    result = {}
    fingerprints = {}
    groups = dict(wasm32=lambda s: "-32" in s, wasm64=lambda s: "-64" in s,
                  adm16=lambda s: "-adm16" in s or "-64" in s and "-mte" in s,
                  mte=lambda s: "-mte" in s, custom_page=lambda s: "-byte" in s,
                  memory1=lambda s: s.partition("-")[0].endswith("1"),
                  shared=lambda s: "-shared" in s, atomic=lambda s: s.startswith(("atomic", "rmw")))
    for name in ("kernels", "wall-repeat", "cpu-8", "cpu-12", "records"):
        path = proof / (name + ".jsonl")
        data = lines(path)
        wire = name == "records"
        wall = name in ("kernels", "wall-repeat")
        expected = 32 if wire else 112
        cases = {r["case"]: r["wasm"] for r in data}
        require(len(data) == len(cases) == expected, name)
        for row in data:
            require(row["clock"] == ("monotonic" if wall else "thread") and
                    row["frame_bytes"] == (731 if wire else 0) and valid(row["wasm"]), "clock or workload")
            for key, values in row["ns"].items():
                require(len(values) == 2 * row["rounds"] * (11 if wall else 13) and min(values) > 0 and
                        abs(statistics.median(values) - row["median_ns"][key]) < 0.0001, "benchmark median")
        if not wire:
            require(cases == fingerprints.setdefault(row["clock"], cases), f"changed Wasm binary {name}")
        item = dict(sha256=sha(path), cases=cases, clock=data[0]["clock"], before=ratios(data, "before"),
                    rounds=data[0]["rounds"], ops=data[0]["ops"],
                    median_ns={r["case"]: r["median_ns"] for r in data})
        if wall:
            item["wasmtime"] = ratios(data, "wasmtime")
            require(item["wasmtime"]["count"] == 56, "comparison inventory")
        if not wire:
            item["groups"] = {group: ratios([r for r in data if matches(r["case"])], "before")
                              for group, matches in groups.items()}
        result[name] = item
    # Selection is the union of the two full monotonic runs. Keep the
    # original results, even when an outlier is not reproduced.
    focus = {k for key in ("kernels", "wall-repeat") for k, v in result[key]["median_ns"].items()
             if v["vm"] / v["before"] > 1.05}
    result["focus"] = {}
    for core in (6, 8, 12):
        path = proof / f"focus-{core}.jsonl"
        subset = lines(path)
        require({r["case"] for r in subset} == focus and len(focus) == len(subset), "focus coverage")
        for row in subset:
            require(row["wasm"] == result["kernels"]["cases"][row["case"]] and row["clock"] == "monotonic"
                    and row["rounds"] == 9, "incomparable workload")
            for key, times in row["ns"].items():
                require(len(times) == 198 and min(times) > 0 and
                        abs(statistics.median(times) - row["median_ns"][key]) < 0.0001, "focus median")
        result["focus"][str(core)] = dict(sha256=sha(path), before=ratios(subset, "before"),
                                        median_ns={r["case"]: r["median_ns"] for r in subset})
    entries = (proof / "perf-inputs").read_text().splitlines()
    result["inputs"] = dict(zip(("runtime", "baseline", "wasmtime", "harness"),
                                [s.split()[0] for s in entries[:4]]))
    result["version"] = entries[-1]
    result["vtune"] = {}
    for name in ("wire1-64-shared-mte", "rmw641-64-shared-mte", "confirm-wire1-64-shared",
                 "confirm-wire1-64-shared-mte"):
        path = proof / f"vt-{name}.csv"
        samples = list(csv.DictReader(path.read_text().splitlines()))
        total = sum(float(r["CPU Time"]) for r in samples)
        require(total > 0, "empty VTune report")
        selectors = ("with_access_policy", "call_local_imported", "ld.so.cache", "Outside any known module")
        result["vtune"][name] = dict(sha256=sha(path), cpu_seconds=round(total, 6), rows=len(samples),
            function_name_matches={k: round(sum(float(r["CPU Time"]) for r in samples if k in r["Function"]), 6)
                                   for k in selectors})
    return result


def source_files(sdk):
    reader_root = sdk / "include/u2rosv2/platform/robot_state"
    files = [p for root in (reader_root, sdk / "platform/robot_state")
             for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts and "target" not in p.parts]
    files.extend(sdk / p for p in ("install/install.py", "src/platform/robot_state_ffi.py",
                 "src/qualification/installer/portable_bindings.py",
                 "src/qualification/bindings/robot_state_scripts.py",
                 "src/qualification/bindings/robot_state_clients.py",
                 "src/qualification/bindings/robot_state_projection.c",
                 "src/qualification/bindings/robot_state_frames.py"))
    return {str(p.relative_to(sdk)): sha(p) for p in sorted(files)}


def collect(lab, sdk, disks):
    files = source_files(sdk)
    matrix = source_matrix(lab)
    runs = [deployment(lab, host, suite, disks) for host, suite in suites()]
    elfs = lines(lab / "proof/elfs.jsonl")
    require([e["target"] for e in elfs] == list(HOSTS), "host ELF inventory")
    for entry in elfs:
        for binary, checksum in entry["sha256"].items():
            require(sha(lab / "work/host" / entry["target"] / binary) == checksum, "host build changed")
    performance_data = performance(lab)
    require(elfs[0]["sha256"]["uwvm2-ros"] == performance_data["inputs"]["runtime"], "benchmark build")
    return dict(schema="wros-read-only-completion/1", hardware=False, producer_sdk=files,
                bindings=inspect_matrix(matrix), languages=languages(lab), releases=elfs,
                deployments=check_runs(runs), runs=runs, simulations=streams(lab),
                performance=performance_data), matrix


def check(report, matrix):
    require(report["schema"] == "wros-read-only-completion/1" and report["hardware"] is False,
            "unrecognized qualification")
    require(inspect_matrix(matrix) == report["bindings"], "source matrix changed")
    require(check_runs(report["runs"]) == report["deployments"], "signed results changed")
    require(set(report["languages"]["additional_readers"]) == READERS, "reader inventory")
    sim = report["simulations"]
    require(sim["guest_sessions"] == 300 and len(sim["guest_templates"]) == 75, "guest inventory")
    require(len(sim["mujoco"]) == 70 and len(sim["unitree"]) == 3 and
            sim["frames"] == 888000 and sim["streams"] == 888
            and valid(sim["digit"]["sha256"]), "trajectory inventory")
    for result in report["performance"]["focus"].values():
        data = [dict(case=k, median_ns=v) for k, v in result["median_ns"].items()]
        require(ratios(data, "before") == result["before"] and len(data) == 11, "focused retests")
    for name in ("kernels", "wall-repeat", "cpu-8", "cpu-12", "records"):
        item = report["performance"][name]
        data = [dict(case=k, median_ns=v) for k, v in item["median_ns"].items()]
        require(set(item["cases"]) == set(item["median_ns"]) and ratios(data, "before") == item["before"]
                and len(data) == (32 if name == "records" else 112), "benchmark inventory")
        if "wasmtime" in item:
            require(ratios(data, "wasmtime") == item["wasmtime"], "Wasmtime inventory")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--check-disks", action="store_true")
    parser.add_argument("--write", action="store_true", help="replace both archived reports after checking")
    args = parser.parse_args()
    if args.lab and not args.sdk or not args.lab and (args.write or args.check_disks):
        parser.error("reconciliation requires --lab and --sdk")
    if args.lab:
        report, matrix = collect(args.lab, args.sdk, args.check_disks)
        check(report, matrix)
        if args.write:
            REPORT.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
            MATRIX.write_text(matrix)
        else:
            require(json.loads(REPORT.read_text()) == report and MATRIX.read_text() == matrix,
                    "archive differs from retained artifacts")
    else:
        report = json.loads(REPORT.read_text())
        check(report, MATRIX.read_text())
        if args.sdk:
            require(report["producer_sdk"] == source_files(args.sdk), "local SDK differs from snapshot")
    print("PASS", report["deployments"], "installed", report["bindings"]["installed"],
          "frames", report["simulations"]["frames"])


if __name__ == "__main__":
    main()
