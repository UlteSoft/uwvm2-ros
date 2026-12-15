"""Optional lab control for storage triage. Only inspect this process's own heap.

No files back the samples. This cannot attribute the source of a mismatch
or certify hardware. Refuse an unbounded allocation. Use stdout for evidence.
"""
import argparse
import ctypes
import hashlib
import json
import time


def pattern(block):
    key = b"WROS observer heap control 1/" + block.to_bytes(4, "little")
    return hashlib.shake_256(key).digest(4096) * 256


def differences(data, expected, number):
    start = ctypes.addressof(ctypes.c_char.from_buffer(data))
    changes = []
    for i, (actual, target) in enumerate(zip(data, expected)):
        if actual != target and len(changes) < 32:
            changes.append(dict(index=i, offset_in_line=(start + i) % 64, read=actual,
                                expected=target, xor=actual ^ target))
    return dict(block=number, changes=changes, digest=hashlib.sha256(data).hexdigest(),
                matches_on_reread=(data == pattern(number)))


def run(mib, span, interval):
    samples = [bytearray(pattern(i)) for i in range(mib)]
    start = time.monotonic()
    count = 0
    while True:
        failed = []
        for i, sample in enumerate(samples):
            target = pattern(i)
            if sample != target:
                failed.append(differences(sample, target, i))
        count += 1
        elapsed = time.monotonic() - start
        print(json.dumps(dict(elapsed=elapsed, unix_ns=time.time_ns(), mib=mib, rounds=count, failed=failed)), flush=True)
        if failed:
            return 1
        if elapsed >= span:
            return 0
        time.sleep(min(interval, span-elapsed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mib", type=int, required=True)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--interval", type=int, default=15)
    args = parser.parse_args()
    if not 1 <= args.mib <= 1024 or min(args.interval, args.seconds) <= 0:
        parser.error("choose 1–1024 MiB and positive durations")
    raise SystemExit(run(args.mib, args.seconds, args.interval))
