"""Stage both x86_64 lab releases, then run their real KVM guests concurrently.

The switch and observation limits belong to the lab. Each side has a separate
reviewed deployment, guest disk, journal, site fixture and manager.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import time

from qemu_observer_rotation import setup, boot
from verify_industrial_deployment import require


def prepare(args, label):
    ns = argparse.Namespace(**vars(args))
    ns.reviews = getattr(args, label + "_reviews")
    ns.source = getattr(args, label + "_source")
    if args.compare_native:
        require(args.before_reviews == args.after_reviews and args.before_source == args.after_source
                and not args.direct_disks, "I/O comparison needs identical releases and default baseline disks")
        ns.native_aio = ns.direct_disks = label == "after"
    ns.output = args.output / label / "x86_64"
    ns.output.parent.mkdir(parents=True)
    root = ns.output / "root.ext4"
    suite = ns.output / "suite.ext4"
    setup(ns, root, suite)
    print(label, "PREPARED", flush=True)
    return ns, root, suite


def run(args):
    require(os.access("/dev/kvm", os.R_OK | os.W_OK), "requires KVM")
    require(args.interval_ms > 0 and args.switch_after > 0, "invalid lab activation delay")
    jobs = [prepare(args, label) for label in (("after", "before") if args.reverse else ("before", "after"))]
    schedules = [json.loads((j[0].output / "service-review.json").read_bytes()) for j in jobs]
    require(min(s["switch"] for s in schedules) > time.time(), "activation window elapsed preparing guests")
    with ThreadPoolExecutor(max_workers=2) as pool:
        for step in (6, 4, 5):
            pending = [pool.submit(boot, *j, step) for j in jobs]
            for future in pending:
                future.result()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("before-reviews", "after-reviews", "before-source", "after-source", "output",
                "sysroots", "sdk", "qemu", "kernels", "extra"):
        parser.add_argument("--" + key, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--reverse", action="store_true", help="reverse preparation and launch order")
    parser.add_argument("--switch-after", type=int, required=True)
    parser.add_argument("--interval-ms", type=int, default=3000)
    parser.add_argument("--direct-disks", action="store_true")
    parser.add_argument("--compare-native", action="store_true", help="compare default and direct native-AIO disks")
    parser.set_defaults(host="x86_64", minimum_observation_seconds=0, systemd_alerts=False, cycles=2, power_cut=False)
    os.umask(0o077)
    run(parser.parse_args())
