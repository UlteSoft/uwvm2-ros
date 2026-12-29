"""Verify unattended observer boots, signed evidence and local alarm acknowledgements.

The test director changes the timestamp on a simulated joint state for each
sample. This verifier cannot establish physical device identity or downstream
notification of a human operator. It needs the retained private QEMU disks.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys

from verify_industrial_deployment import HOSTS, require, sha
from verify_guest_sessions import disk
from verify_guest_storage import direct


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def on_disk(image, name):
    return json.loads(disk(image, name))


def events(image):
    rows = [json.loads(line) for line in disk(image, "run/relay.jsonl").splitlines()]
    for r in rows:
        require(r["schema"] == "wros-observer-alert/1" and r["profile"] == "tesla-optimus-site-full@1.0.0"
                and r["hardware_id"] == "robot" and r["site_uid"] == 24003 and r["event"] in ("PROBE", "FAIL")
                and re.fullmatch("[a-f0-9]{32}", r["event_id"]), "unexpected alarm relay packet")
    require(len({r["event_id"] for r in rows}) == len(rows), "duplicate alarm event")
    return rows


def validity(lab, batch, host):
    manifests = [json.loads(x)["manifest"] for x in (lab / "logs" / (batch + "-" + host)).read_text().splitlines()
                 if x.startswith('{"status":"VERIFIED"')]
    manifest, = manifests
    require(manifest["algorithm"] == "ES384" and manifest["module_id"] == "main", "unexpected signing policy")
    return manifest["not_before"], manifest["not_after"]


def expired(lab, root, host):
    """This earlier positive test was stopped by signature expiration.
    Reconcile the failure record independently. Do not count the boot as a pass.
    """
    folder = root / host
    image = folder / "root.ext4"
    receipt = on_disk(image, "run/observer/latest.json")
    journal = on_disk(image, "run/observer/journal.json")["record"]
    approval = read(folder / "build.json")["approval"]
    original, = [r for r in read(lab / "proof/restored-signed.json") if r["host"] == host]
    deadline = validity(lab, "relocated", host)[1]
    require(approval == original["approval"] == receipt["approval_sha256"]
            and digest(disk(image, "bundle/abi-0-0/guest.wasm")) == original["signed"]
            and receipt["status"] == "FAIL" and receipt["stage"] == "verification"
            and "POL_004" in receipt["error"] and receipt["started_unix_ms"] > deadline * 1000
            and journal["phase"] == "blocked" and journal["passed"] == 0 and not journal["history"],
            "missing evidence for expired module")
    probe, failure = events(image)
    require(probe["event"] == "PROBE" and failure["event"] == "FAIL" and
            journal["alarms"] == {"PROBE": probe["event_id"], "FAIL": failure["event_id"]} and
            failure["attempt_id"] == receipt["attempt_id"], "missing expiry alarm acknowledgement")
    return dict(not_after=deadline, receipt=receipt, alarm=failure["event_id"], log=sha(folder / "boot-1.log"))


def boot_log(path, step, count, host):
    lines = path.read_text(errors="strict").splitlines()
    require(lines.count(f"CONTINUITY_PASS {step}") == int(step != 4) and "CONTINUITY_FAILED" not in lines and
            not any("APPROVAL observer=" in line or
                    "--print-approval" in line.replace("review --print-approval", "")
                    for line in lines),
            f"unexpected boot or approval regeneration: {path}")
    rows = [json.loads(line[9:]) for line in lines if line.startswith("EVIDENCE ")]
    expected = ["BOOT"]
    if step == 1:
        expected += ["CONCURRENT_REFUSED"]
    if step == 3:
        expected += ["HELD"]
    if step == 5:
        expected += ["HELD", "RECOVERED", "QUARANTINE_REQUIRED"]
        require(any("observer scratch contains unreviewed remnants" in s for s in lines),
                "release before isolation was not refused")
    expected += ["SAMPLE"] * count + ["DRAIN_REQUESTED", "DRAINED"]
    if step == 2:
        expected += ["HELD", "DEPLOY_FAIL", "HELD", "DEPLOY_FAIL", "HELD", "INTERRUPTED"]
    expected += ["CUT_NOW" if step == 4 else "FINAL"]
    require([r["event"] for r in rows] == expected and rows[0]["step"] == step and rows[0]["arch"] == host,
            f"unexpected lifecycle: {path}")
    if step == 4:
        require(lines[-1].startswith("EVIDENCE ") and not any("Power down" in s for s in lines),
                "ordinary shutdown in power cut test")
    else:
        require(rows[-1]["phase"] == ("pending" if step == 2 else "ready") and
                rows[-1]["step"] == step, "wrong final phase")
    attempts = [line.split()[-1] for line in lines if line.startswith("INFO deployment attempt ")]
    require(attempts == [r["receipt"]["attempt_id"] for r in rows if "receipt" in r
                         and r["event"] != "RECOVERED"], "unaccounted launch")
    require(sum("delivered a validated observation" in s for s in lines) == count and
            sum("generation 1 started with PID" in s and "no motion authority" in s for s in lines) == count + (step == 4) and
            sum("generation 1 exit exit status: 0" in s for s in lines) == count and
            sum("oom 0, oom_kill 0, oom_group_kill 0; tasks: max 0" in s for s in lines) == count,
            "guest or driver lifecycle evidence missing")
    if step == 1:
        require(any("journal is busy" in s for s in lines), "concurrent invocation was not refused")
    return rows


def check_receipts(args, entry, config, boots):
    from robot_state.commission import verify_receipt
    before, after = validity(args.lab, args.batch, entry["host"])
    for boot in boots:
        for r in (row for row in boot if row["event"] == "SAMPLE"):
            item = r["receipt"]
            verify_receipt(item, attempt=item["attempt_id"], approval=entry["approval"], profile=config["profile"],
                           vm_digest=entry["signed"], provider_digest=entry["driver"], max_risk=config["max_risk"],
                           runtime_digest=entry["runtime"], engine="interpreter")
            require(item["manifest_sha256"] == entry["manifest"] and r["boot"] == boot[0]["boot"] and
                    before * 1000 <= item["started_unix_ms"] <= item["updated_unix_ms"] <= after * 1000 and
                    item["cgroup"]["memory_max"] == 1610612736 and not item["dds_links"] and
                    item["vms"][0]["imports_count"] == 7 and item["vms"][0]["permissions_count"] == 6,
                    "wrong authority, clock window or cgroup")
    return after


def check_cut(boots, root, entry):
    lost = boots[0][-1]
    held, recovered, quarantine = boots[1][1:4]
    receipt = lost["receipt"]
    require(lost["incident"] == held["incident"] == recovered["incident"] == quarantine["incident"]
            and held["label"] == "power_loss" and held["reason"] == "interrupted"
            and lost["receipt"] == recovered["receipt"] and re.fullmatch("[a-f0-9]{64}", lost["request"])
            and receipt["status"] == "STARTED" and receipt["stage"] == "supervision"
            and receipt["approval_sha256"] == entry["approval"], "interrupted audit was not recovered")
    retained, = recovered["remnants"]
    require(re.fullmatch("vm-[a-f0-9]{32}", retained), "unexpected remaining files")
    listing = subprocess.check_output(["/usr/sbin/debugfs", "-R", "ls -p /run/retained-after-cut", root],
                                      stderr=subprocess.PIPE).decode()
    require(any(line.split("/")[5] == retained for line in listing.splitlines() if line.startswith("/")),
            "post-cut scratch was not retained on disk")
    return [held], [receipt], dict(request_sha256=lost["request"], quarantined=retained)


def review(args, entry):
    from robot_state.unattended import CODE, SCHEMA, encode
    host = entry["host"]
    folder = args.run / host
    root, suite = folder / "root.ext4", folder / "suite.ext4"
    build = read(folder / "build.json")
    require(build["arch"] == host and build["approval"] == entry["approval"] and
            build["source"] == entry["disk_sha256"] and build["suite"] == sha(suite) == direct(suite),
            "changed source or test suite")
    raw = disk(suite, "service.json")
    config = json.loads(raw)
    code = {name: digest(disk(suite, "platform/robot_state/" + name)) for name in CODE}
    require(code == {n: sha(args.sdk / "platform/robot_state" / n) for n in CODE},
            "tested SDK differs from checkout")
    pin = digest(encode([SCHEMA, "/work/service.json", digest(raw), code]))
    require(build["pin"] == pin == disk(suite, "reviewed.pin").decode().strip() and
            config["approval"] == entry["approval"] and config["manifest_sha256"] == entry["manifest"] and
            config["retain_successes"] == 3 and config["start_on_boot"] is True and config["alarm_uid"] == 24004,
            "service policy changed")
    for name, key in (("bin/runtime-signed", "runtime"), ("bin/wros-deployer", "deployer"),
                      ("bundle/abi-0-0/deployment.xml", "manifest"), ("bundle/abi-0-0/guest.wasm", "signed"),
                      ("bundle/abi-0-0/provider", "driver"), ("bundle/abi-0-0/rights.xml", "rights")):
        require(digest(disk(root, name)) == entry[key], f"{host} {name} changed")
    require(entry["deployer"] == sha(args.deployer / host / "wros-deployer"), "deployer digest differs")
    expected = build["cycles"]
    duration = build.get("minimum_seconds", 0)
    if duration:
        require(not args.power_cut and duration > 0 and int(disk(suite, "minimum-seconds")) == duration,
                "unexpected soak duration")
        n = sum(line.startswith('EVIDENCE {"event":"SAMPLE"') for line in (folder / "boot-1.log").read_text().splitlines())
        require(n >= expected, "insufficient long-running samples")
        expected = n
    cut = args.power_cut
    steps = [(4, 2), (5, 1)] if cut else [(1, expected), (2, 2), (3, 1)]
    require(not cut or expected == 2, "power-cut baseline differs")
    logs = [folder / f"boot-{i}.log" for i, _ in steps]
    boots = [boot_log(path, i, n, host) for path, (i, n) in zip(logs, steps)]
    ids = [boot[0]["boot"] for boot in boots]
    finals = [r[-1]["passed"] for r in boots if r[-1]["event"] == "FINAL"]
    require(len(set(ids)) == len(steps) and all(r[0]["pin"] == pin for r in boots) and
            finals == ([3] if cut else [expected, expected + 2, expected + 3]), "boot state continuity")
    samples = [r for boot in boots for r in boot if r["event"] == "SAMPLE"]
    total = 3 if cut else expected + 3
    holds = 1 if cut else 4
    require(len(samples) == len({r["frame"] for r in samples}) == total and
            [r["sequence"] for r in samples] == list(range(1, total)) + [total + holds], "stale or missing frame")
    if duration:
        require(samples[expected-1]["monotonic_ns"] - samples[0]["monotonic_ns"] >= duration * 10**9,
                "observed duration too short")
        require(all(r["resources"]["scratch_files"] == r["resources"]["residual_groups"] == 0 for r in samples),
                "residual resources")
    after = check_receipts(args, entry, config, boots)
    if cut:
        faults, failures, cut_info = check_cut(boots, root, entry)
    else:
        cut_info = None
        faults = [r for boot in boots for r in boot if r["event"] == "HELD"]
        require([r["label"] for r in faults] == ["changed_rights", "offline", "alarm_unavailable", "interrupted"]
                and faults[3]["incident"] == boots[1][-2]["incident"] and
                len({r["incident"] for r in faults}) == 4 and faults[2]["alarms"] == {"FAIL": None}, "holds")
        failures = [r["receipt"] for r in boots[1] if r["event"] == "DEPLOY_FAIL"]
        require([r["stage"] for r in failures] == ["approval", "supervision"] and
                all(r["status"] == "FAIL" for r in failures) and
                failures[0]["approval_sha256"] != entry["approval"] == failures[1]["approval_sha256"] and
                "platform peer" in failures[1]["error"], "unexpected failure stages")
    relay = events(root)
    lookup = {item["event_id"]: item for item in relay}
    expected_relay = ["PROBE"] * (total-1) + ["PROBE", "FAIL"] * (1 if cut else 3) + ["PROBE"]
    require([x["event"] for x in relay] == expected_relay
            and all(lookup[r["probe"]]["event"] == "PROBE" for r in samples), "alarm/attempt mismatch")
    for i in ((0,) if cut else (0, 1, 3)):
        failure = lookup[faults[i]["alarms"]["FAIL"]]
        require(failure["event"] == "FAIL" and
                failure["attempt_id"] == (failures[i]["attempt_id"] if not cut and i < 2 else None), "unacknowledged incident")
    state = on_disk(root, "run/observer/journal.json")
    journal = state["record"]
    require(state["sha256"] == digest(encode(journal)) and journal["phase"] == "ready"
            and journal["pin"] == pin and journal["resolved"] == holds and journal["passed"] == total
            and journal["sequence"] == total + holds and journal["boot"] == ids[-1]
            and [h["receipt"] for h in journal["history"]] == [s["receipt"] for s in samples[-3:]]
            and on_disk(root, "run/observer/latest.json") == samples[-1]["receipt"], "journal drift")
    root_hash = sha(root)
    require(root_hash == direct(root), "unmounted disk read mismatch")
    times = sorted(r["receipt"]["updated_unix_ms"] - r["receipt"]["started_unix_ms"] for r in samples)
    return dict(host=host, successful=len(samples), boot_ids=ids, approval=entry["approval"], service_pin=pin,
                deployer=entry["deployer"], source=entry["disk_sha256"], runtime=entry["runtime"],
                sdk=code, image=root_hash, suite=build["suite"], logs=[sha(p) for p in logs],
                not_after=after, journal_sha256=state["sha256"], retained=len(journal["history"]),
                deployment_ms=dict(min=times[0], median=statistics.median(times), max=times[-1]),
                incidents=faults, failures=failures, cut=cut_info, relay_events=len(relay),
                expiry=expired(args.lab, args.expired, host), samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("lab", "run", "expired", "sdk", "reviews", "deployer", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--power-cut", action="store_true")
    parser.add_argument("--host", choices=HOSTS, help="debug one ABI only")
    args = parser.parse_args()
    sys.path.insert(0, str(args.sdk / "platform"))
    reviews = read(args.reviews)
    require(len(reviews) == len(HOSTS) and {r["host"] for r in reviews} == set(HOSTS), "expected five reviews")
    rows = []
    for entry in reviews:
        if not args.host or args.host == entry["host"]:
            checked = review(args, entry)
            print(checked["host"], checked["successful"], "verified", flush=True)
            rows.append(checked)
    attempts = [x["attempt_id"] for r in rows for x in
                [s["receipt"] for s in r["samples"]] + r["failures"] + [r["expiry"]["receipt"]]]
    require(len(set(attempts)) == len(attempts), "reused attempt")
    require(len({tuple(sorted(r["sdk"].items())) for r in rows}) == 1, "inconsistent SDK clients")
    if not args.host:
        for group in zip(*(row["samples"] for row in rows)):
            require(len({r["frame"] for r in group}) == 1, "different frame sequence across ABIs")
    args.output.write_text(json.dumps(dict(scope="local read-only lab", hosts=rows), indent=2) + "\n")


if __name__ == "__main__":
    main()
