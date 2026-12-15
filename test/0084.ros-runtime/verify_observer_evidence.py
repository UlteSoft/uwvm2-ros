"""Replay a WROS observer lab evidence archive using only Python's standard library.

Compare the archive's SHA-256 with an independently obtained digest first.
The archive contains the reconciliation results and serial transcripts, not
the private guest images, publisher keys, or a production trust anchor.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import zipfile

HOSTS = ("x86_64", "i686", "aarch64", "armhf", "arm")
PAIRS = ("pair-a1", "pair-b1", "pair-b2", "pair-a2")
SUITES = ("commissioned", "services", "qualified", *PAIRS)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stats(values):
    s = sorted(values)
    return dict(count=len(s), min=s[0], median=statistics.median(s), p95=s[math.ceil(.95*len(s))-1], max=s[-1])


def unique(values, field):
    require(len(values) == len(set(values)) and all(values), f"missing or reused {field}")


def transcript(raw, seal, host, step):
    require(digest(raw) == seal, f"{host} boot {step} transcript changed")
    text = raw.decode()
    require("CONTINUITY_FAILED" not in text and "LAB_REVIEW" not in text and "--print-approval" not in text,
            "failed boot or unexpected commissioning")
    require(text.count("CONTINUITY_PASS ") == int(step != 4), "unexpected exit")
    records = [json.loads(line[9:]) for line in text.splitlines() if line.startswith("EVIDENCE ")]
    rows = [r.get("body", r) for r in records]
    require(rows[0]["event"] == "BOOT" and rows[0]["arch"] == host and rows[0]["step"] == step, "wrong guest")
    if step != 1:
        require("Startup finished in" in text and "/dev/root / ext4" in text and "/dev/vdb /work ext4 ro" in text
                and " tmpfs " not in text and " /tmp " not in text and " /dev/shm " not in text, "manager or mounts")
    return rows


def signed_receipt(sample, release, timings):
    audit = sample["receipt"]
    role = release["role"]
    files = release["artifacts"]
    require(all(audit[k] is True for k in ("supervised", "runtime_elf_verified", "require_signed",
                                          "deployer_attestation_enforced", "anti_ros1_ros2_bypass"))
            and audit["dev_shm_present"] is False and audit["run_shm_present"] is False
            and audit["cgroup"]["memory_swap_max"] == 0 and audit["cgroup"]["memory_max"] == 1610612736
            and sample["resources"]["residual_groups"] == sample["resources"]["scratch_files"] == 0, "containment")
    vm, = audit["vms"]
    driver, = audit["drivers"]
    require(audit["schema"] == "wros-deploy/2" and audit["status"] == "PASS" and audit["stage"] == "complete"
            and audit["observations_verified"] == audit["driver_elfs_verified"] == 1 and not audit["security_warnings"]
            and audit["approval_sha256"] == release["approval"] and audit["manifest_sha256"] == release["manifest"]
            and audit["runtime_sha256"] == files["bin/runtime-" + role]
            and vm["wasm_sha256"] == files[f"bundle/{role}/guest.wasm"] and vm["exit_code"] == 0
            and vm["engine"] == "interpreter" and vm["seccomp_enforced"] and driver["observation_delivered"]
            and driver["sha256"] == files[f"bundle/{role}/provider"]
            and driver["grant"] == "driver/joint-state/tesla-optimus-site-full@1.0.0:read:/state", "release mismatch")
    start, end = audit["started_unix_ms"], audit["updated_unix_ms"]
    require(start >= release["starts"]*1000 and start <= end <= release["expires"]*1000 and
            timings["attempt"] == audit["attempt_id"] and timings["ms"] == end-start, "receipt timing mismatch")


def canonical(data):
    return json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("ascii")


def check_schedule(read, folder, report, release):
    plan = report["schedule"]
    require(json.loads(read(folder+"/service-review.json")) == plan and
            json.loads(read(folder+"/initial.json"))["suite"] == report["suite"], "different suite")
    rotation = read(folder+"/stage/rotation.json")
    catalog = json.loads(rotation)
    schema = "wros-observer-rotation/1"
    require(catalog["schema"] == schema and catalog["recover_read_to"] == "/run/archive"
            and len(catalog["releases"]) == 2 and catalog["releases"][1]["activate_unix"] == plan["switch"]
            and digest(canonical([schema, "/etc/wros/observer.json", digest(rotation)])) == plan["pin"],
            "different rotation plan")
    for index, (item, approved) in enumerate(zip(catalog["releases"], release), 1):
        raw = read(folder+f"/stage/release-{index}.json")
        content = json.loads(raw)
        target = f"/work/release-{index}.json"
        require(item["plan"] == target and item["signer_sha256"] == approved["signer"] and
                item["pin"] == digest(canonical(["wros-observer-service/1", target, digest(raw), plan["code"]]))
                and content["approval"] == approved["approval"] and content["manifest_sha256"] == approved["manifest"]
                and content["alarm_uid"] == 24004 and content["start_on_boot"] is True
                and content["interval_ms"] == plan.get("interval_ms", 3000) and content["max_risk"] == 6
                and content["alarm_timeout_ms"] is None and content["profile"] == "tesla-optimus-site-full@1.0.0",
                "release plan does not match approval")
    return catalog["releases"]


def check_closed(read, folder, report, rows, recovery):
    # Independently reconcile data exported from the final stopped guest.
    raw = lambda path: read(folder+"/closed/"+path)
    journal = json.loads(raw("journal.json"))
    record = journal["record"]
    require(digest(canonical(record)) == journal["sha256"] == report["journal"] and
            record["pin"] == report["schedule"]["pin"] and record["generation"] == 2 and
            record["passed"] == len(rows) and record["phase"] == "blocked" and record["resolved"] == 1 and
            record["sequence"] == len(rows)+2 and record["last_resolution"]["archived_attempt"] == report["interrupted"]
            and [h["receipt"] for h in record["history"]] == [s["receipt"] for s in rows[-3:]], "uncertain journal")
    archive = json.loads(raw("archive-journal.json"))
    require(digest(canonical(archive["record"])) == archive["sha256"] and
            archive["record"]["phase"] == "blocked" and archive["record"]["incident"] == recovery[1]["incident"]
            and json.loads(raw("archive-latest.json")) == recovery[4]["receipt"]
            and json.loads(raw("latest.json")) == recovery[-2]["receipt"], "missing on-disk interruption record")
    for n, index in enumerate((2, 8)):
        require(json.loads(raw(f"inbox-{n}.json")) == recovery[index]["message"], "wrong recipient record")
    alert = raw("alert.log")
    require(alert.count(b"ALERT_READY") >= 4 and b"DELIVERY_UNCONFIRMED" not in alert,
            "alert service failed")
    service = raw("service.log").decode()
    require("persisted=false" not in service and "--print-approval" not in service, "failed publication or reapproval")
    phases, commits = {}, {}
    for attempt, stage, value in re.findall(r"INFO deployment phase ([a-f0-9]{32}) (\w+) elapsed_us=(\d+)", service):
        phase = phases.setdefault(attempt, {})
        require(stage not in phase, "duplicate stage")
        phase[stage] = int(value)
    pattern = r"INFO deployment commit ([a-f0-9]{32}) (\w+) (\w+) elapsed_us=(\d+) persisted=true"
    for attempt, stage, state, value in re.findall(pattern, service):
        commits.setdefault(attempt, []).append((stage, state, int(value)))
    stages = ["arguments", "preflight", "approval", "verification", "permissions", "activation", "supervision"]
    expected = [("arguments", "STARTED"), ("supervision", "STARTED"), ("complete", "PASS")]
    for timing in report["timings"]:
        key = timing["attempt"]
        require(list(phases[key]) == stages and phases[key] == timing["phase_us"] and
                [(stage, state) for stage, state, _ in commits[key]] == expected and
                [value for _, _, value in commits[key]] == timing["commits_us"], "missing phase or commit")
    require(report["phase_us"] == {stage:stats(t["phase_us"][stage] for t in report["timings"])
                                   for stage in stages}, "incorrect phase distribution")


def audit_row(read, name, report, release):
    host = report["host"]
    phases = report["timings"]
    schedule = report["schedule"]
    require(len(report["logs"]) == 3 and len(release) == 2, "incomplete evidence")
    folder = f"{name}/{host}"
    plans = check_schedule(read, folder, report, release)
    logs = [transcript(read(f"{name}/{host}/boot-{step}.log"), seal, host, step)
            for step, seal in zip((6, 4, 5), report["logs"])]
    require([r[0]["boot"] for r in logs] == report["boots"], "boot identity mismatch")
    first, cut, recovery = logs
    rows = [r for log in logs for r in log if r["event"] == "MANAGED_SAMPLE"]
    count = len(rows)
    counts = [sum(r["generation"] == gen for r in rows) for gen in (1, 2)]
    require(count == report["successful"] == len(phases) and counts == report["per_generation"]
            and counts[0] and counts[1] >= 4, "rotation coverage")
    require([r["generation"] for r in rows] == [1]*counts[0] + [2]*counts[1] and
            [r["sequence"] for r in rows] == list(range(1, count)) + [count+1], "skipped or downgraded operation")
    unique([r["frame"] for r in rows], "frame in service run")
    sample = ["VERIFIED", "MANAGED_SAMPLE"]
    names = [["BOOT", "ACTIVATING"] + sample*counts[0] + ["ACTIVATING"] + sample*(counts[1]-2) + ["STOPPED", "FINAL"],
             ["BOOT", *sample, "CUT_NOW"],
             ["BOOT", "BLOCKED", "DELIVERED", "RECOVERED_READ", "ARCHIVE", *sample,
              "BLOCKED", "DELIVERED", "OFFLINE", "FINAL"]]
    for batch, expected in zip(logs, names):
        require([r["event"] for r in batch] == expected, "wrong event order")
        for previous, r in zip(batch, batch[1:]):
            if r["event"] == "MANAGED_SAMPLE":
                require(previous["boot"] == r["boot"] == batch[0]["boot"]
                        and previous["last_verified_attempt"] == r["receipt"]["attempt_id"]
                        and previous["generation"] == r["generation"] and previous["sequence"] == r["sequence"],
                        "missing service confirmation")
    changes = [r for r in first if r["event"] == "ACTIVATING"]
    for gen, (issued, active) in enumerate(zip(release, changes), 1):
        require((active["approval"], active["signer"], active["generation"]) ==
                (issued["approval"], issued["signer"], gen), "unapproved release")
    for key in ("spki", "approval", "signer", "manifest"):
        unique([r[key] for r in release], key)
    for r, t in zip(rows, phases):
        signed_receipt(r, release[r["generation"]-1], t)
        slot = plans[r["generation"]-1]
        require(slot["activate_unix"]*1000 <= r["receipt"]["started_unix_ms"]
                <= r["receipt"]["updated_unix_ms"] < slot["expire_unix"]*1000, "out-of-policy delivery")
        if r["generation"] == 2:
            require(r["receipt"]["started_unix_ms"] >= schedule["switch"]*1000, "premature activation")
    require(cut[-1]["receipt"] == recovery[4]["receipt"] and cut[-1]["receipt"]["status"] == "STARTED"
            and cut[-1]["receipt"]["stage"] == "supervision" and cut[-1]["receipt"]["attempt_id"] ==
            recovery[3]["archived_attempt"] == report["interrupted"] and cut[-1]["incident"] ==
            recovery[1]["incident"] == recovery[3]["archive"] == recovery[4]["incident"], "missing quarantine")
    require(recovery[-1]["phase"] == "blocked" and recovery[-2]["receipt"]["status"] == "FAIL"
            and recovery[-2]["receipt"]["attempt_id"] == report["offline"], "offline site accepted")
    for i, pos in enumerate((1, 7)):
        event = recovery[pos+1]["message"]
        require(event["event"] == "FAIL" and event["event_id"] == report["delivered"][i] ==
                recovery[pos]["alarms"]["FAIL"] and event["attempt_id"] == (None, report["offline"])[i],
                "delivery not confirmed")
    if name in ("services", "qualified"):
        require(schedule["direct_disks"] and len(schedule["alerts"]) == 4, "missing systemd alert units")
    metrics = {key:stats(s["resources"][key] for s in rows) for key in
               ("rss_kib", "descriptors", "journal_bytes", "disk_free")}
    require(metrics == report["resources"], "inconsistent resource counters")
    span = None
    extra = {}
    if name == "qualified":
        require(schedule["native_aio"] and schedule["interval_ms"] == 15000, "wrong final sampling plan")
        check_closed(read, folder, report, rows, recovery)
        running = rows[:-2]
        gaps = [(b["monotonic_ns"]-a["monotonic_ns"])/10**6 for a,b in zip(running, running[1:])]
        extra = dict(completion_gap_ms=stats(gaps), first_boot_rss_kib=[r["resources"]["rss_kib"]
                     for r in (running[0], running[-1])], minimum_disk_free=metrics["disk_free"]["min"],
                     deployment_plus_last_commit_ms=stats(round(t["ms"]+t["commits_us"][-1]/1000,3) for t in phases))
        span = running[-1]["monotonic_ns"] - running[0]["monotonic_ns"]
        require(len({r["service_pid"] for r in running}) == 1 and schedule["minimum_seconds"] >= 3600
                and span == report["duration_ns"] and span >= 3600*10**9 and all(
                b["monotonic_ns"] > a["monotonic_ns"] for a, b in zip(running, running[1:])), "short or restarted run")
    timings = stats(t["ms"] for t in phases)
    require(timings == report["deployment_ms"], "invalid latency summary")
    return dict(accepted=count, first_boot=count-2, releases=counts, span_ns=span, deployment_ms=timings,
                rss_kib=report["resources"]["rss_kib"], descriptors=report["resources"]["descriptors"],
                journal_bytes=report["resources"]["journal_bytes"], **extra)


def summarize(read, suites=SUITES):
    baseline = json.loads(read("baseline20.json"))["results"]
    require([r["host"] for r in baseline] == list(HOSTS), "missing baseline")
    attempts, boots, deliveries = [], [], []
    out = dict(scope="local read-only guest tests", production_qualified=False, baseline={}, runs={})
    for report in baseline:
        host = report["host"]
        rows = transcript(read(f"endurance20/{host}/boot-1.log"), report["log"], host, 1)
        items = [r for r in rows if r["event"] == "SAMPLE"]
        require([r["receipt"]["attempt_id"] for r in items] == report["attempts"] and
                len(items) == report["successful"] and items[-1]["monotonic_ns"] - items[0]["monotonic_ns"]
                == report["span_ns"] >= 1200*10**9 and all(r["receipt"]["status"] == "PASS" for r in items),
                "incomplete baseline")
        third = read(f"endurance20/{host}/boot-3.log")
        expired = b"POL_004: manifest is not currently valid" in third
        require(expired == (host in HOSTS[2:]) and (b"CONTINUITY_PASS 3" in third) != expired, "wrong baseline reboot")
        out["baseline"][host] = dict(first_boot=len(items), expired_on_restart=expired, deployment_ms=report["deployment_ms"])
        attempts.extend(report["attempts"])
        boots.append(report["boot"])
    pairs = {"before": [], "after": []}
    for name in suites:
        paired = name in PAIRS
        old = name.startswith("pair-a")
        approvals = read("approved-final.json" if name == "qualified" else
                         "approved-old.json" if old else "approved.json")
        data = json.loads(read(name + ("-review2.json" if paired else "-review0.json")))
        require(data["review_sha256"] == digest(approvals), "unknown approvals")
        hosts = [s["host"] for s in data["results"]]
        require(hosts == (["x86_64"] if paired else list(HOSTS)), "incomplete host matrix")
        out["runs"][name] = {}
        for record in data["results"]:
            host = record["host"]
            out["runs"][name][host] = audit_row(read, name, record, json.loads(approvals)[host]["releases"])
            attempts.extend(t["attempt"] for t in record["timings"])
            attempts.extend((record["interrupted"], record["offline"]))
            boots.extend(record["boots"])
            deliveries.extend(record["delivered"])
            if paired:
                pairs["before" if old else "after"].extend(t["ms"] for t in record["timings"])
    for values, kind in ((attempts, "attempt"), (boots, "boot"), (deliveries, "alert")):
        unique(values, kind)
    out["managed"] = dict(boots=len(boots)-len(HOSTS), deliveries=len(deliveries), recoveries=len(deliveries)//2,
                          successful=sum(item["accepted"] for v in out["runs"].values() for item in v.values()))
    out["comparison_ms"] = {k:stats(v) for k,v in pairs.items() if v}
    return out


def concurrent(read, batch):
    # Restrict measurements to full same-generation observations while
    # both guests were running. Discard cold launch and all cutover work.
    series = {}
    io_test = batch.startswith("disks")
    ids = []
    for side in ("before", "after"):
        stem = batch + "/" + side
        manifest = read("approved-final.json" if io_test else
                        "approved-old.json" if side == "before" else "approved.json")
        review = json.loads(read(stem + "-review2.json"))
        require(review["review_sha256"] == digest(manifest), "wrong concurrent commissioning")
        record, = review["results"]
        require(record["host"] == "x86_64", "unexpected comparison ABI")
        native = side == "after" and io_test
        require(record["schedule"]["direct_disks"] == native and
                record["schedule"].get("native_aio", False) == native, "I/O controls do not match")
        audit_row(read, stem, record, json.loads(manifest)["x86_64"]["releases"])
        ids.extend(r["attempt"] for r in record["timings"])
        rows = transcript(read(stem + "/x86_64/boot-6.log"), record["logs"][0], "x86_64", 6)
        series[side] = [x for x in rows if x["event"] == "MANAGED_SAMPLE" and x["generation"] == 1]
    unique(ids, "paired attempt")
    begin = max(rows[0]["receipt"]["updated_unix_ms"] for rows in series.values())
    end = min(rows[-1]["receipt"]["updated_unix_ms"] for rows in series.values())
    result = dict(window_ms=end-begin)
    for side, rows in series.items():
        cpu, wall = [], []
        for previous, row in zip(rows, rows[1:]):
            r = row["receipt"]
            if begin <= r["started_unix_ms"] <= r["updated_unix_ms"] <= end:
                deltas = [row["cpu_us"][k] - previous["cpu_us"][k] for k in ("manager", "workloads")]
                require(min(deltas) >= 0 and sum(deltas) > 0, "invalid guest CPU usage")
                cpu.append(sum(deltas))
                wall.append(r["updated_unix_ms"] - r["started_unix_ms"])
        require(len(cpu) >= 2, "no shared observation window")
        result[side] = dict(cpu_us=stats(cpu), deployment_ms=stats(wall))
    return result


def check_arm_binding(reviewed, evidence, original, index):
    """Replay the fixed read-only lab plan against the observed hashes.

    The source is signed data. Never execute it or emit a modified file.
    Fail unless the original commissioning hash and the rejected attempt
    are both independently reproduced.
    """
    release = reviewed["releases"][index]
    role = release["role"]
    trust = "/trust/" + role
    bundle = "/bundle/" + role
    runtime = "/bin/runtime-" + role
    hashes = dict(release["artifacts"])
    require(set(evidence["extra_hashes"]) == {"bin/cosign", "bin/uwvm2-ros"}, "wrong input set")
    hashes.update(evidence["extra_hashes"])
    require(digest(original) == hashes[runtime[1:]] == evidence["original_runtime"], "unreviewed runtime")
    # Reproduce the same length-delimited fields and sorted PathBuf pins as
    # deployment_approval.rs. These fields describe only this lab fixture.
    def verify(runtime_digest, expected):
        fields = [("wros-deployment-approval-v2", release["manifest"]),
                  ("deployer-sha256", hashes["bin/wros-deployer"]),
                  ("manifest", bundle + "/deployment.xml"), ("runtime", runtime),
                  ("runtime_sha256", runtime_digest), ("policy", bytes([6, 1, 0])),
                  ("cosign", "/bin/cosign"), ("elf-verifier", "/bin/uwvm2-ros"),
                  ("runtime-signer", trust + "/publisher.pem"), ("driver-root", "/sandboxes"),
                  ("cgroup-parent", "/sys/fs/cgroup/workloads"), ("scratch", "/run/scratch"),
                  ("vm", "main"), ("recommendations", hashes[bundle[1:] + "/rights.xml"]),
                  ("trusted-ca", trust + "-root.pem"), ("signing-policy", trust + "/admission.policy"),
                  ("trusted-ca", trust + "-root.pem"), ("signing-policy", trust + "/vm.policy"),
                  ("driver-signer", trust + "/publisher.pem")]
        result = hashlib.sha256()
        for pair in fields:
            for value in pair:
                data = value if isinstance(value, bytes) else value.encode()
                result.update(len(data).to_bytes(8, "little"))
                result.update(data)
        pins = {"cosign", "elf-verifier", "runtime-signer", "trusted-ca", "signing-policy", "driver-signer"}
        for path in sorted({v for k, v in fields if k in pins}, key=lambda p: p.split("/")):
            result.update(len(path).to_bytes(8, "little"))
            result.update(path.encode())
            result.update(hashes[path[1:]].encode())
        require(result.hexdigest() == expected, "approval does not follow from the recorded inputs")

    verify(digest(original), release["approval"])
    if "first_read" in evidence:
        ops = []
        for change in evidence["first_read"]["changes"]:
            offset = evidence["logical"] * 4096 + change["offset"] % 4096
            require(change["offset"] // 4096 == evidence["guest_block"] and
                    original[offset] == change["direct"] and
                    original[offset] ^ change["xor"] == change["buffered"], "wrong runtime page")
            ops.append((offset, change["xor"]))
    else:
        ops = [(evidence["runtime_offset"] + n, mask) for n, mask in evidence["changes"]]
    pos = 0
    data = memoryview(original)
    altered = hashlib.sha256()
    for offset, mask in ops:
        require(pos <= offset < len(data) and mask in (4, 8), "invalid trace")
        altered.update(data[pos:offset])
        altered.update(bytes([data[offset] ^ mask]))
        pos = offset + 1
    altered.update(data[pos:])
    receipt = evidence["recorded"]
    require(receipt["stage"] == "approval" and receipt["status"] == "FAIL"
            and receipt["approval_sha256"] != release["approval"], "expected a rejected admission")
    verify(altered.hexdigest(), receipt["approval_sha256"])
    return dict(replayed=True, attempt=receipt["attempt_id"], changed_bytes=len(ops),
                observed_bytes="first_read" in evidence)


def incident_summary(read):
    rows = json.loads(read("incident-patterns.json"))
    require(len(rows) >= 4, "missing cached-page incident")
    unique([r["host_block"] for r in rows], "physical block")
    for row in rows:
        require(row["host_block"] != 317317131 and row["direct_page"] == row["reference_page"] != row["cached_page"]
                and row["buffered_sha256"] != row["direct_sha256"]
                and row["unequal_bytes"] == row["changed_bits_in_common_range"] == len(row["changes"]), "storage facts")
        for c in row["changes"]:
            require(c["offset"] % 64 == c["offset_mod_64"] and c["buffered"] ^ c["direct"] == c["xor"]
                    and c["xor"] in (4, 8), "bit accounting")
    before = json.loads(read("discrepancy1/timeline.json"))
    after = json.loads(read("discrepancy1/cold.json"))[-1]
    require(before["cache_lib"] != before["approved_disk"] == before["direct_lib"] == before["other_copy"]
            == before["host"] == after["reload_lib"] and before["resident"] and after["evicted"]
            and after["before"] == after["after"] == before["before"], "cold reread or file identity")
    clone = json.loads(read("discrepancy2/full-comparison.json"))
    require(clone["cached"] != clone["direct"] == clone["approved"] == json.loads(
            read("approved.json"))["x86_64"]["source"], "unreviewed replacement")
    arm = json.loads(read("incident-arm.json"))
    approved = json.loads(read("approved.json"))
    require(arm["first_read"]["changes"] == [{k:v for k,v in c.items() if k != "offset_mod_64"}
            for c in rows[3]["changes"]], "incident does not match the block readback")
    replay = {"arm":check_arm_binding(approved["arm"], arm, read("replay/arm.bin"), 1)}
    if json.loads(read("campaign.json"))["armhf_matched"]:
        replay["armhf"] = check_arm_binding(approved["armhf"], json.loads(read("armhf-match.json")),
                                             read("replay/armhf.bin"), 0)
    history = json.loads(read("incident.json"))
    media = json.loads(read("logs/media.json"))["incident"]
    require([r["mode"] for r in history] == ["buffered","direct","repeat","direct2"] and
            history[0]["pages"] == 0 and media["cms_verifies_known_vm"] and media["same"] and
            all(r["before"] == r["after"] == history[0]["before"] and r["sha256"] == media["image"]
                for r in history), "historic image consistency")
    cold = json.loads(read("discrepancy6/full-comparison.json"))
    require(cold["approved"] == cold["direct"] == json.loads(read("approved-final.json"))["aarch64"]["source"],
            "wrong aarch64 replacement")
    entry = json.loads(read("logs/record-length").decode().splitlines()[1])
    require((8+len(entry["name"].encode())+3)//4*4 == entry["minimum_size"] == 52 and
            entry["kernel_rec_len"] == 48 and entry["field_mod_4096"] == (108536+4)%4096 and
            b"offset=108536, inode=39608025, rec_len=48" in read("logs/kernel"), "wrong ext4 incident")
    overlaps = sum(any(c["offset"]%4096 == entry["field_mod_4096"] and
                   c["xor"] == entry["kernel_rec_len"]^entry["minimum_size"] for c in r["changes"]) for r in rows)
    require(len(rows) == 9 and overlaps == 3, "missing first-read evidence")
    return dict(approval_replay=replay, incidents=len(rows), ext4_same_bit_and_page_offset=overlaps, unequal_bits=sum(r["changed_bits_in_common_range"] for r in rows),
                distinct_blocks=len(rows), cached_page_discrepancy=True, hardware_cause_established=False)


def peak_report(read, suite):
    report = json.loads(read(suite + "-review0.json"))["results"][0]
    worst = max(report["timings"], key=lambda t:t["ms"])
    points = [row for step in (6, 4, 5) for row in read(f"{suite}/x86_64/boot-{step}.log").decode().splitlines()
              if row.startswith("EVIDENCE ") and "MANAGED_SAMPLE" in row and worst["attempt"] in row]
    line, = points
    receipt = json.loads(line[9:])["receipt"]
    begin, end = (receipt[key]*10**6 for key in ("started_unix_ms", "updated_unix_ms"))
    samples = [s for s in map(json.loads, read("logs/load.jsonl").splitlines()) if begin-10**9 <= s["t"] <= end+10**9]
    pressure = {}
    if len(samples) > 1:
        for key in ("io", "cpu", "memory", "group_io"):
            pressure[key] = dict(some_avg10_peak=max(r[key][0][0] for r in samples),
                                 some_delta_us=int(samples[-1][key][0][-1]-samples[0][key][0][-1]))
    commits = worst["commits_us"]
    return dict(worst, host_samples=len(samples), host_pressure=pressure, begin_ms=begin//10**6,
                with_final_commit_ms=round(worst["ms"]+commits[-1]/1000,3) if len(commits)==3 else None)


def post_readback(read):
    """Account for every late reread, without replacing the original observation."""
    expected = {}
    variants = ("twins", "twins-reverse", "disks", "disks-reverse")
    for name in (*SUITES, *(v+"/"+side for v in variants for side in ("before","after"))):
        results = json.loads(read(name+("-review0.json" if name in ("qualified","commissioned","services")
                                        else "-review2.json")))["results"]
        for record in results:
            for file, key in (("root.ext4","storage"), ("suite.ext4","suite")):
                expected[f'{name}/{record["host"]}/{file}'] = record[key]
    observed = [json.loads(line) for line in read("logs/post-review.jsonl").splitlines()]
    unique([row["path"] for row in observed], "post-run disk")
    require({r["path"]:r["sealed"] for r in observed} == expected, "missing post-run check")
    failures = []
    checked = 0
    for row in observed:
        path = row["path"]
        if path.startswith("qualified/"):
            require(row.get("paired") is True, "lost final readback")
            checked += 1
        if row.get("paired") is False:
            details = json.loads(read(row["incident"]+"/first-read.json"))
            require(details["before"] == details["after"] and
                    row["direct"] == row["sealed"] != row["reread"] and row["direct_matches"] and
                    row["mismatch_blocks"] == [details["block_offset"]], "unresolved source change")
            if "unpacked" in row:
                require(row["unpacked"] == row["reread"] and not row["matches"], "lost compression failure")
            failures.append(path)
        elif "zstd" in row:
            require(row["unpacked"] == row["sealed"] and row["matches"], "bad packed disk")
        else:
            require(row.get("paired") is True, "no storage verification")
    require(checked == 10 and failures == ["twins/before/x86_64/root.ext4", "services/arm/root.ext4"],
            "unexpected post-run status")
    return dict(files=len(observed), qualified=checked, excluded_late_readbacks=failures)


def previous_peaks(read):
    prior = json.loads(read("previous-long.json"))["hosts"][0]
    require(prior["host"] == HOSTS[0], "wrong reference host")
    def longest(rows):
        return max(rows, key=lambda r: r["updated_unix_ms"]-r["started_unix_ms"])
    old = longest(r["receipt"] for r in prior["samples"])
    lines = read("quarantine/hour-x86-pressure/boot-6.log").decode().splitlines()
    runs = [json.loads(s[9:])["receipt"] for s in lines if s.startswith("EVIDENCE ") and "MANAGED_SAMPLE" in s]
    record = longest(runs)
    require(len(runs) == 290 and old["updated_unix_ms"]-old["started_unix_ms"] == 27858 and
            record["updated_unix_ms"]-record["started_unix_ms"] == 27066 and
            any("runtime audit sink did not drain" in s for s in lines), "historical peak or failure missing")
    log = read("logs/peak-live").decode()
    key = record["attempt_id"]
    stages = {k:int(v) for k,v in re.findall(r"INFO deployment phase "+key+r" (\w+) elapsed_us=(\d+)",log)}
    commits = [int(t) for t in re.findall(r"INFO deployment commit "+key+r" \w+ \w+ elapsed_us=(\d+) persisted=true",log)]
    require(len(stages) == 7 and len(commits) == 3 and old["status"] == record["status"] == "PASS",
            "ambiguous previous delays")
    start, end = record["started_unix_ms"]*10**6, record["updated_unix_ms"]*10**6
    load = [r for r in map(json.loads, read("logs/load.jsonl").splitlines()) if start <= r["t"] <= end]
    hotspots = read("logs/elf-hotspots.csv").decode().splitlines()
    sha, = [float(s.split(",")[1]) for s in hotspots if s.startswith("sha512_block_data_order_avx2,")]
    return dict(previous=dict(attempt=old["attempt_id"], ms=27858, begin_ms=old["started_unix_ms"],
                              stage_timings_available=False),
                similar=dict(attempt=key, ms=27066, phase_us=stages, commits_us=commits,
                             with_final_commit_ms=round(27066+commits[-1]/1000,3),
                             pressure_samples=len(load), some_avg10_peak={k:max(r[k][0][0] for r in load)
                             for k in ("io", "cpu", "memory")}),
                vtune_native_sha512_cpu_seconds=sha)


def run_checks(read):
    tests = {}
    for name in ("completed-debug", "completed-release", "parallel-debug", "parallel-release"):
        log = read("logs/"+name).decode()
        counts = [int(s) for s in re.findall(r"^test result: ok\. (\d+) passed; 0 failed;", log, re.M)]
        require("test result: FAILED" not in log and sum(counts) == 110, "incomplete cargo tests")
        tests[name] = sum(counts)
    for name, target in (("sdk",52), ("sdk314",12), ("rotation314",7), ("delivery314",5), ("storage-unit",2)):
        log = read("logs/"+name).decode()
        require("Ran "+str(target)+" tests in" in log and log.rstrip().endswith("OK"), "incomplete python tests")
        tests[name] = target
    stats = read("logs/cgroup-final").decode().splitlines()
    require(stats[:2] == ["68719476736", "0"] and "oom_kill 0" in stats and "oom 0" in stats, "cgroup limits")
    results = read("logs/final/results").decode().splitlines()
    checks = read("logs/final/reconciliation").decode().splitlines()
    for host in HOSTS:
        accepted = "aarch64-fresh" if host == "aarch64" else host
        require("PASS "+accepted in results and "CHECKED "+host in checks, "incomplete host run")
    require("FAIL aarch64" in results, "lost rejected preparation")
    require(read("logs/archive-rejection-tests").splitlines()[-1] == b"13/13 rejected" and
            read("logs/storage-readback-coverage").splitlines()[-1] == b"VERIFIED 48", "incomplete independent tests")
    stages = json.loads(read("campaign.json"))
    require(stages["authorizes_production"] is False and len(stages["interrupted_by_sigterm"]) == 5,
            "incomplete campaign history")
    for host in HOSTS:
        started = stages["interrupted_by_sigterm"][host]
        first = read(f"quarantine/stop-0217/{host}/boot-6.log")
        require(not started["completed"] and digest(first) == started["boot6"] and
                b"CONTINUITY_PASS 6" not in first and first.count(b'"MANAGED_SAMPLE"') == started["managed"],
                "interrupted data changed")
        require(b"/wrosvendor.slice/wros-lab1215-" in read("logs/final/service-"+host), "test scope missing")
    require(b"AssertionError" in read("logs/historical-check") and
            read("logs/retention").splitlines()[-1].decode() == stages["retention"] and
            all(read("logs/"+key).splitlines()[-1] == b"completed False"
                for key in stages["original_scanned_aligned_inputs"]), "lost storage control results")
    return tests


def historic_control(read):
    older = json.loads(read("pre-fix/hour-review2.json"))
    record, = older["results"]
    pins = record["schedule"]["code"]
    require(record["host"] == "armhf" and older["review_sha256"] == digest(read("approved.json"))
            and digest(read("pre-fix/commission.py")) == pins["commission.py"]
            and digest(read("source/robot_state/commission.py")) != pins["commission.py"]
            and b"service client differs" in read("logs/second-hour-check-armhf"), "prior SDK not isolated")
    return audit_row(read, "pre-fix/hour", record, json.loads(read("approved.json"))["armhf"]["releases"])


def complete(read):
    result = summarize(read)
    result["concurrent"] = {key:concurrent(read, key) for key in ("twins", "twins-reverse", "disks", "disks-reverse")}
    for r in json.loads(read("qualified-review0.json"))["results"]:
        plan = r["schedule"]
        for path, expected in plan["code"].items():
            require(digest(read("source/robot_state/" + path)) == expected, "changed client " + path)
        require(digest(read("source/robot_state/delivery.py")) == plan["relay"], "changed relay")
        require(digest(read("source/robot_state/examples/unattended/wros-observer.service")) == plan["service"],
                "changed observer unit")
        for key, seal in plan["alerts"].items():
            local = key.replace("units/", "examples/unattended/").replace("platform/robot_state/", "")
            require(digest(read("source/robot_state/"+local)) == seal, "changed alert service")
    result["storage"] = incident_summary(read)
    result["post_readback"] = post_readback(read)
    result["concurrent"]["twins"]["post_readback_failed"] = True
    result["runs"]["services"]["arm"]["post_readback_failed"] = True
    result["previous_peaks"] = previous_peaks(read)
    result["prior_armhf_only"] = historic_control(read)
    result["tests"] = run_checks(read)
    final = result["runs"]["qualified"]
    require(final == json.loads(read("logs/attempt-metrics.json")), "inconsistent attempt metrics")
    result["qualification"] = dict(boots=3*len(final), automatic_switches=len(final), deliveries=2*len(final),
                                  recoveries=len(final), source_offline_holds=len(final),
                                  accepted=sum(item["accepted"] for item in final.values()),
                                  shortest_span_ns=min(item["span_ns"] for item in final.values()))
    result["peak_x86_64"] = {key:peak_report(read, key) for key in ("commissioned", "services", "qualified")}
    return result


def verify(path):
    with zipfile.ZipFile(path) as package:
        names = package.namelist()
        unique(names, "archive entry")
        read = package.read
        seals = {}
        for line in read("SHA256SUMS").decode("ascii").splitlines():
            value, key = line.split("  ", 1)
            require(re.fullmatch("[a-f0-9]{64}", value) and key not in seals, "invalid manifest")
            seals[key] = value
        require(set(names) == set(seals) | {"SHA256SUMS"}, "incomplete manifest")
        for name, seal in seals.items():
            require(digest(read(name)) == seal, "integrity failure for " + name)
        result = complete(read)
        require(result == json.loads(read("summary.json")), "inconsistent report")
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive), indent=2))
