"""Portable cross-check of observer campaign reports. Python standard library only.

Use verify_observer_continuity.py for the separate, private-disk check.
The SHA-256 values here detect changed inputs relative to a trusted summary.
They do not sign reports or identify physical devices.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import statistics

HOSTS = ("x86_64", "i686", "aarch64", "armhf", "arm")
RUNS = {"final-short": (30, 5), "final-long": (96, 8), "final-cut": (2, 2)}
HOLD = ["changed_rights", "offline", "alarm_unavailable", "interrupted"]
PROFILE = "tesla-optimus-site-full@1.0.0"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique_fields(items):
    obj = dict(items)
    require(len(obj) == len(items), "duplicate JSON field")
    return obj


def load(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_fields)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def index(rows):
    values = {r["host"]: r for r in rows}
    require(len(rows) == len(HOSTS) and values.keys() == set(HOSTS), "expected one report for every ABI")
    return values


def serial(directory, report, steps):
    plan = load(directory / "service.json")
    build = load(directory / "build.json")
    pin = ["wros-observer-service/1", "/work/service.json", sha(directory / "service.json"), report["sdk"]]
    digest = hashlib.sha256(json.dumps(pin, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    require(digest == build["pin"] == report["service_pin"] and
            build["approval"] == plan["approval"] == report["approval"] and
            build["suite"] == report["suite"] and build["source"] == report["source"] and
            build["arch"] == report["host"] and plan["profile"] == PROFILE and
            plan["start_on_boot"] is True and plan["retain_successes"] == report["retained"] and
            plan["alarm_timeout_ms"] is None and plan["interval_ms"] == 3000, "different service plan")
    logs = [directory / f"boot-{i}.log" for i in steps]
    require([sha(p) for p in logs] == report["logs"], "serial log changed")
    evidence = []
    for log, boot in zip(logs, report["boot_ids"]):
        lines = log.read_text().splitlines()
        require(not any("CONTINUITY_FAILED" in s or "APPROVAL observer=" in s for s in lines),
                "unexpected failure or commissioning in operation")
        rows = [json.loads(s[9:], object_pairs_hook=unique_fields) for s in lines if s.startswith("EVIDENCE ")]
        require(rows[0]["boot"] == boot and rows[0]["pin"] == report["service_pin"], "wrong boot or pin")
        attempts = [s.split()[-1] for s in lines if s.startswith("INFO deployment attempt ")]
        require(attempts == [row["receipt"]["attempt_id"] for row in rows
                             if "receipt" in row and row["event"] != "RECOVERED"], "unexpected launch")
        evidence.extend(rows)
    if 4 in steps:
        lost, = [r for r in evidence if r["event"] == "CUT_NOW"]
        recovered, = [r for r in evidence if r["event"] == "RECOVERED"]
        held, = [r for r in evidence if r["event"] == "QUARANTINE_REQUIRED"]
        require(lost["incident"] == recovered["incident"] == held["incident"] and
                lost["request"] == report["cut"]["request_sha256"] and lost["receipt"] == recovered["receipt"]
                and recovered["remnants"] == [report["cut"]["quarantined"]], "interrupted handoff differs")
    else:
        require(sum(r["event"] == "CONCURRENT_REFUSED" for r in evidence) == 1, "concurrent service not refused")
    require([r for r in evidence if r["event"] == "SAMPLE"] == report["samples"] and
            [r for r in evidence if r["event"] == "HELD"] == report["incidents"] and
            [r["receipt"] for r in evidence if r["event"] in ("DEPLOY_FAIL", "CUT_NOW")] == report["failures"],
            "receipt or hold differs from serial evidence")


def check_observation(r, approval, not_after):
    vm, = r["vms"]
    provider, = r["drivers"]
    require(r["schema"] == "wros-deploy/2" and r["status"] == "PASS" and r["stage"] == "complete" and
            r["approval_sha256"] == approval["approval"] and r["manifest_sha256"] == approval["manifest"] and
            r["runtime_sha256"] == approval["runtime"] and r["require_signed"] is True and
            r["runtime_elf_verified"] is True and r["deployer_attestation_enforced"] is True and
            r["supervised"] is True and r["driver_elfs_verified"] == r["observations_verified"] == 1 and
            not r["security_warnings"] and r["dev_shm_present"] is False and r["run_shm_present"] is False and
            r["cgroup"]["memory_max"] == 1610612736 and r["cgroup"]["memory_swap_max"] == 0 and
            r["started_unix_ms"] <= r["updated_unix_ms"] <= not_after * 1000 and
            provider["sha256"] == approval["driver"] and provider["observation_delivered"] is True and
            provider["grant"] == f"driver/joint-state/{PROFILE}:read:/state" and
            vm["wasm_sha256"] == approval["signed"] and vm["exit_code"] == 0 and vm["seccomp_enforced"] is True
            and vm["engine"] == "interpreter" and vm["imports_count"] == 7 and vm["permissions_count"] == 6,
            "observation did not match the signed release or the read-only policy")


def summarize(directory, raw=None, sdk=None):
    files = {name: directory / (name + ".json") for name in ("renew2", *RUNS)}
    reviews = index(load(files["renew2"]))
    batches = {name: index(load(files[name])["hosts"]) for name in RUNS}
    baseline = batches["final-short"][HOSTS[0]]["sdk"]
    if sdk:
        require({n: sha(sdk / n) for n in baseline if Path(n).name == n} == baseline, "SDK differs")
    attempts, boots, incidents, alarms = [], [], [], []
    rows, frames = [], {}
    for host, review in reviews.items():
        require(review["language"] == "rust" and review["target"] == "wasm32" and
                review["profile"] + "@1.0.0" == PROFILE and review["engine"] == "interpreter",
                "unexpected commissioned guest")
        first = batches["final-short"][host]
        expiry = first["expiry"]
        old = expiry["receipt"]
        require(old["status"] == "FAIL" and old["stage"] == "verification" and "POL_004" in old["error"]
                and old["started_unix_ms"] > expiry["not_after"] * 1000, "expiry evidence missing")
        attempts.append(old["attempt_id"])
        alarms.append(expiry["alarm"])
        if raw:
            log = raw / "audit2" / host / "boot-1.log"
            require(sha(log) == expiry["log"] and "POL_004" in log.read_text() and
                    f'INFO deployment attempt {old["attempt_id"]}' in log.read_text(), "expiry log changed")
        resources, latency, gaps = [], [], []
        successful = {}
        for name, counts in RUNS.items():
            cut = name == "final-cut"
            report = batches[name][host]
            steps = (4, 5) if cut else (1, 2, 3)
            if raw:
                serial(raw / name / host, report, steps)
            require(all(report[k] == review[k] for k in ("approval", "runtime", "deployer"))
                    and report["source"] == review["disk_sha256"] and report["retained"] == 3
                    and report["sdk"] == baseline and report["expiry"] == expiry and
                    report["service_pin"] == first["service_pin"] and report["not_after"] == first["not_after"],
                    f"{host} {name} release drift")
            require(len(report["boot_ids"]) == len(steps) == len(report["logs"]), "incomplete boots")
            boots.extend(report["boot_ids"])
            n = counts[int(host in HOSTS[2:])]
            numbers = [n, 1] if cut else [n, 2, 1]
            samples = report["samples"]
            successful[name] = len(samples)
            faults = report["incidents"]
            require(sum(numbers) == report["successful"] == len(samples) == len({s["frame"] for s in samples})
                    and [s["boot"] for s in samples] ==
                    [boot for boot, count in zip(report["boot_ids"], numbers) for _ in range(count)]
                    and [s["sequence"] for s in samples] ==
                    list(range(1, len(samples))) + [len(samples) + len(faults)], "wrong sample continuity")
            require([x["label"] for x in faults] == (["power_loss"] if cut else HOLD), "missing incident")
            for fault in faults:
                incidents.append(fault["incident"])
                ack = fault["alarms"]["FAIL"]
                if fault["label"] == "alarm_unavailable":
                    require(ack is None, "unavailable relay claimed delivery")
                else:
                    alarms.append(ack)
            failed = report["failures"]
            if cut:
                require(re.fullmatch("vm-[0-9a-f]{32}", report["cut"]["quarantined"]) and
                        len(failed) == 1 and failed[0]["status"] == "STARTED" and
                        failed[0]["stage"] == "supervision" and failed[0]["approval_sha256"] == review["approval"],
                        "unaccounted in-flight read")
            else:
                require([(r["status"], r["stage"]) for r in failed] ==
                        [("FAIL", "approval"), ("FAIL", "supervision")] and
                        failed[0]["approval_sha256"] != review["approval"] == failed[1]["approval_sha256"],
                        "missing permission drift or offline rejection")
            attempts.extend(x["attempt_id"] for x in failed)
            for pos, sample in enumerate(samples):
                require(frames.setdefault(pos, sample["frame"]) == sample["frame"], "changed fixture sequence")
                item = sample["receipt"]
                check_observation(item, review, report["not_after"])
                attempts.append(item["attempt_id"])
                alarms.append(sample["probe"])
                latency.append(item["updated_unix_ms"] - item["started_unix_ms"])
                resources.append(sample["resources"])
                if pos and samples[pos - 1]["boot"] == sample["boot"]:
                    previous = samples[pos - 1]["receipt"]
                    gaps.append(item["started_unix_ms"] - previous["updated_unix_ms"])
            if name == "final-long":
                span = (samples[n-1]["monotonic_ns"] - samples[0]["monotonic_ns"]) / 1e9
        require(min(gaps) >= 3000, "observed shorter than configured polling interval")
        require(all(m["residual_groups"] == m["scratch_files"] == 0 for m in resources),
                "unclean post-success sample")
        metrics = {key: [min(m[key] for m in resources), max(m[key] for m in resources)]
                   for key in ("rss_kib", "descriptors", "journal_bytes", "journal_files", "disk_free")}
        rows.append(dict(host=host, successful=successful, total=sum(successful.values()),
                         interval_min_ms=min(gaps), long_first_to_last_seconds=round(span, 3),
                         deployment_ms=dict(min=min(latency), median=statistics.median(latency), max=max(latency)),
                         observed_ranges=metrics, clean_samples=len(resources)))
    for ids in (attempts, incidents, boots, alarms):
        require(len(set(ids)) == len(ids) and all(re.fullmatch("[a-f0-9]{32}", s.replace("-", "")) for s in ids),
                "missing or reused identifier")
    require(set(attempts).isdisjoint({x["attempt"] for x in reviews.values()}), "counted a commissioning run")
    successful = sum(row["total"] for row in rows)
    require((successful, len(attempts), len(boots), len(incidents)) == (336, 366, 40, 45), "incomplete campaign")
    return dict(scope="Laboratory read-only Rust wasm32 joint state, simulated source, local relay only",
                inputs={p.name: sha(p) for p in files.values()}, hosts=rows, successful=successful, boots=len(boots),
                distinct_attempts_including_expiry=len(attempts), holds=len(incidents), incidents_per_type={
                    **{label: 10 for label in HOLD}, "power_loss": 5}, expired_rejected_separate=5,
                relay_failure_acks_including_expiry=len(alarms) - successful,
                issuer="local unsigned test report")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--raw", type=Path, help="also compare with per-boot serial logs")
    parser.add_argument("--sdk", type=Path, help="also compare the robot_state client sources")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path)
    group.add_argument("--check", type=Path, help="compare with a previously trusted summary")
    args = parser.parse_args()
    summary = summarize(args.directory, args.raw, args.sdk)
    if args.check:
        require(load(args.check) == summary, "summary differs from evidence")
    else:
        args.output.write_text(json.dumps(summary, indent=2) + "\n")
    print(summary["boots"], "boots,", summary["successful"], "verified observations,", summary["holds"], "holds")


if __name__ == "__main__":
    main()
