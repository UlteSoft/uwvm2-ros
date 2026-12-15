"""Reconcile only the first, uninterrupted boot of a fixed-duration baseline.

Later negative tests and reboots are deliberately not included in the count.
This mode does not claim verification of the mutable final disk.
"""
import argparse
import json
import math
from pathlib import Path
import statistics
import sys

from verify_industrial_deployment import HOSTS, require, sha
from verify_observer_continuity import boot_log, check_receipts, read


def reconcile(args, review):
    host = review["host"]
    folder = args.run / host
    launch = read(folder/"build.json")
    log = folder/"boot-1.log"
    plan = read(folder/"service.json")
    total = sum(line.startswith('EVIDENCE {"event":"SAMPLE"') for line in log.read_text().splitlines())
    duration = launch["minimum_seconds"]
    require(duration >= args.minimum and total >= 2, "run too short")
    rows = boot_log(log,1,total,host)
    require(rows[0]["pin"] == launch["pin"] and launch["source"] == review["disk_sha256"] and
            launch["approval"] == review["approval"] == plan["approval"] and rows[-1]["passed"] == total and
            plan["start_on_boot"] is True, "wrong baseline release")
    check_receipts(args, review, plan, [rows])
    samples = [r for r in rows if r["event"] == "SAMPLE"]
    require([r["sequence"] for r in samples] == list(range(1,total+1)) and
            len({s["frame"] for s in samples}) == len({s["probe"] for s in samples}) == total,
            "duplicate or missing sample")
    span = samples[-1]["monotonic_ns"] - samples[0]["monotonic_ns"]
    require(span >= duration*10**9 and all(row["resources"]["residual_groups"] ==
            row["resources"]["scratch_files"] == 0 for row in samples), "duration or clean-up")
    releases = [r["receipt"] for r in samples]
    times = [r["updated_unix_ms"]-r["started_unix_ms"] for r in releases]
    worst = releases[times.index(max(times))]
    return dict(host=host, boot=rows[0]["boot"], successful=total, span_ns=span,
                attempts=[r["attempt_id"] for r in releases], source_sha256=launch["source"], log=sha(log),
                deployment_ms=dict(min=min(times),median=statistics.median(times),
                    p95=sorted(times)[math.ceil(.95*total)-1],max=max(times)),
                worst=worst["attempt_id"], start=worst["started_unix_ms"], end=worst["updated_unix_ms"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("lab", "run", "reviews", "sdk", "output"):
        parser.add_argument("--"+arg,type=Path,required=True)
    parser.add_argument("--batch",required=True)
    parser.add_argument("--minimum",type=int,required=True)
    args = parser.parse_args()
    sys.path.insert(0,str(args.sdk/"platform"))
    entries = [reconcile(args,r) for r in read(args.reviews)]
    require(len(entries)==len(HOSTS) and {r["host"] for r in entries} == set(HOSTS), "missing host")
    ids = [a for entry in entries for a in entry["attempts"]]
    require(len(ids)==len(set(ids)), "attempt counted twice")
    args.output.write_text(json.dumps(dict(scope="baseline first boot only",results=entries),indent=2)+"\n")
    print(len(ids),"independent verified observations")
