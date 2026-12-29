"""Reconcile commissioning approvals, per-boot observations, archived reads,
delivery at a second UID, and the service journal on unmounted lab disks.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import subprocess
import sys

from verify_guest_sessions import disk
from verify_industrial_deployment import HOSTS, require, sha
from storage_readback import compare


def checksum(value):
    return hashlib.sha256(value).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def stats(values):
    values = sorted(values)
    return dict(min=values[0], median=statistics.median(values), p95=values[math.ceil(len(values)*.95)-1],
                max=values[-1], count=len(values))


def sequence(path, step, host, *, system_manager=False):
    text = path.read_text()
    require("CONTINUITY_FAILED" not in text and "--print-approval" not in text and "LAB_REVIEW" not in text and
            "Startup finished in" in text and "/dev/root / ext4" in text and "/dev/vdb /work ext4 ro" in text and
            " tmpfs " not in text and " /dev/shm " not in text and " /tmp " not in text and
            text.count("CONTINUITY_PASS ") == int(step != 4), "guest startup or mounts")
    rows = [json.loads(s[9:]) for s in text.splitlines() if s.startswith("EVIDENCE ")]
    require(rows[0]["arch"] == host and rows[0]["step"] == step, "wrong guest")
    items = [r.get("body",r) for r in rows]
    names = [r["event"] for r in items]
    sample = ["VERIFIED", "MANAGED_SAMPLE"]
    successes = [r for r in items if r["event"] == "MANAGED_SAMPLE"]
    if system_manager:
        lines = text.splitlines()
        identities = "SYSTEM_IDS observer=0/0 alert-inbox=24005/24004 alert-relay=24004/24004"
        require(lines.count("SYSTEM_MANAGER PID=1 ext4=1") >= len(successes) > 0 and
                lines.count(identities) == len(successes) == text.count("SYSTEM_IDS "), "PID 1 or unit credentials")
        marker = "GUEST_OOM leaf=16777216 oom_kill=1"
        require(lines.count(marker) == text.count("GUEST_OOM ") == int(step == 4), "guest OOM evidence")
        if step == 4:
            require(text.index('"event":"MANAGED_SAMPLE"') < text.index(marker) <
                    text.index('"event":"CUT_NOW"'), "wrong crash sequence")
    if step == 6:
        a = sum(s["generation"] == 1 for s in successes)
        b = len(successes)-a
        require(a >= 1 and b >= 2, "missing observations on one side of rotation")
        expected = ["BOOT","ACTIVATING"] + sample*a + ["ACTIVATING"] + sample*b + ["STOPPED","FINAL"]
    elif step == 4:
        expected = ["BOOT",*sample,"CUT_NOW"]
    else:
        expected = ["BOOT","BLOCKED","DELIVERED","RECOVERED_READ","ARCHIVE",*sample,
                    "BLOCKED","DELIVERED","OFFLINE","FINAL"]
    require(names == expected, f"unexpected lifecycle in {path}")
    for previous, row in zip(items, items[1:]):
        if row["event"] == "MANAGED_SAMPLE":
            require(previous["last_verified_attempt"] == row["receipt"]["attempt_id"] and
                    previous["generation"] == row["generation"] and previous["sequence"] == row["sequence"]
                    and previous["boot"] == row["boot"] == rows[0]["boot"], "wrong verified attempt")
    return items


def reconcile(args, host, release):
    from robot_state.unattended import CODE, ROTATION, SCHEMA, encode
    from robot_state.commission import verify_receipt
    folder = args.run / host
    suite, root = folder/"suite.ext4", folder/"root.ext4"
    evidence = read(folder/"service-review.json")
    seal = read(folder/"initial.json")
    code = args.sdk/"platform/robot_state"
    # Check closed disks before interpreting any audit or boot records. An
    # earlier failure survives a later cache refill. Quarantine the run.
    def checked(image):
        return compare(image, image.with_suffix(".inconsistent"))["sha256"]

    storage = checked(root)
    require(checked(suite) == seal["suite"], "service disk changed")
    for name, value in evidence["code"].items():
        require(name in CODE and sha(code/name) == value == checksum(disk(suite,"platform/robot_state/"+name)),
                "service client differs")
    require(set(evidence["code"]) == set(CODE) and
            sha(code/"examples/unattended/wros-observer.service") == evidence["service"] ==
            checksum(disk(suite,"units/wros-observer.service")) and
            sha(code/"delivery.py") == evidence["relay"] == checksum(disk(suite,"platform/robot_state/delivery.py"))
            and checksum(disk(suite,"manager/usr/lib/systemd/systemd")) == evidence["manager"], "systemd inputs")
    apps = evidence.get("alerts", {})
    inbox = "run/inbox/"
    if apps:
        expected = {"platform/robot_state/delivery_service.py": code / "delivery_service.py"}
        for name in ("wros-alert-inbox.service", "wros-alert-relay.service", "wros-observer.service.d/delivery.conf"):
            expected["units/" + name] = code / "examples/unattended" / name
        require(set(apps) == set(expected) and all(apps[k] == sha(v) == checksum(disk(suite, k))
                                                    for k, v in expected.items()), "service template changed")
        log = disk(root, "run/alert.log")
        require(log.count(b"ALERT_READY") >= 4 and b"DELIVERY_UNCONFIRMED" not in log, "alert units not ready")
        inbox = "var/lib/wros/inbox/queue/"
    raw = disk(root, "etc/wros/observer.json")
    require(raw == disk(suite,"rotation.json") and evidence["pin"] ==
            checksum(encode([ROTATION,"/etc/wros/observer.json",checksum(raw)])) ==
            disk(suite,"rotation.pin").decode(), "rotation pin")
    specs = json.loads(raw)
    require(specs["recover_read_to"] == "/run/archive" and specs["schema"] == ROTATION and
            len(specs["releases"]) == 2, "wrong recovery consent")
    plans = specs["releases"]
    for n, (approved, item) in enumerate(zip(release["releases"],plans),1):
        for name, expected in approved["artifacts"].items():
            require(checksum(disk(root,name)) == expected, f"{name} changed")
        require(item["plan"] == f"/work/release-{n}.json", "unexpected plan")
        content = disk(suite,f"release-{n}.json")
        config = json.loads(content)
        require(config["approval"] == approved["approval"] and config["manifest_sha256"] == approved["manifest"]
                and config["start_on_boot"] is True and config["alarm_uid"] == 24004 and config["max_risk"] == 6
                and config["interval_ms"] == evidence.get("interval_ms", 3000)
                and config["alarm_socket"] == ("/var/lib/wros/relay/notify.sock" if apps else "/run/notify.sock")
                and item["signer_sha256"] == approved["signer"] and
                item["pin"] == checksum(encode([SCHEMA,item["plan"],checksum(content),evidence["code"]])),
                "release binding")
    logs = [folder / f"boot-{i}.log" for i in (6,4,5)]
    system = evidence.get("system_manager", False) or getattr(args, "system_manager", False)
    if system:
        require(apps and disk(suite, "system-manager") == b"1"
                and disk(suite, "system_manager.py") ==
                (Path(__file__).parent / "observer_continuity/system_manager.py").read_bytes(),
                "system manager fixture mismatch")
    first, cut, last = [sequence(f, i, host, system_manager=system) for f,i in zip(logs,(6,4,5))]
    boots = [b[0]["boot"] for b in (first,cut,last)]
    require(len(set(boots)) == 3 and last[-1]["phase"] == "blocked", "expected offline hold")
    activations = [r for r in first if r["event"] == "ACTIVATING"]
    require([(a["generation"],a["approval"],a["signer"]) for a in activations] ==
            [(i,r["approval"],r["signer"]) for i,r in enumerate(release["releases"],1)], "rotation sequence")
    samples = [r for r in first+cut+last if r["event"] == "MANAGED_SAMPLE"]
    n = len(samples)
    counts = [sum(row["generation"] == i for row in samples) for i in (1,2)]
    require([r["generation"] for r in samples] == [1]*counts[0] + [2]*counts[1] and
            len({s["frame"] for s in samples}) == n and len({s["receipt"]["attempt_id"] for s in samples}) == n
            and [s["sequence"] for s in samples] == list(range(1,n)) + [n+1], "unaccounted observation")
    duration = evidence.get("minimum_seconds",0)
    span = None
    if duration:
        span = samples[-3]["monotonic_ns"] - samples[0]["monotonic_ns"]
        require(int(disk(suite,"minimum-observation-seconds")) == duration and span >= duration * 10**9
                and len({r["service_pid"] for r in samples[:-2]}) == 1, "insufficient service lifetime or restart")
    times = []
    for sample in samples:
        generation = sample["generation"]
        item = sample["receipt"]
        r = release["releases"][generation-1]
        role = r["role"]
        files = r["artifacts"]
        verify_receipt(item,attempt=item["attempt_id"],approval=r["approval"],profile="tesla-optimus-site-full@1.0.0",
                       vm_digest=files[f"bundle/{role}/guest.wasm"],provider_digest=files[f"bundle/{role}/provider"],
                       max_risk=6, runtime_digest=files["bin/runtime-"+role], engine="interpreter")
        require(r["starts"]*1000 <= item["started_unix_ms"] <= item["updated_unix_ms"] <= r["expires"]*1000 and
                item["updated_unix_ms"] < plans[generation-1]["expire_unix"]*1000 and
                (generation != 2 or item["started_unix_ms"] >= evidence["switch"]*1000) and
                item["manifest_sha256"] == r["manifest"] and item["cgroup"]["memory_max"] == 1610612736 and
                sample["resources"]["residual_groups"] == sample["resources"]["scratch_files"] == 0,
                "audit, clock or resource failure")
        times.append(item["updated_unix_ms"]-item["started_unix_ms"])
    saved = cut[-1]
    receipt = saved["receipt"]
    incident = saved["incident"]
    path = "run/archive/"+incident
    require(re.fullmatch("[0-9a-f]{32}", incident) and receipt == last[4]["receipt"] ==
            json.loads(disk(root,path+"/latest.json")) and receipt["status"] == "STARTED" and
            receipt["stage"] == "supervision" and receipt["approval_sha256"] == release["releases"][1]["approval"]
            and last[1]["incident"] == last[3]["archive"] == incident and
            last[3]["archived_attempt"] == receipt["attempt_id"], "lost interrupted observation")
    archived = json.loads(disk(root,path+"/journal.json"))
    require(archived["sha256"] == checksum(encode(archived["record"])) and
            archived["record"]["phase"] == "blocked" and archived["record"]["incident"] == incident,
            "missing blocked archive")
    listing = subprocess.check_output(["debugfs","-R","ls -p /"+path,root],stderr=subprocess.PIPE).decode()
    require(len(re.findall("/vm-[a-f0-9]{32}/",listing)) == 1, "missing quarantine")
    offline = last[-2]["receipt"]
    require(offline["status"] == "FAIL" and offline["stage"] == "supervision" and
            offline == json.loads(disk(root,"run/observer/latest.json")) and "platform peer" in offline["error"],
            "wrong offline failure")
    deliveries = []
    for pos, attempt in ((1,None),(7,offline["attempt_id"])):
        event = last[pos+1]["message"]
        key = event["event_id"]
        require(key == last[pos]["alarms"]["FAIL"] and re.fullmatch("[a-f0-9]{32}",key) and
                event["event"] == "FAIL" and event["attempt_id"] == attempt and
                event == json.loads(disk(root,inbox+key+".json")), "recipient mismatch")
        deliveries.append(key)
    journal = json.loads(disk(root,"run/observer/journal.json"))
    j = journal["record"]
    require(journal["sha256"] == checksum(encode(j)) and j["pin"] == evidence["pin"] and j["generation"] == 2
            and j["passed"] == n and j["phase"] == "blocked" and j["resolved"] == 1 and j["sequence"] == n+2
            and j["last_resolution"]["archived_attempt"] == receipt["attempt_id"]
            and [h["receipt"] for h in j["history"]] == [s["receipt"] for s in samples[-3:]], "final journal")
    log = disk(root,"run/service.log").decode(errors="replace")
    phases = {}
    for attempt, phase, elapsed in re.findall(r"INFO deployment phase ([a-f0-9]{32}) (\w+) elapsed_us=(\d+)",log):
        phases.setdefault(attempt,{})[phase] = int(elapsed)
    commits = re.findall(r"INFO deployment commit ([a-f0-9]{32}) (\w+) (\w+) elapsed_us=(\d+) persisted=true",log)
    attempts = [s["receipt"]["attempt_id"] for s in samples]
    require("persisted=false" not in log and "--print-approval" not in log, "failed audit or reapproval")
    phase_metrics = {stage:stats([phases[a][stage] for a in attempts if stage in phases.get(a,{})])
                     for stage in sorted({s for phase in phases.values() for s in phase})}
    detail = [dict(attempt=a,ms=t,phase_us=phases.get(a,{}),commits_us=[int(us) for k,_,_,us in commits if k==a])
              for a,t in zip(attempts,times)]
    require(checked(root) == storage and checked(suite) == seal["suite"], "disk changed during audit")
    return dict(host=host, boots=boots, system_manager=system, successful=n, per_generation=counts, interrupted=receipt["attempt_id"],
                offline=offline["attempt_id"], delivered=deliveries, duration_ns=span, schedule=evidence,
                deployment_ms=stats(times), phase_us=phase_metrics, storage=storage,
                suite=seal["suite"], journal=journal["sha256"], logs=[sha(p) for p in logs], timings=detail,
                resources={k:stats([r["resources"][k] for r in samples])
                           for k in ("rss_kib","descriptors","journal_bytes","disk_free")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("sdk","reviews","run","output"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--host", choices=HOSTS)
    parser.add_argument("--system-manager", action="store_true", help="require PID 1, unit identities and isolated OOM evidence")
    args = parser.parse_args()
    sys.path.insert(0,str(args.sdk/"platform"))
    approvals = read(args.reviews)
    results = []
    for host in HOSTS:
        if not args.host or host == args.host:
            row = reconcile(args,host,approvals[host])
            results.append(row)
            print(host, row["successful"], row["per_generation"], row["deployment_ms"],flush=True)
    for values in ([k for r in results for k in r["boots"]], [k for r in results for k in r["delivered"]],
                   [k for r in results for k in [r["interrupted"],r["offline"]]+[s["attempt"] for s in r["timings"]]]):
        require(len(values) == len(set(values)), "duplicate identity")
    args.output.write_text(json.dumps(dict(review_sha256=sha(args.reviews),results=results),indent=2)+"\n")
