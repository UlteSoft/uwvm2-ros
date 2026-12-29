"""Read-only replay of UMich Biped Lab Digit hardware transfers.

Input is the five unmodified real/trial_N.zip archives at the pinned revision.
Never run the dataset loader or unpickle objects. Use only the numeric columns
of the verified NumPy protocol-3 records. The first six generalized coordinates
are base pose. Keep neutral names for the rest, without implying LLAPI order.
"""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import pickletools
import re
import struct
from zipfile import ZipFile

from robot_state import RobotState, RosJointState

SOURCE = "https://huggingface.co/datasets/Gokul97/digit_fall_prediction_dataset"
REVISION = "79c674c00475403e00338d167aa23169f0a24ba0"
TRIALS = (
    "60a1e18b554d87107996a4c212f5dbf2e5868ad65711609b8d08c04cf0fd0eef",
    "9e6ce00a6d3c31cc47ab3bea07b6de3a195ddcccf41e6032c6613155fb8615ef",
    "3b68a8f443ff6220f01c65d1ec7b657c538a02243709889ee463ad3050c80d5b",
    "c7ed115c234f2048e3f6603bef938372dfcf4d79e80a502b7d59f8322c21a32f",
    "729894a0241f9b1b8ef3ecacf7c750765df3c8e53cdc5045b4b1626d93a572bf",
)
BAG = re.compile(r"(?:hardware|test\d+)_(\d{4}(?:-\d\d){5})_(fast|slow)_ft_(\d+(?:\.\d+)?)\.bag")
NAMES = tuple(f"q_{i:02d}" for i in range(6, 30))
FRAME = "digit_recording"
PROFILE = "agility-digit-site-full@1.0.0"
ARRAY = struct.Struct("<30d")
NS = 10**9


def require(value, message):
    if not value:
        raise ValueError(message)


def records(raw, width):
    """Extract inert bytes only after the exact outer archive has been verified."""
    require(raw.startswith(b"\x93NUMPY\x01\x00v\x00") and raw[128:130] == b"\x80\x03", "unexpected NumPy header")
    data, key, dims, dtype = {}, None, [], []
    for op, value, offset in pickletools.genops(raw[128:]):
        if op.name == "BINUNICODE":
            if BAG.fullmatch(value):
                require(key is None and value not in data, "duplicate or incomplete trajectory")
                key, dims = value, []
            elif value in ("O8", "|", "f8", "<"):
                dtype.append(value)
            else:
                raise ValueError("unexpected recording metadata")
        elif op.name in ("BININT1", "BININT2", "BININT") and key:
            if width:
                dims.append(value)
            else:
                require(value in (0, 1), "unexpected label")
                data[key], key = value, None
        elif op.name == "BINBYTES":
            require(width and key and dims[:2] == [0, 1] and len(dims) >= 3, "missing array shape")
            rows = dims[2]
            require(rows > 0 and (width == 1 or dims[3:4] == [width])
                    and len(value) == rows * width * 8 and dtype == ["O8", "|", "f8", "<"], "invalid array")
            data[key], key = value, None
    require(data and key is None and op.name == "STOP" and offset + 129 == len(raw), "incomplete array file")
    return data


def load_trial(path, trial):
    with path.open("rb") as stream:
        digest = sha256()
        for chunk in iter(lambda: stream.read(4 << 20), b""):
            digest.update(chunk)
        require(digest.hexdigest() == TRIALS[trial - 1], f"unverified input {path}")
        with ZipFile(stream) as archive:
            arrays = [records(archive.read(f"trial_{trial}/{name}.npy"), width) for name, width in (
                ("digit_time", 1), ("digit_q", 30), ("digit_qdot", 30),
                ("digit_motor_torque_measured", 20), ("real_labels", 0))]
    require(all(d.keys() == arrays[0].keys() for d in arrays), "unpaired trajectories")
    for key in sorted(arrays[0]):
        yield key, *(d[key] for d in arrays)


def inspect_record(api, trial, key, t, q, v, measured, label, *, earlier=()):
    date, kind, applied = BAG.fullmatch(key).groups()
    stamps = [round(x * NS) for x, in struct.iter_unpack("<d", t)]
    n = len(stamps)
    require(len(q) == len(v) == n * ARRAY.size and len(measured) == n * 20 * 8, "different row counts")
    require(all(isfinite(x) for row in struct.iter_unpack("<20d", measured) for x in row), "nonfinite torque")
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    require(stamps[0] >= 0 and min(gaps) > 0, "negative, repeated or reversed time")
    center = bisect_left(stamps, round(float(applied) * NS))
    require(0 < center < n - 1, "event outside sample interval")
    # Independent oracle for the ROSJointState layout, including signed zero.
    suffix = FRAME.encode() + b"".join(bytes([len(k)]) + k.encode() for k in NAMES)
    wire, raw = sha256(), sha256()
    for field in (t, q, v, measured):
        raw.update(field)
    prefix_of = None
    for old in earlier:
        if old["frames"] >= n:
            continue
        prefix = sha256()
        for field, width in ((t, 1), (q, 30), (v, 30), (measured, 20)):
            prefix.update(memoryview(field)[:old["frames"] * width * 8])
        if old["raw_sha256"] == prefix.hexdigest():
            prefix_of = old["bag"]
    gap_row = gaps.index(max(gaps)) + 1
    window, gap_packets = [], []
    for i, (stamp, pos, vel) in enumerate(zip(stamps, ARRAY.iter_unpack(q), ARRAY.iter_unpack(v))):
        require(all(map(isfinite, pos[:6] + vel[:6])), "nonfinite base state")
        sec, ns = divmod(stamp, NS)
        msg = RosJointState(sec, ns, FRAME, NAMES, pos[6:], vel[6:])
        frame = api.encode(msg)
        start, end = i * ARRAY.size + 48, (i + 1) * ARRAY.size
        header = struct.pack("<4sIiIHHHH", b"WRJ1", api.route["id"], sec, ns, len(NAMES), 3, len(FRAME), 0)
        require(frame == header + suffix + q[start:end] + v[start:end] and api.decode(frame) == msg,
                f"SDK mismatch at {key} row {i}")
        wire.update(frame)
        if abs(i - center) <= 1:
            window.append(frame)
        if i in (gap_row - 1, gap_row):
            gap_packets.append(frame)
    return dict(trial=trial, bag=key, capture=date, kind=kind, label=label, frames=n, last_ns=stamps[-1],
                event_row=center, event_ns=stamps[center], min_gap_ns=min(gaps), max_gap_ns=max(gaps),
                raw_sha256=raw.hexdigest(), wire_sha256=wire.hexdigest(),
                contains_prefix=prefix_of, gap_row=gap_row, gap_start_ns=stamps[gap_row - 1],
                gap_end_ns=stamps[gap_row]), window, gap_packets


def audit(directory, output):
    output.mkdir(parents=True, exist_ok=False)
    api = RobotState(PROFILE)
    by_date, by_digest = defaultdict(list), defaultdict(list)
    rows, worst = [], None
    with (output / "windows.bin").open("xb") as windows:
        for trial, digest in enumerate(TRIALS, 1):
            for record in load_trial(directory / f"trial_{trial}.zip", trial):
                date = BAG.fullmatch(record[0])[1]
                row, packets, gap = inspect_record(api, trial, *record, earlier=by_date[date])
                if worst is None or row["max_gap_ns"] > worst["max_gap_ns"]:
                    worst = row
                    (output / "longest_gap.bin").write_bytes(b"".join(struct.pack("<I", len(p)) + p for p in gap))
                by_date[row["capture"]].append(row)
                by_digest[row["raw_sha256"]].append(row)
                blob = b"".join(struct.pack("<I", len(frame)) + frame for frame in packets)
                row["window_sha256"] = sha256(blob).hexdigest()
                windows.write(blob)
                rows.append(row)
            print(f"trial_{trial} {digest} cumulative records {len(rows)}", flush=True)
    variants = [d for d, group in by_date.items() if len({r["raw_sha256"] for r in group}) > 1]
    label_differences = [d for d, group in by_date.items() if len({r["label"] for r in group}) > 1]
    same_data_different_label = [d for d in label_differences
                                 if len({r["raw_sha256"] for r in by_date[d]}) == 1]
    longer = [d for d in variants if len(by_date[d]) == 2 and by_date[d][1]["contains_prefix"]]
    summary = dict(source=SOURCE, revision=REVISION, archives=TRIALS, scope="offline_digit_hardware_recordings",
                   profile=PROFILE, columns=list(NAMES), channels=["position", "velocity"],
                   records=len(rows), sdk_frames=sum(r["frames"] for r in rows), capture_times=len(by_date),
                   distinct_payloads=len(by_digest), distinct_frames=sum(g[0]["frames"] for g in by_digest.values()),
                   captures_by_kind=dict(Counter(g[0]["kind"] for g in by_date.values())),
                   payload_variants=variants, differing_labels=label_differences, longer_copies=longer,
                   identical_data_different_labels=same_data_different_label,
                   distinct_windows=len({r["window_sha256"] for r in rows}),
                   max_gap_ns=worst["max_gap_ns"], gap_record=worst["bag"],
                   gap_sha256=sha256((output / "longest_gap.bin").read_bytes()).hexdigest(),
                   windows_sha256=sha256((output / "windows.bin").read_bytes()).hexdigest(), trajectories=rows)
    (output / "audit.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if type(v) is int}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    audit(args.inputs, args.output)
