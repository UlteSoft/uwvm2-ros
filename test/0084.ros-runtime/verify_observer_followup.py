"""Reconcile the local follow-up evidence without booting or extracting any guest.

The detached archive hash must be obtained independently. This checks the
recorded event sequence and joins across artifacts, not physical devices.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile

HOSTS = ("x86_64", "i686", "aarch64", "armhf", "arm")
TARGETS = ("wasm32", "wasm64", "wasm64_adm16")
LANGS = tuple(("rust wat cpp objc objcpp as swift ada moonbit csharp visual-basic fsharp d fortran nim odin "
               "zig java kotlin go js typescript lua ruby tcl pascal py perl php r cl c").split())
PROFILES = ("tesla-optimus-site-full", "agility-digit-observation", "boston-dynamics-atlas-site-full",
            "boston-dynamics-stretch-site-full", "agility-digit-site-full")
CASES = (("languages", 0), ("multi", 0), *(("abi", i) for i in range(3)))
OPS = {"capability.open": (32, 0, False, False, True), "driver.connect": (64, 0, False, False, False),
       "feedback.submit": (64, 16, False, False, False), "feedback.take": (64, 16, True, True, True),
       "driver.disconnect": (32, 7, True, True, False)}


def require(test, message):
    if not test:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON field")
    return result


def parse(data):
    return json.loads(data, object_pairs_hook=unique)


def mark(seen, key):
    require(re.fullmatch("[0-9a-f]{32}", key) and key not in seen, "invalid or repeated ID")
    seen.add(key)


def successful(receipt, profile, attempts):
    mark(attempts, receipt["attempt_id"])
    require(receipt["schema"] == "wros-deploy/2" and receipt["status"] == "PASS" and
            receipt["stage"] == "complete" and receipt["observations_verified"] == 1 and
            receipt["driver_elfs_verified"] == 1 and receipt["cgroup"]["memory_swap_max"] == 0 and
            all(receipt[key] is True for key in ("supervised", "require_signed", "runtime_elf_verified",
                "deployer_attestation_enforced", "anti_ros1_ros2_bypass")) and
            receipt["dev_shm_present"] is False and receipt["run_shm_present"] is False, "invalid success receipt")
    vm, = receipt["vms"]
    driver, = receipt["drivers"]
    require(vm["exit_code"] == vm["unassessed_count"] == 0 and vm["seccomp_enforced"] is True and
            driver["observation_delivered"] is True and
            driver["grant"] == f"driver/joint-state/{profile}@1.0.0:read:/state", "permission or delivery mismatch")
    return vm, driver


def deployment(get, host, batch, index, attempts):
    path = f"deploy/{host}/{batch}-{index}/"
    review = parse(get(path+"review.json"))
    require(review["sha256"] == parse(get(path+"compressed.json"))["source"], "wrong disk seal")
    raw = get(path+"serial.log")
    text = raw.decode().replace("\r", "")
    rows = review["results"]
    receipts = [parse(s) for s in re.findall(r'^\{\n  "schema": "wros-deploy/2",.*?^\}', text, re.M | re.S)]
    names = ("c",)*len(PROFILES) if batch == "abi" else LANGS if batch == "multi" else LANGS[:-1]
    roles = ["optimus" if batch == "abi" and index == i == 0 else f"abi-{index}-{i}" for i in range(len(names))]
    require(len(names) == len(rows) == len(receipts) == text.count("SITE_DATA_PASS") and "FAILED" not in text
            and text.count("LAB_COMPLETE") == 1 and re.findall(r"^OBSERVED (\S+)$", text, re.M) ==
            roles, "incomplete signed series " + path)
    staged = {key:value for value,key in (s.split(" ",1) for s in get(path+"signed.readback").decode().splitlines())}
    for i,(name,r,item) in enumerate(zip(names, rows, receipts)):
        profile = PROFILES[i if batch == "abi" else 0]
        vm, driver = successful(item, profile, attempts)
        base = f"bundle/{roles[i]}/"
        require((r["host"], r["language"], r["profile"], r["target"]) == (host, name, profile, TARGETS[index])
                and r["engine"] == vm["engine"] == ("aot" if index == 2 else "interpreter")
                and r["aot_policy"] == ("fast-compile" if index == 2 else None)
                and r["attempt"] == item["attempt_id"] and r["manifest"] == item["manifest_sha256"]
                and r["runtime"] == item["runtime_sha256"] and r["approval"] == item["approval_sha256"]
                and r["signed"] == vm["wasm_sha256"] == staged[base+"guest.wasm"]
                and r["driver"] == driver["sha256"] == staged[base+"provider"]
                and r["rights"] == staged[base+"rights.xml"] and r["observation"] == staged[base+"res"]
                and r["deployer"] == staged["bin/wros-deployer"] and r["log"] == sha(raw), "binding " + base)
        if batch == "multi":
            fixture = parse(get("layout/"+("c-"+host if name == "c" else name)+".json"))
            require(fixture["output"] == r["wasm"] and fixture["input"] != r["wasm"], "wrong mixed fixture")
            layout = fixture["layout"]
            require(set(layout) == set(OPS) and fixture["original_memories"] in (1, 2), "incomplete transport")
            for number,(op,expected) in enumerate(OPS.items()):
                require(layout[op]["index"] == fixture["original_memories"] + number and
                        tuple(layout[op][k] for k in ("width","ignored","tagged","shared","custom")) == expected,
                        "wrong memory selection")
    return rows


def memory(get, host, hw=False):
    backend = "hw" if hw else "matrix"
    cases = parse(get(f"memory/{backend}.json"))
    expected = [(c["file"], mode, c["expect"]) for c in cases for mode in ("int","aot")]
    require(len(set(expected)) == len(expected) == (332 if hw else 212), "incomplete feature cases")
    require({121, 122}.issubset({c["expect"] for c in cases}) and any(c.get("calls") for c in cases)
            and any(c["libraries"] for c in cases), "missing memory fault or concurrency tests")
    if host in HOSTS[:2]:
        result = parse(get("memory/"+host+".json"))
        require(result["complete"] is True and result["backend"] == "software" and
                result["source"] == sha(get("source/run_ros_memory_types.py")), "native VM evidence")
        rows = [(r["file"],r["mode"],r["status"]) for r in result["cases"] if r["passed"] is True]
        require(rows == expected and len(rows) == len(result["cases"]), "incomplete native execution")
    else:
        text = get(f"memory/{backend}-{host}.log").decode().splitlines()
        require([s for s in text if s.startswith("PASS ")] == [f"PASS {f}-{m} {rc}" for f,m,rc in expected]
                and f"MATRIX_DONE {len(expected)} 0" in text and not any(s.startswith("FAIL ") for s in text)
                and (not hw or "HWCAP2_MTE=1" in text), "incomplete guest execution")
    return len(expected)


def rotations(get, campaign, host, candidate, attempts, boots, alerts):
    folder = f"{campaign}/{host}/"
    reviews = get("approvals/"+host+".json")
    approval = parse(reviews)[host]
    header = parse(get(folder+"system-review.json"))
    report, = header["results"]
    plan = report["schedule"]
    require(header["review_sha256"] == sha(reviews) and report["host"] == host
            and report["system_manager"] and plan["system_manager"] and plan["direct_disks"]
            and plan["native_aio"] and plan["service"] == sha(get("source/wros-observer.service")),
            "not a system manager run")
    for name, value in plan["code"].items():
        require(sha(get("source/sdk/"+name)) == value, "changed service code")
    for name, value in plan["alerts"].items():
        require(sha(get("source/"+Path(name).name)) == value, "changed alert service")
    releases = approval["releases"]
    require(len(releases) == 2 and releases[1]["signer"] == candidate["certificate_pem"] and
            releases[1]["spki"] == candidate["spki"] and all(releases[0][k] != releases[1][k]
            for k in ("signer", "spki", "approval")), "unbound replacement publisher")
    samples = []
    transitions = []
    for index, step in enumerate((6,4,5)):
        raw = get(folder+f"boot-{step}.log")
        text = raw.decode().replace("\r", "")
        require(report["logs"][index] == sha(raw) and "CONTINUITY_FAILED" not in text and
                text.count("CONTINUITY_PASS ") == int(step != 4) and " tmpfs " not in text and
                " /dev/shm " not in text and " /tmp " not in text and "/dev/root / ext4" in text and
                "/dev/vdb /work ext4 ro" in text and "Startup finished in" in text, "wrong boot image or mounts")
        events = [parse(line[9:]) for line in text.splitlines() if line.startswith("EVIDENCE ")]
        rows = [r.get("body",r) for r in events]
        labels = [r["event"] for r in rows]
        boot = rows[0]["boot"]
        require(boot == report["boots"][index] and boot not in boots and
                rows[0]["arch"] == host and rows[0]["step"] == step, "duplicate boot")
        boots.add(boot)
        count = labels.count("MANAGED_SAMPLE")
        require(count > 0 and text.count("SYSTEM_IDS observer=0/0 alert-inbox=24005/24004 alert-relay=24004/24004")
                == text.count("SYSTEM_IDS ") == count and text.count("SYSTEM_MANAGER PID=1 ext4=1") >= count and
                text.count("GUEST_OOM ") == int(step == 4), "unit identities or guest OOM")
        for pos,row in enumerate(rows):
            if row["event"] == "ACTIVATING":
                transitions.append((row["generation"],row["approval"],row["signer"]))
            if row["event"] == "MANAGED_SAMPLE":
                receipt = row["receipt"]
                successful(receipt, PROFILES[0], attempts)
                g = row["generation"]
                require(row["boot"] == rows[pos-1]["boot"] == boot and g in (1,2) and
                        rows[pos-1]["last_verified_attempt"] == receipt["attempt_id"] and
                        receipt["approval_sha256"] == releases[g-1]["approval"] and
                        receipt["manifest_sha256"] == releases[g-1]["manifest"] and
                        (g == 1 or receipt["started_unix_ms"] >= plan["switch"]*1000), "unverified sample")
                samples.append(row)
        if step == 6:
            n = sum(s["generation"] == 1 for s in samples)
            pair = ["VERIFIED","MANAGED_SAMPLE"]
            require(n >= 1 and count-n >= 2 and labels == ["BOOT","ACTIVATING"] + pair*n +
                    ["ACTIVATING"] + pair*(count-n) + ["STOPPED","FINAL"], "signer switch")
            span = samples[-1]["monotonic_ns"] - samples[0]["monotonic_ns"]
            require(len({s["service_pid"] for s in samples}) == 1, "unexpected service restart")
            if campaign == "hour":
                require(plan["minimum_seconds"] >= 3600 and span == report["duration_ns"] >= 3600*10**9,
                        "short endurance run")
        elif step == 4:
            require(labels == ["BOOT","VERIFIED","MANAGED_SAMPLE","CUT_NOW"] and
                    text.index('"event":"MANAGED_SAMPLE"') < text.index("GUEST_OOM leaf=16777216 oom_kill=1") <
                    text.index('"event":"CUT_NOW"') and text.rstrip().endswith("}"), "cut out of order")
            cut = rows[-1]
            mark(attempts, report["interrupted"])
            require(cut["receipt"]["attempt_id"] == report["interrupted"] and cut["receipt"]["status"] == "STARTED"
                    and cut["receipt"]["stage"] == "supervision", "no in-flight deployment")
        else:
            require(labels == ["BOOT","BLOCKED","DELIVERED","RECOVERED_READ","ARCHIVE","VERIFIED",
                    "MANAGED_SAMPLE","BLOCKED","DELIVERED","OFFLINE","FINAL"] and
                    cut["incident"] == rows[1]["incident"] == rows[4]["incident"] and
                    rows[1]["reason"] == "interrupted" and rows[3]["archived_attempt"] == report["interrupted"]
                    and rows[4]["receipt"] == cut["receipt"], "recovery did not preserve interrupted read")
            mark(attempts, report["offline"])
            require(rows[9]["receipt"]["attempt_id"] == report["offline"] and
                    rows[9]["receipt"]["status"] == "FAIL" and rows[10]["phase"] == "blocked", "offline hold")
            for i, pos in enumerate((2,8)):
                event = rows[pos]["message"]
                key = event["event_id"]
                require(key not in alerts and re.fullmatch("[a-f0-9]{32}",key) and
                        event["event"] == "FAIL" and event["attempt_id"] == (None if not i else report["offline"])
                        and key == report["delivered"][i] == rows[pos-1]["alarms"]["FAIL"]
                        and get(f"{campaign}/records/{key}.json") == canonical(event), "inbox evidence")
                alerts[key] = sha(canonical(event))
    require(transitions == [(i,release["approval"],release["signer"]) for i,release in enumerate(releases,1)],
            "wrong activation")
    total = len(samples)
    require(total == report["successful"] and [s["generation"] for s in samples] == [1]*n+[2]*(total-n)
            and [s["sequence"] for s in samples] == [*range(1,total),total+1] and
            len({s["frame"] for s in samples}) == total, "unaccounted observation")
    journal = parse(get(folder+"journal.json"))
    record = journal["record"]
    require(sha(canonical(record)) == report["journal"] == journal["sha256"] and
            record["phase"] == "blocked" and record["resolved"] == 1 and record["passed"] == total and
            record["sequence"] == total+2 and record["last_resolution"]["archived_attempt"] == report["interrupted"]
            and record["pin"] == plan["pin"] and [r["receipt"] for r in record["history"]] ==
            [s["receipt"] for s in samples[-3:]], "journal does not reconcile")
    elapsed = [r["receipt"]["updated_unix_ms"] - r["receipt"]["started_unix_ms"] for r in samples]
    require([t["ms"] for t in report["timings"]] == elapsed and
            [t["attempt"] for t in report["timings"]] == [s["receipt"]["attempt_id"] for s in samples] and
            max(elapsed) == report["deployment_ms"]["max"], "elapsed time mismatch")
    return dict(successes=total, span_seconds=span/1e9, generations=[n,total-n], latency_ms=report["deployment_ms"],
                peak=max(report["timings"],key=lambda t:t["ms"]))


def check_delivery(get, campaign, alerts):
    require(len(alerts)==2*len(HOSTS), "missing inbox event")
    report = parse(get(campaign+"/remote.json"))
    required = {"stale","revoked","bad-key","bad-subject","bad-role","bad-expiry","bad-ca","untrusted",
                "wrong-peer","wrong-host","lost-renewal-response","wrong-recipient","lost-ack","wrong-ack",
                "changed-destination"}
    require(set(report["refused"]) == required, "missing endpoint regression")
    receipts = [r["ack"] for r in report["receipts"]]
    require(len(receipts) == len(alerts) and all(r["schema"] == "wros-duty-ack/1" for r in receipts)
            and {r["event_id"]:r["sha256"] for r in receipts} == alerts, "invalid remote ACK")
    timer = parse(get(campaign+"/timer.json"))
    raw = get(campaign+"/timer.log")
    evidence, = [parse(line.split(" ",1)[1]) for line in raw.decode().splitlines() if line.startswith("TIMERS_PASS ")]
    require(sha(raw) == timer["log"] and evidence == timer["retries"] and evidence["events"] == alerts
            and b"CONTINUITY_PASS 7" in raw and b"CONTINUITY_FAILED" not in raw and
            sum(r.get("acknowledged",0) for r in timer["results"]) == len(alerts) and
            any(r.get("candidate") == evidence["candidate"] for r in timer["results"]), "timer results")
    for role in ("duty","renew"):
        for ext in ("service","timer"):
            name = "wros-"+role+"."+ext
            require(timer["inputs"]["units/"+name] == sha(get("source/"+name)), "different timer or service")
    for name in ("relay_https.py","renew_publisher.py"):
        require(timer["inputs"]["platform/robot_state/"+name] == sha(get("source/sdk/"+name)),
                "different network clients")
    for key in [*alerts,evidence["candidate"]["csr"]]:
        faults = [r["fault"] for r in evidence["attempts"] if r["key"] == key]
        require(faults[0] == "lost-ack" and faults[-1] == "normal", "timer did not retry")


def storage_incident(get, attempts, scope):
    audit = parse(get("incident/audited.json"))
    strict = {}
    for host in HOSTS:
        for batch,index in CASES:
            name = f"work/{batch}/{host}/final-fleet-{index}"
            strict[name] = parse(get(f"deploy/{host}/{batch}-{index}/compressed.json"))
        name = f"work/renewed/{host}/final-fleet-0"
        strict[name] = {"source":parse(get(f"approvals/{host}.json"))[host]["source"]}
    require(set(audit)==set(strict), "incomplete image audit")
    failed = []
    for name,entry in audit.items():
        seal = entry["seal"]
        require(all(seal[k]==v for k,v in strict[name].items()), "changed disk reference")
        if entry.get("clear") is True:
            require(entry["paired"]==seal["compressed"] and entry["decoded"]["rc"]==0 and
                    entry["decoded"]["sha256"]==seal["source"] and "incident" not in entry, "wrong clear result")
        else:
            failed.append(name)
    require(failed == ["work/multi/i686/final-fleet-0"], "inconsistent quarantine record")
    issue = audit[failed[0]]
    old, seal = issue["incident"], issue["seal"]
    require(old["before"]==old["after"] and old["changed_bits_in_common_range"] == old["unequal_bytes"] == 2
            and [item["xor"] for item in old["changes"]]==[8,4] and
            all(item["buffered"] ^ item["direct"] == item["xor"] for item in old["changes"]) and
            issue["buffered"]["sha256"]==issue["replayed"]["sha256"]!=seal["compressed"] and
            issue["direct"]["sha256"]==seal["compressed"] and issue["direct"]["decoded"]["rc"]==0
            and issue["direct"]["decoded"]["sha256"]==seal["source"] and
            all(issue[k]["decoded"]["rc"]!=0 for k in ("buffered","replayed")), "missing isolation evidence")
    probe = parse(get("incident/first.json"))
    before = probe["captured"]
    offset = probe["offset"]
    require(before["buffered"]!=before["direct"] and offset<=old["first_byte"]<offset+4096, "wrong page")
    for run in (probe,parse(get("incident/second.json"))):
        require(run["metadata"]==old["before"] and run["boot"]==scope["host_boot"] and
                run["offset"]==offset and len(run["readings"])==5 and
                all(v == [before["buffered"],before["buffered"],before["direct"]]
                    for v in run["readings"].values()), "different storage views")
    cross = parse(get("incident/methods.json"))
    require(cross["boot"] == scope["host_boot"], "different boot during reproduction")
    for n in (-4096,0,4096):
        methods = cross["pages"][str(offset+n)]
        require(set(methods) == {"direct","pread","mmap","sendfile","copy_file_range"} and
                (len(set(methods.values()))==1 if n else
                all(v==before["direct" if k=="direct" else "buffered"] for k,v in methods.items())),
                "cross-read mismatch")
    late = parse(get("incident/late.json"))
    after = parse(get("incident/late-methods.json"))
    require(late["boot"] == after["boot"] == probe["boot"] and late["metadata"] == probe["metadata"] and
            late["utc_ns"] > probe["utc_ns"] and len(late["readings"]) == 5 and
            all(v == [before["direct"]]*3 for v in late["readings"].values()) and
            after["unix_ns"] > cross["unix_ns"] and set(after["pages"]) == set(cross["pages"]) and
            all(set(v) == set(cross["pages"][key]) and set(v.values()) == {cross["pages"][key]["direct"]}
                for key,v in after["pages"].items()), "inconsistent late views")
    keep = "deploy/i686/multi-0/"
    rerun = deployment(lambda name: get(name.replace(keep,"replay/")), "i686", "multi",0,attempts)
    initial = parse(get(keep+"review.json"))["results"]
    for a,b in zip(initial,rerun):
        require(all(a[k]==b[k] for k in ("language","observation","wasm","profile","deployer")) and
                a["signed"] != b["signed"] and a["approval"] != b["approval"], "not an independent replay")
    require(b"Ran 4 tests" in get("incident/tests.log") and b"\nOK\n" in get("incident/tests.log"),
            "storage tests missing")
    return dict(audited=len(audit),clear=len(audit)-len(failed),quarantined=failed,
                first_byte=old["first_byte"],changed_bits=old["changed_bits_in_common_range"],
                independent_replay=len(rerun),later_converged=True,release_blocked=True)


def verify(get, campaigns):
    import ssl
    boot_ids, attempts = set(),set()
    package = parse(get("issuer/report.json"))
    candidate = package["renewal"]["candidate"]
    def der(name):
        return ssl.PEM_cert_to_DER_cert(get("issuer/"+name+".pem").decode())
    old_failure = get("excluded/aarch64-early-stop.log")
    require(b"CONTINUITY_FAILED" in old_failure and b"Connection refused" in old_failure and
            b"INFO local alarm acknowledged" in old_failure, "missing excluded boot or its failure notification")
    require(package["renewal"]["status"] == "staged" and
            candidate == parse(get("issuer/ready.json")) and candidate["schema"] == "wros-renewal/1" and
            candidate["csr"] == sha(get("issuer/request.der")) and
            candidate["certificate_pem"] == sha(get("issuer/publisher.pem")) and
            candidate["previous"] == sha(der("old")) and candidate["issuer"] == sha(der("issuer")) and
            [r["fault"] for r in package["requests"] if r["key"] == candidate["csr"]] == ["lost-ack","normal"],
            "automatic renewal did not reconcile")
    hosts = {}
    for h in HOSTS:
        cases = {(b,i):deployment(get,h,b,i,attempts) for b,i in CASES}
        original = cases["languages",0] + cases["abi",0][:1]
        for before,after in zip(original,cases["multi",0]):
            name = before["language"] if before["language"] != "c" else "c-"+h
            layout = parse(get("layout/"+name+".json"))
            require(layout["input"] == before["wasm"] and before["observation"] == after["observation"] and
                    before["language"] == after["language"], "mixed-memory data or input divergence")
        all_rows = [r for batch in cases.values() for r in batch]
        require(len({r["deployer"] for r in all_rows}) == 1, "deployer changed between suites")
        hosts[h] = dict(deployments=len(all_rows), memory=memory(get,h))
    require(len(attempts) == 390, "wrong deployment count")
    hosts["aarch64"]["arm_mte"] = memory(get,"aarch64",True)
    reports = {}
    for campaign in campaigns:
        events = {}
        reports[campaign] = {h:rotations(get,campaign,h,candidate,attempts,boot_ids,events) for h in HOSTS}
        check_delivery(get,campaign,events)
    require(len(boot_ids)==15*len(campaigns), "cold boot count")
    incidents = parse(get("storage/history.json"))
    catalog = {r["inode"]:r for r in incidents}
    require(len(catalog) == len(incidents) == 9 and
            sum(r["changed_bits_in_common_range"] for r in incidents)==28, "historical references")
    controls = []
    identities = None
    for name in ("first","interim","last"):
        obs = parse(get("storage/"+name+".json"))
        require(sha(get("storage/history.json")) == obs["source"] and
                len(obs["rows"])==9 and {r["id"][1] for r in obs["rows"]} == set(catalog), "missing control pages")
        identity = (obs["boot"], sorted(tuple(row["id"]) for row in obs["rows"]))
        if identities is None:
            identities = identity
        require(identity == identities, "different source files or intervening reboot")
        different = []
        for row in obs["rows"]:
            prior = catalog[row["id"][1]]
            require(row["first_byte"] == prior["first_byte"] and row["direct_then"] == prior["direct_page"] and
                    row["buffered_then"] == prior["cached_page"] and len(row["samples"]) == 3 and
                    all(s["direct"] == prior["direct_page"] and s["buffered"] in (prior["direct_page"],
                        prior["cached_page"]) for s in row["samples"]), "new storage anomaly")
            paired = all(s["direct"] == s["buffered"] for s in row["samples"])
            require(paired == row["paired"] and row["original"] is True, "misreported storage status")
            if not paired:
                different.append(row["id"][1])
        controls.append(dict(time_ns=obs["wall_time_ns"],different=different))
    require(controls[0]["time_ns"] < controls[1]["time_ns"] < controls[2]["time_ns"], "storage repeat missing")
    installed = parse(get("installation/results.json"))
    snapshot = parse(get("installation/snapshot.json"))
    inventory = snapshot["files"]
    entries = {k:v for k,v in inventory.items() if k.startswith("platform/robot_state/")}
    require(set(installed) == set(LANGS) and len(entries)>0 and
            all(r == dict(files=len(entries),mode="bindings",platform="robot_state",repeat=True)
                for r in installed.values()) and inventory["install/install.py"] ==
            sha(get("installation/installer.py")), "incomplete SDK installation")
    for filename in ("relay_https.py","renew_publisher.py","delivery.py","unattended.py"):
        require(entries["platform/robot_state/"+filename] == sha(get("source/sdk/"+filename)),
                "different installed SDK")
    for name in ("wros-renew.timer","wros-renew.service","wros-duty.timer","wros-duty.service"):
        require(entries["platform/robot_state/examples/unattended/"+name] == sha(get("source/"+name)),
                "different installed unit")
    trajectories = [parse(s) for s in get("simulation/trajectories.jsonl").splitlines()]
    require(len(trajectories) == 3 and {t["profile"] for t in trajectories} ==
            {"mj-unitree-g1","mj-unitree-go2","mj-unitree-h1"} and
            all(t["steps"] == 1000 and t["revision"] == "1eb6642e3f3fdfb7fb13a9794fd6a2dd93ea0e7d"
                for t in trajectories), "incomplete vendor simulation")
    run = get("simulation/units.log")
    require(run.count(b"\nOK\n") == 2 and b"Ran 52 tests" in run and b"Ran 2 tests" in run
            and b"skipped" not in run, "missing unit tests")
    perf = parse(get("perf/summary.json"))
    runtime = parse(get("approvals/x86_64.json"))["x86_64"]["releases"][1]["artifacts"]["bin/runtime-abi-0-1"]
    require(perf["runtime_sha256"] == runtime and perf["paired"]["mmap"]["count"] == 40
            and perf["paired"]["sha2_read"]["count"] == 40 and
            len(re.findall(rb"^verified \d+$",get("perf/elf-collect"),re.M))==32 and
            b"compress_blocks_sha_ni" in get("perf/sha-hotspots.csv") and
            b"sha512_block_data_order" in get("perf/elf-hotspots.csv"), "missing native samples")
    scope = parse(get("storage/scope.json"))
    require(scope["memory_max"] == 64*1024**3 and scope["swap_max"] == 0 and
            all(scope["memory_events"][k]==0 for k in ("oom","oom_kill","oom_group_kill")), "host OOM during run")
    gate = storage_incident(get, attempts, scope)
    return dict(hosts=hosts, deployments=390, storage_gate=gate, languages=len(LANGS), memory_cases=sum(h["memory"] + h.get("arm_mte",0) for h in hosts.values()),
                installations=len(installed),
                campaigns=reports, cold_boots=len(boot_ids), guest_oom_kills=5*len(campaigns),
                alerts=len(campaigns)*10, storage=controls, native=perf, vendor_steps=3000)


def verify_archive(path, expected):
    raw = path.read_bytes()
    require(sha(raw) == expected, "archive SHA-256 mismatch")
    import io
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        require(len(set(names)) == len(names), "repeated archive member")
        hashes = parse(archive.read("hashes.json"))
        require(set(names)==set(hashes)|{"hashes.json"} and "hashes.json" not in hashes, "unexpected member")
        for name, digest in hashes.items():
            require(not name.startswith("/") and ".." not in Path(name).parts and
                    not name.endswith((".key",".ext4")) and sha(archive.read(name))==digest, "wrong member "+name)
        result = verify(archive.read, ("renew","hour"))
        require(result == parse(archive.read("summary.json")), "wrong summary")
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive",type=Path)
    parser.add_argument("--sha256",required=True)
    parser.add_argument("--require-clean-storage", action="store_true",
                        help="also fail for verified evidence of a quarantined source image")
    args = parser.parse_args()
    report = verify_archive(args.archive,args.sha256)
    print("EVIDENCE VERIFIED",report["deployments"],"deployments",report["memory_cases"],"VM cases",
          report["cold_boots"],"service boots",report["alerts"],"distinct alerts")
    if report["storage_gate"]["release_blocked"]:
        print("STORAGE BLOCKED", *report["storage_gate"]["quarantined"])
        if args.require_clean_storage:
            raise SystemExit(2)
