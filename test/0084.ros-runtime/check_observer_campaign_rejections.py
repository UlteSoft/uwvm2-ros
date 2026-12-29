"""Negative controls for verify_observer_campaign. All changes are made to private copies."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile

from verify_observer_campaign import RUNS, load, summarize


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--work", required=True, type=Path)
    args = parser.parse_args()
    summarize(args.directory)
    with tempfile.TemporaryDirectory(dir=args.work) as temporary:
        root = Path(temporary)
        for name in ("renew2", *RUNS):
            shutil.copyfile(args.directory / (name + ".json"), root / (name + ".json"))
        short, long, cut = [root / (name + ".json") for name in RUNS]
        initial = load(short)["hosts"][0]
        cases = [
            ("missing observation", short, lambda x: x["samples"].pop()),
            ("repeated attempt", long, lambda x: x["samples"][0]["receipt"].update(
                attempt_id=initial["samples"][0]["receipt"]["attempt_id"])),
            ("repeated boot", cut, lambda x: x["boot_ids"].__setitem__(0, initial["boot_ids"][0])),
            ("replaced service", long, lambda x: x.update(service_pin="0" * 64)),
            ("wrong approval", short, lambda x: x["samples"][0]["receipt"].update(approval_sha256="0" * 64)),
            ("unverified driver", short, lambda x: x["samples"][0]["receipt"]["drivers"][0].update(
                observation_delivered=False)),
            ("unconfirmed alarm counted", short, lambda x: x["incidents"][2]["alarms"].update(FAIL="0" * 32)),
            ("residual workload", long, lambda x: x["samples"][-1]["resources"].update(residual_groups=1)),
            ("stale frame", long, lambda x: x["samples"][2].update(frame=x["samples"][0]["frame"])),
            ("unresolved scratch", cut, lambda x: x["cut"].update(quarantined="")),
            ("cut counted complete", cut, lambda x: x["failures"][0].update(status="PASS")),
            ("false expiry success", short, lambda x: x["expiry"]["receipt"].update(status="PASS")),
        ]
        for label, file, mutate in cases:
            source = args.directory / file.name
            rows = load(source)
            mutate(rows["hosts"][0])
            file.write_text(json.dumps(rows))
            try:
                summarize(root)
            except ValueError as exc:
                print("REJECTED", label, "-", exc)
            else:
                raise RuntimeError(f"accepted {label}")
            finally:
                shutil.copyfile(source, file)
        summarize(root)
        print(len(cases), "negative controls passed")


if __name__ == "__main__":
    main()
