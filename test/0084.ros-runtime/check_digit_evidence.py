"""Local negative controls for the recorded observation evidence verifier.

Run with the verified directory, one complete x86_64 ledger, all ROS traces
and the matching unpartitioned SDK guests. Never rewrite the originals.
"""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from robot_state_digit_hardware import load_trial, require
from robot_state_digit_replay import read_windows
from verify_digit_replay import HOSTS, check_full_ros, check_gap, check_observer, check_runs


def rejects(name, call, message):
    try:
        call()
    except ValueError as error:
        require(message in str(error), f"unexpected reason for {name}: {error}")
        print(json.dumps(dict(case=name, rejected=True, reason=message)))
        return
    raise AssertionError("accepted " + name)


def test(args, tmp):
    windows = read_windows(args.audit)
    audit = json.loads((args.audit / "audit.json").read_text())
    source = tmp / "trial_1.zip"
    source.write_bytes(b"incomplete")
    rejects("archive", lambda: next(load_trial(source, 1)), "unverified input")
    gap = (args.audit / "longest_gap.bin").read_bytes()
    check_gap(gap)
    rejects("truncated_gap", lambda: check_gap(gap[:-1]), "unexpected gap pair")
    manifest = tmp / "audit.json"
    manifest.write_bytes((args.audit / "audit.json").read_bytes())
    data = (args.audit / "windows.bin").read_bytes()
    (tmp / "windows.bin").write_bytes(data[:-1])
    rejects("truncated_window", lambda: read_windows(tmp), "window digest")
    (tmp / "windows.bin").write_bytes(data)
    manifest.write_text(json.dumps(dict(audit, records=audit["records"] + 1)))
    rejects("record_count", lambda: read_windows(tmp), "audit manifest differs")

    check_full_ros(audit["trajectories"], args.full_ros)
    rejects("missing_trace", lambda: check_full_ros(audit["trajectories"], args.full_ros[:-1]), "incomplete ROS")
    rejects("repeated_trace", lambda: check_full_ros(audit["trajectories"], args.full_ros * 2), "unexpected ROS")
    check_observer(args.observer_log)
    path = tmp / "copy.jsonl"
    path.write_text("\n".join(args.observer_log.read_text().splitlines()[:-1]))
    rejects("missing_observer", lambda: check_observer(path), "incomplete site observer")

    def ledger(lines):
        path.write_text("\n".join(lines))
        return check_runs(windows, args.guests, ["x86_64"], [path], 1, None)

    lines = args.native.read_text().splitlines()
    require(ledger(lines) == (30, 30, 1026), "invalid positive ledger")
    rejects("missing_session", lambda: ledger(lines[:-2]), "missing combinations")
    rejects("duplicate_session", lambda: ledger(lines + lines[:2]), "unexpected result")
    rejects("missing_receipt", lambda: ledger(lines[:2] + lines[3:]), "missing native provisioner")
    row = json.loads(lines[1])
    for field in ("guest_sha256", "sha256", "packets"):
        changed = lines.copy()
        changed[1] = json.dumps(dict(row, **{field: 0 if field == "packets" else "0" * 64}))
        rejects(field, lambda: ledger(changed), "mismatch")


def test_timing(args, tmp):
    """Mutate copies of an actual, single-boot, one-part ARM matrix."""
    windows = read_windows(args.audit)
    path = tmp / "arm.jsonl"
    folder = tmp / "arm"
    folder.mkdir()
    trace = folder / "serial.log"
    serial = (args.serial_root / args.arm_log.stem / "serial.log").read_text()
    trace.write_text(serial)
    lines = args.arm_log.read_text().splitlines()
    row = json.loads(lines[0])
    require(row["host"] in HOSTS[2:], "ARM ledger required")

    def run(first):
        path.write_text("\n".join([json.dumps(first)] + lines[1:]))
        return check_runs(windows, args.guests, [row["host"]], [path], 1, tmp, timings=[])

    require(run(row) == (30, 30, 1026), "invalid timed ledger")
    for field, value in (("first_request_ns", 0), ("elapsed_ns", row["last_reply_ns"] - 1),
                         ("last_reply_ns", True)):
        rejects(field, lambda: run(dict(row, **{field: value})), "invalid guest times")
    rejects("missing_times", lambda: run({k: v for k, v in row.items() if not k.endswith("_ns")}),
            "invalid guest times")
    rejects("instruction_clock", lambda: run(dict(row, clock="icount")), "wrong guest clock")
    rejects("changed_elapsed", lambda: run(dict(row, elapsed_ns=row["elapsed_ns"] + 1)), "unexpected serial")
    trace.write_text(serial + "TIMING 0 int 1 1 2 3\n")
    rejects("extra_time", lambda: run(row), "unexpected serial")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("audit", "guests", "native", "observer-log"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--full-ros", nargs="+", type=Path, required=True)
    parser.add_argument("--arm-log", type=Path, help="complete unpartitioned ARM ledger with timings")
    parser.add_argument("--serial-root", type=Path)
    args = parser.parse_args()
    if bool(args.arm_log) != bool(args.serial_root):
        parser.error("supply --arm-log and --serial-root together")
    with TemporaryDirectory() as tmp:
        test(args, Path(tmp))
        if args.arm_log:
            test_timing(args, Path(tmp))
