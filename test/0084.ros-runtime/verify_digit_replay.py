"""Recompute replay coverage, labels and observation intervals from local evidence."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import struct
from statistics import median_low

from robot_state_arm_matrix import add_serial_tcg, guest_lines
from robot_state_digit_hardware import PROFILE, NS, RobotState, require
from check_digit_live_path import digest, rebase
from robot_state_digit_replay import batches, guest_name, read_windows

HOSTS = ("x86_64", "i686", "aarch64", "armhf", "arm")
EVENTS = "8e50179d0b44a9d8d91f15063418a4a01b72e77e3d8b3314be11c9ca5900129b"
GAP = "ff6e9a2851c800a4a9b6378dcbe769dbaca480865c69c028892bc3f91b2a0942"


def check_gap(data):
    require(sha256(data).hexdigest() == GAP, "unexpected gap pair")
    api = RobotState(PROFILE)
    stamps = []
    for _ in range(2):
        size, = struct.unpack_from("<I", data)
        frame, data = data[4:4+size], data[4+size:]
        msg = api.decode(frame)
        require(len(frame) == size and api.encode(msg) == frame, "invalid gap packet")
        stamps.append(msg.sec * NS + msg.nanosec)
    require(not data and stamps[0] < stamps[1], "invalid gap timeline")
    return stamps


def inspect(audit):
    report = json.loads((audit / "audit.json").read_text())
    windows = read_windows(audit)
    require(report["windows_sha256"] == EVENTS and report["gap_sha256"] == GAP, "unexpected recording")
    groups = defaultdict(list)
    for row in report["trajectories"]:
        require(row["frames"] > row["event_row"] > 0 and row["min_gap_ns"] > 0 and
                row["max_gap_ns"] == row["gap_end_ns"] - row["gap_start_ns"], "invalid recording intervals")
        groups[row["capture"]].append(row)
    require(len(groups) == 88 and all(1 <= len(v) <= 2 for v in groups.values()), "unexpected recording count")
    prefixes, conflicts = set(), set()
    for date, rows in groups.items():
        if len(rows) == 1:
            continue
        a, b = rows
        require(a["window_sha256"] == b["window_sha256"] and a["event_ns"] == b["event_ns"],
                "event mismatch")
        if a["raw_sha256"] == b["raw_sha256"]:
            require(a["frames"] == b["frames"] and a["wire_sha256"] == b["wire_sha256"], "duplicate mismatch")
            if a["label"] != b["label"]:
                conflicts.add(date)
        else:
            require(b["contains_prefix"] == a["bag"] and a["frames"] < b["frames"], "unresolved overlap")
            prefixes.add(date)
    require(len(conflicts) == 54 and conflicts == set(report["identical_data_different_labels"]) and
            len(prefixes) == 29 and prefixes == set(report["longer_copies"]), "label or prefix mismatch")
    worst = max(report["trajectories"], key=lambda row: row["max_gap_ns"])
    before, after = check_gap((audit / "longest_gap.bin").read_bytes())
    require(worst["bag"] == report["gap_record"] and (before, after) == (worst["gap_start_ns"], worst["gap_end_ns"])
            and after - before == report["max_gap_ns"], "gap mismatch")
    frames = sum(max(row["frames"] for row in group) for group in groups.values())
    total = sum(row["frames"] for row in report["trajectories"])
    require(frames == 1825388 and total == report["sdk_frames"] == 2811434, "incomplete corpus")
    return dict(archive_records=len(windows), captures=len(groups), sdk_frames=total, nonoverlap_frames=frames,
                conflicting_labels=len(conflicts), longer_copies=len(prefixes), gap_ns=after-before,
                gap_record=worst["bag"], gap_row=worst["gap_row"]), windows


def check_runs(windows, guests, hosts, logs, parts, serial_root, clock="default", *,
               combinations=None, timings=None, serial_tcg=False, signed=False):
    """Match each batch once and validate the raw QEMU/provisioner results."""
    require(not serial_tcg or (clock == "default" and set(hosts).difference(HOSTS[:2])),
            "serialized TCG requires ARM hosts with the default guest clock")
    if combinations is None:
        combinations = set(range(15))
    require(combinations and set(combinations) <= set(range(15)), "invalid diagnostic subset")
    expected, seen, cases, single = {}, set(), set(), {}
    for index, target, memory, packets in batches(windows, parts):
        if index % 15 not in combinations:
            continue
        single[target, memory] = index
        name = guest_name(index, target, memory, parts)
        guest = (guests / (name + ".wasm")).read_bytes()
        for host in hosts:
            for mode in ("int", "aot"):
                key = (host, index, target, memory, mode)
                expected[key] = (len(packets), digest(packets), sha256(guest).hexdigest())
                cases.add((host, target, memory, mode))
    for path in logs:
        lines = path.read_text().splitlines()
        require(lines, f"empty log {path}")
        marker = "CASE rust-provisioned-success PASS"
        native = lines[0] == marker
        if native:
            require(len(lines) % 2 == 0 and all(line == marker for line in lines[::2]),
                    "missing native provisioner confirmation")
            lines = lines[1::2]
        serial, machine = (["WSEA_SIGNED_STATE"] if signed else []), None
        for line in lines:
            row = json.loads(line)
            batch = row.get("batch")
            if native and "batch" not in row and parts == 1:
                batch = single.get((row["target"], row["memory"]))
            key = row["host"], batch, row["target"], row["memory"], row["mode"]
            require(row.get("serial_tcg", False) is (serial_tcg and not native), "wrong TCG execution mode")
            if not native:
                # The original ledger predates the optional instruction clock.
                # Require its explicit marker for every instruction-clock run.
                require(row.get("clock", "default") == clock, "wrong guest clock")
            require(type(key[1]) is type(key[3]) is int and key in expected and key not in seen,
                    f"unexpected result {key}")
            require((row["packets"], row["sha256"], row["guest_sha256"]) == expected[key], f"mismatch {key}")
            require(native == (key[0] in HOSTS[:2]) and machine in (None, key[0]), "inconsistent execution host")
            if signed:
                policy = guests / str(batch) / "main.policy"
                require(row.get("policy_sha256") == sha256(policy.read_bytes()).hexdigest(),
                        f"wrong or missing WSEA policy {key}")
            else:
                require("policy_sha256" not in row, "unexpected signed replay")
            machine = key[0]
            seen.add(key)
            name = guest_name(key[1], key[2], key[3], parts)
            fields = ("first_request_ns", "last_reply_ns", "elapsed_ns")
            if any(f in row for f in fields) or (timings is not None and not native):
                times = [row.get(f) for f in fields]
                require(not native and row.get("clock") == clock == "default"
                        and all(type(n) is int for n in times) and 0 < times[0] <= times[1] <= times[2] < 2**64,
                        f"invalid guest times {key}")
                if timings is not None:
                    timings.append((key, times))
                serial.append(f"TIMING {batch} {key[4]} {row['packets']} {times[0]} {times[1]} {times[2]}")
            serial.append(f"PASS {key[1]} {key[4]} {name}")
        if not native:
            require(serial_root is not None, "missing QEMU serial logs")
            data = guest_lines(serial_root / path.stem / "serial.log", serial_tcg)
            count = len(lines)
            require(len(data) >= 3 + len(serial) and data[0].startswith("LINUX aarch64 ") and data[1] == "AOT_POLICY fast-compile"
                    and data[2:3+len(serial)] == serial + [f"STATE_DONE {count}"]
                    and not any(line.startswith(("DRIVER_FAIL", "GUEST", "PASS", "STATE_DONE", "TIMING"))
                                for line in data[3+len(serial):]), f"unexpected serial trace {path}")
    require(seen == set(expected), f"missing combinations {sorted(set(expected) - seen)}")
    return len(cases), len(seen), sum(row[0] for row in expected.values())


def summarize_timings(timings):
    """Guest monotonic intervals, including guest scheduling, on a verified default-clock run."""
    groups = defaultdict(list)
    for (host, batch, target, memory, engine), (first, last, end) in timings:
        groups[host, engine].append((first, last - first, end - last, end))
    result = []
    for (host, engine), values in sorted(groups.items()):
        row = dict(host=host, engine=engine, sessions=len(values))
        for name, series in zip(("to_first_request", "exchange", "after_last_reply", "total"), zip(*values)):
            row[name] = dict(median_low_ns=median_low(series), max_ns=max(series))
        result.append(row)
    return result


def check_live(windows, guests, log):
    api = RobotState(PROFILE)
    expected = {(host, i, target, memory, mode)
                for i, target, memory, _ in batches(windows)
                for host in HOSTS[:2] for mode in ("int", "aot")}
    count = len(expected)
    epochs = {}
    for line in log.read_text().splitlines():
        row = json.loads(line)
        i, epoch = row["window"], row["epoch_ns"]
        key = row["host"], i, row["target"], row["memory"], row["mode"]
        require(type(i) is type(row["memory"]) is type(epoch) is int and key in expected, "unexpected live case")
        expected.remove(key)
        require(epoch > 0 and epochs.setdefault(i, epoch) == epoch, "live epoch mismatch")
        packets = rebase(api, windows[i], epoch)
        guest = guests / (guest_name(i, key[2], key[3], 1) + ".wasm")
        require(row["packets"] == len(packets) and row["sha256"] == digest(packets)
                and row["guest_sha256"] == sha256(guest.read_bytes()).hexdigest()
                and any(bytes.fromhex(row["publisher_gid"])), "incomplete live exchange")
    require(not expected, "missing live case")
    return count


def check_observer(log):
    errors = {"historical": "stale site timestamp", "rebased": None, "pinned": None,
              "wrong_gid": "unexpected publisher endpoint", "joint": "unexpected site metadata",
              "position": "missing position or inconsistent snapshot", "partial": "state deadline expired",
              "interruption": "source interval 26845298971 ns exceeds 1000000000 ns"}
    for line in log.read_text().splitlines():
        row = json.loads(line)
        require(row["case"] in errors and row["passed"] is True and
                errors.pop(row["case"]) == row["expected_rejection"], "wrong observer outcome")
    require(not errors, "incomplete site observer checks")


def check_full_ros(rows, logs):
    expected = {}
    for row in rows:
        current = expected.get(row["capture"])
        if current is None or row["frames"] >= current[0]:
            expected[row["capture"]] = (row["frames"], row["wire_sha256"])
    require(len(expected) == 88, "unexpected full ROS capture count")
    total = 0
    for path in logs:
        for line in path.read_text().splitlines():
            row = json.loads(line)
            received = row["frames"], row["sha256"]
            require(expected.pop(row["capture"], None) == received, "unexpected ROS capture or digest")
            total += row["frames"]
    require(not expected, "incomplete ROS captures")
    return total


def check_sites(log):
    platforms = {"tesla-optimus", "agility-digit", "boston-dynamics-atlas", "boston-dynamics-stretch"}
    errors = {"stale", "future", "unset", "duplicate", "backwards", "frame", "second", "ambiguous"}
    for line in log.read_text().splitlines():
        row = json.loads(line)
        require(row["platform"] in platforms and row["accepted"] == 2 and
                len(row["rejected"]) == len(errors) and set(row["rejected"]) == errors, "site check mismatch")
        platforms.remove(row["platform"])
    require(not platforms, "missing site checks")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("audit", "transcript", "ros-log", "site-log", "guests", "live-guests", "live-log", "observer-log"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--full-ros", required=True, nargs="+", type=Path)
    parser.add_argument("--log", type=Path, action="append", required=True)
    parser.add_argument("--host", choices=HOSTS, action="append", help="explicit subset, defaults to all five")
    parser.add_argument("--max-gap-ns", type=int, help="optional offline acceptance criterion in source time")
    parser.add_argument("--interval-report", required=True, type=Path)
    parser.add_argument("--parts", type=int, default=1)
    parser.add_argument("--serial-root", type=Path)
    parser.add_argument("--require-signed", action="store_true",
                        help="require per-batch WSEA policies and the signed ARM provisioner mode")
    parser.add_argument("--require-timings", action="store_true", help="require matched ARM serial timing records")
    parser.add_argument("--guest-clock", choices=("default", "icount"), default="default")
    add_serial_tcg(parser)
    args = parser.parse_args()
    hosts = args.host or HOSTS
    require(len(set(hosts)) == len(hosts), "duplicate host")
    result, windows = inspect(args.audit)
    require(sha256(args.transcript.read_bytes()).hexdigest() == EVENTS, "wrong ROS transcript")
    require(json.loads(args.ros_log.read_text()) == dict(ros_records=len(windows), accepted=3 * len(windows),
            stale_rejected=1, duplicate_rejected=len(windows), sha256=EVENTS), "wrong relay counters")
    check_sites(args.site_log)
    check_observer(args.observer_log)
    result["live_ros_native_cases"] = check_live(windows, args.live_guests, args.live_log)
    rows = json.loads((args.audit / "audit.json").read_text())["trajectories"]
    result["ros_frames"] = check_full_ros(rows, args.full_ros)
    require(result["ros_frames"] == result["nonoverlap_frames"], "missing observation")
    timings = [] if args.require_timings else None
    cases, sessions, packets = check_runs(windows, args.guests, hosts, args.log, args.parts, args.serial_root,
                                          args.guest_clock, timings=timings, serial_tcg=args.serial_tcg, signed=args.require_signed)
    if timings is not None:
        require(timings, "no ARM timings to verify")
        result["guest_monotonic"] = summarize_timings(timings)
    if set(hosts).difference(HOSTS[:2]):
        result["qemu_clock"] = args.guest_clock
        if args.serial_tcg:
            result["serial_tcg"] = True
    intervals = json.loads(args.interval_report.read_text())
    require(intervals["frames"] == result["ros_frames"] and intervals["captures"] == result["captures"]
            and intervals["intervals"] == intervals["frames"] - intervals["captures"]
            and intervals["max_ns"] == result["gap_ns"] and intervals["min_ns"] == 472651
            and intervals["nearest_rank_ns"] == {"500": 1055920, "950": 1340503, "990": 1572324, "999": 1957552}
            and intervals["above_ms"] == {"10": 1, "100": 1, "1000": 1}
            and intervals["gaps_above_one_second"] == [
                dict(capture="2023-08-23-13-08-02", row=result["gap_row"], gap_ns=result["gap_ns"])]
            and intervals["same_values_next_stamp"] == 159, "unexpected source interval report")
    result.update(source_intervals=intervals["intervals"], source_p99_ns=intervals["nearest_rank_ns"]["990"],
                  sessions=sessions, physical_robot_attested=False, production_deployment_attested=False,
                  timing_qualified=False)
    result.update(scope="recorded_observation_replay", hosts=hosts, cases=cases, guest_packets=packets)
    if args.require_signed:
        result["signed_policy_digests_checked"] = sessions
    if args.max_gap_ns is not None:
        require(args.max_gap_ns > 0, "nonpositive gap limit")
        result.update(max_allowed_gap_ns=args.max_gap_ns, continuous=result["gap_ns"] <= args.max_gap_ns)
    print(json.dumps(result, sort_keys=True))
    if result.get("continuous") is False:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
