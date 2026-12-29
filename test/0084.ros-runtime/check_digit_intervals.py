"""Describe source-time intervals without joining independent Digit recordings.

The histogram boundaries are descriptive only. Do not use them as a deployment
watchdog. Packet SHA-256, sample count, endpoints and per-record extrema must
agree with the archive audit. Optional direct reads require a disk filesystem.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

from robot_state_digit_full_ros import select
from robot_state_digit_hardware import NS, require


def analyze(rows, streams, incident_dir=None):
    intervals, wide = [], []
    unchanged = total = 0
    stamp = struct.Struct("<iI")
    for row in rows:
        source = streams / row["capture"]
        if incident_dir is not None:
            from storage_readback import compare
            compare(source, incident_dir / row["capture"], expected_sha256=row["wire_sha256"])
        data = source.read_bytes()
        require(sha256(data).hexdigest() == row["wire_sha256"], "source stream digest changed")
        width, rem = divmod(len(data), row["frames"])
        require(not rem and width >= 24, "unexpected frame layout")
        stamps = []
        for i in range(0, len(data), width):
            sec, ns = stamp.unpack_from(data, i + 8)
            stamps.append(sec * NS + ns)
            if i and data[i+24:i+width] == data[i-width+24:i]:
                unchanged += 1
        total += len(stamps)
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        require(stamps[-1] == row["last_ns"] and min(gaps) == row["min_gap_ns"] > 0 and
                max(gaps) == row["max_gap_ns"] and gaps.index(max(gaps)) + 1 == row["gap_row"],
                "source timeline changed")
        intervals.extend(gaps)
        wide.extend(dict(capture=row["capture"], row=i, gap_ns=d) for i, d in enumerate(gaps, 1) if d > NS)
    intervals.sort()
    n = len(intervals)
    require(n == total - len(rows), "joined unrelated recordings")
    return dict(captures=len(rows), frames=total, intervals=n, same_values_next_stamp=unchanged,
                min_ns=intervals[0], max_ns=intervals[-1],
                nearest_rank_ns={str(p): intervals[(n * p + 999) // 1000 - 1] for p in (500, 950, 990, 999)},
                above_ms={str(t): sum(d > t * 10**6 for d in intervals) for t in (10, 100, 1000)},
                gaps_above_one_second=wide, direct_reads=incident_dir is not None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", required=True, type=Path)
    parser.add_argument("--streams", required=True, type=Path)
    parser.add_argument("--incident-dir", type=Path, help="also compare O_DIRECT reads and preserve disagreements")
    args = parser.parse_args()
    print(json.dumps(analyze(select(args.audit), args.streams, args.incident_dir), sort_keys=True))
