"""Assemble a local, allowlisted evidence ZIP after closing and reconciling all guest disks.

Run in the private lab directory. Never include a signing key, the writable
guest disks, complete spools, captured memory blocks or an unreviewed file tree.
"""
import argparse
import json
import os
import re
from pathlib import Path
import zipfile

from storage_readback import compare
from verify_observer_evidence import HOSTS, PAIRS, SUITES, complete, digest, require, verify

TESTS = ("qemu_observer_continuity.py", "qemu_observer_rotation.py", "review_observer_rotation.py",
         "verify_observer_baseline.py", "verify_observer_rotation.py", "storage_readback.py",
         "test_storage_readback.py", "verify_observer_evidence.py", "paired_observer_releases.py",
         "package_observer_evidence.py", "observer_continuity/bench.py", "observer_continuity/check_heap.py",
         "observer_continuity/managed.py", "observer_continuity/power_cut.py", "observer_continuity/init.sh",
         "observer_continuity/system-setup.sh", "observer_continuity/test_identity.py")
LOGS = ("completed-debug", "completed-release", "final-build", "final/issue", "final/results",
        "rejected.jsonl", "x86-hold-timings.txt", "x86-hold-receipt.json", "parallel-release", "parallel-debug", "historical-check", "historical-armhf", "release", "debug", "build", "sdk", "sdk314", "delivery314", "rotation314", "storage-unit",
        "elf-hotspots.csv", "profile1-hotspots.csv", "sar-pressure", "sar-disk", "pci-health", "attr",
        "ext4", "kernel", "media.json", "storage-pair", "heap.jsonl", "load.jsonl", "kvm-sched.jsonl",
        "historical-extent", "triage", "cold", "replay-arm-2", "b-failure.json", "arm-failure.json",
        "observed-arm-switch.json", "observed-armhf-17.json", "failed-armhf", "failed-arm", "failed-arm-switch",
        "check-commissioned", "failed-pair-check", "freeze2", "first-read-prior", "cgroup-final",
        "peak-live", "control-compression", "control-compression-err", "post-review.jsonl", "post-check", "verify-unit-path", "verify-units", "cross-history", "cross-armhf", "second-hour-check-armhf", "old-release-check-armhf", "extra-history", "retained-history", "retention", "record-length", "dir-extents", "elf-collect", "profile1-profile.log", "additional-history", "additional-armhf", "final/paired", "final/reconciliation",
        "final/disks-preparation", "final/disks-repeat", "final/disks-reverse", "final/hour-aarch64",
        "attempt-metrics.json", "archive-rejection-tests", "storage-readback-coverage")
VARIANTS = ("twins", "twins-reverse", "disks", "disks-reverse")


def export_closed(work):
    """Export only the observed receipt, journal and inbox items on stopped, reconciled disks."""
    from verify_guest_sessions import disk
    from storage_readback import save
    review = json.loads((work/"qualified-review0.json").read_bytes())
    require(tuple(r["host"] for r in review["results"]) == HOSTS, "incomplete closed set")
    for report in review["results"]:
        folder = work/"qualified"/report["host"]
        root = folder/"root.ext4"
        trials = [json.loads(s[9:]) for s in (folder/"boot-5.log").read_text().splitlines()
                  if s.startswith("EVIDENCE ")]
        incidents = [r["incident"] for r in trials if r["event"] == "ARCHIVE"]
        require(len(incidents) == 1 and len(report["delivered"]) == 2 and
                all(re.fullmatch("[a-f0-9]{32}", v) for v in incidents + report["delivered"]), "bad incident")
        archive = "run/archive/"+incidents[0]+"/"
        items = {"service.log":"run/service.log", "alert.log":"run/alert.log",
                 "journal.json":"run/observer/journal.json", "latest.json":"run/observer/latest.json",
                 "archive-latest.json":archive+"latest.json", "archive-journal.json":archive+"journal.json"}
        items.update({f"inbox-{i}.json":"var/lib/wros/inbox/queue/"+k+".json"
                      for i,k in enumerate(report["delivered"])})
        data = {key:disk(root, path) for key,path in items.items()}
        require(compare(root, root.with_suffix(".inconsistent"))["sha256"] == report["storage"],
                "closed disk changed after audit")
        out = folder/"closed"
        out.mkdir(mode=0o700, exist_ok=True)
        for name, body in data.items():
            require(body, "empty closed evidence")
            target = out/name
            if not target.exists():
                save(target, body)
            require(compare(target, target.with_suffix(".inconsistent"))["sha256"] == digest(body),
                    "inconsistent closed evidence")


def collect(args):
    work, log = args.work, args.logs
    sdk = args.sdk / "platform/robot_state"
    files = {}

    def add(target, src=None):
        require(target not in files and ".." not in Path(target).parts and not target.startswith("/"), "bad key")
        path = work/target if src is None else src
        require(path.is_file() and not path.is_symlink(), "missing evidence " + target)
        files[target] = path

    def suite(name, single=False):
        add(name + ("-review2.json" if single else "-review0.json"))
        for arch in HOSTS[:1] if single else HOSTS:
            for step in (6, 4, 5):
                add(f"{name}/{arch}/boot-{step}.log")
            if name == "qualified":
                for filename in ("service.log", "alert.log", "journal.json", "latest.json", "archive-latest.json",
                                 "archive-journal.json", "inbox-0.json", "inbox-1.json"):
                    add(f"{name}/{arch}/closed/{filename}")
            for filename in ("service-review.json", "initial.json"):
                add(f"{name}/{arch}/{filename}")
            for filename in ("release-1.json", "release-2.json", "rotation.json"):
                add(f"{name}/{arch}/stage/{filename}")

    for k in ("approved-final.json", "approved.json", "approved-old.json", "baseline20.json", "incident.json",
              "discrepancy1/timeline.json", "discrepancy1/cold.json", "discrepancy1/details.json",
              "discrepancy2/full-comparison.json", "incident-arm.json", "replay/arm.bin", "campaign.json"):
        add(k)
    add("previous-long.json", Path(__file__).resolve().parents[2]/"documents/runtime/observer-continuity-1215/final-long.json")
    add("incident-patterns.json", work/"post-patterns.json")
    for k in ("cross-match.json", "cross-armhf-match.json", "extra-match.json", "retained-match.json", "armhf-match.json", "replay/armhf.bin", "historic-match.json"):
        if (work/k).exists():
            add(k)
    for arch in HOSTS:
        for step in (1, 2, 3):
            add(f"endurance20/{arch}/boot-{step}.log")
    for name in SUITES:
        suite(name, name in PAIRS)
    for variant in VARIANTS:
        for side in ("before", "after"):
            suite(variant+"/"+side, True)
    for arch in HOSTS:
        for k in ("serial.log", "signed.readback"):
            add(f"final-rollout/{arch}/final-fleet-0/{k}")
        add(f"logs/final/service-{arch}", log/"final"/("service-"+arch))
        add(f"logs/final/restart-{arch}", log/"final"/("restart-"+arch))
        add(f"logs/final/close-{arch}", log/"final"/("close-"+arch))
        add(f"logs/final/issue-{arch}", log/"final"/("issue-"+arch))
        add(f"logs/final-build-{arch}", log/("final-build-"+arch))
    for name in LOGS:
        add("logs/"+name, log/name)
    for f in sorted((work/"quarantine").rglob("boot-*.log")):
        if f.name in ("boot-6.log", "boot-4.log", "boot-5.log"):
            add(f.relative_to(work).as_posix(), f)
    add("pre-fix/hour-review2.json", work/"hour-review2.json")
    add("pre-fix/commission.py", work/"original-sdk/platform/robot_state/commission.py")
    for filename in ("service-review.json", "initial.json", "stage/rotation.json",
                     "stage/release-1.json", "stage/release-2.json"):
        add("pre-fix/hour/armhf/"+filename, work/"hour/armhf"/filename)
    for prefix in ("hour", "io", "io-reverse"):
        for f in sorted((work/prefix).rglob("boot-*.log")):
            add("pre-fix/"+f.relative_to(work).as_posix(), f)
    for name in ("triage-post.py", "post-review.py", "compress-controls.py", "campaign.py", "seal-final", "cross-history.py", "cross-armhf.py", "detached-hour", "start-service", "hour-qualified-origin", "extra-history.py", "retained-history.py", "retention.py", "readback-coverage.py", "directory-entry.py", "additional-history.py", "additional-armhf.py", "historical-armhf.py", "historical-check.py",
                 "final-build", "final-issue.py", "final-hour", "final-io", "close-final", "monitor",
                 "triage-next.py", "clone-evidence.py", "final-validate.py", "reject-altered.py",
                 "initial_one_click.rs", "initial_receipt.rs", "profile1-launch.sh"):
        add("source/run/"+name, work/name)
    for name in ("four-patterns.json", "six-patterns.json", "all-patterns.json", "discrepancy6/full-comparison.json"):
        add(name)
    for path in sorted(work.rglob("first-read.json")):
        if path.parent.name.endswith(("inconsistent","discrepancy2")):
            add(path.relative_to(work).as_posix(), path)
    for path in sorted(work.glob("memory-*/facts.json")):
        add(path.relative_to(work).as_posix(), path)
    for name in TESTS:
        add("source/lab/" + name, Path(__file__).parent/name)
    for name in ("audit.rs", "cgroup.rs", "supervisor.rs", "one_click.rs", "deployment_receipt.rs", "deployment_approval.rs"):
        add("source/deployer/" + name, args.deployer/"src"/name)
    code = json.loads((work/"qualified-review0.json").read_bytes())["results"][0]["schedule"]["code"]
    from robot_state.unattended import CODE
    require(set(CODE) == set(code), "wrong client sources")
    for name in (*CODE, "delivery.py", "delivery_service.py", "tests/test_rotation.py", "tests/test_delivery.py",
                 "UNATTENDED.zh.md", "ROTATION.zh.md", "examples/unattended/rotation.json",
                 "examples/unattended/wros-observer.service", "examples/unattended/wros-observer.service.d/delivery.conf",
                 "examples/unattended/wros-alert-relay.service", "examples/unattended/wros-alert-inbox.service"):
        add("source/robot_state/"+name, sdk/name)
    return files


def bundle(args):
    files = collect(args)
    sha = {}
    archive = args.output
    require(not archive.exists(), "use a new evidence file")
    with archive.open("xb") as stream:
        with zipfile.ZipFile(stream, "w") as out:
            def write(key, data):
                entry = zipfile.ZipInfo(key)
                entry.external_attr = 0o100600 << 16
                out.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=3)
                sha[key] = digest(data)

            for key, path in sorted(files.items()):
                data = path.read_bytes()
                require(not re.search(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY", data),
                        "unexpected private material in " + key)
                write(key, data)
            summary = complete(lambda k:files[k].read_bytes())
            write("summary.json", (json.dumps(summary, indent=2)+"\n").encode())
            write("SHA256SUMS", "".join(f"{v}  {k}\n" for k, v in sorted(sha.items())).encode("ascii"))
        stream.flush()
        os.fsync(stream.fileno())
    seal = compare(archive, archive.with_suffix(".inconsistent"))["sha256"]
    require(verify(archive) == summary, "evidence changed")
    require(compare(archive, archive.with_suffix(".inconsistent"))["sha256"] == seal, "archive changed during audit")
    print(seal, archive.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("work", "logs", "sdk", "deployer", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    os.umask(0o077)
    parser.add_argument("--export-closed", action="store_true", help="export receipts from reconciled disks first")
    args = parser.parse_args()
    if args.export_closed:
        export_closed(args.work)
    bundle(args)
