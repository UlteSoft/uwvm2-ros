"""Replay the verified ROS 2 Digit event windows in a disk-backed ARM Linux guest."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import time

from robot_state_arm_matrix import ABIS, add_serial_tcg, boot, guest_lines, stage_programs
from robot_state_digit_hardware import PROFILE, RobotState, require
from robot_state_digit_replay import batches, guest_name, read_windows


def run(args):
    name = args.host.name
    require(name in ABIS, "host directory must identify the ARM ABI")
    args.output.mkdir(parents=True, exist_ok=False)
    windows = read_windows(args.audit)
    require(args.transcript.read_bytes() == (args.audit / "windows.bin").read_bytes(), "unverified ROS relay")
    api = RobotState(PROFILE)
    groups = list(batches(windows, args.parts))
    files = stage_programs(args, max_stream_frames=max(len(group[-1]) for group in groups))
    ledger, index, expected = [], [], []
    for i, target, memory, packets in groups:
        if i % args.shards != args.shard:
            continue
        tag = guest_name(i, target, memory, args.parts)
        guest = args.guests / (tag + ".wasm")
        blob = b"".join(struct.pack("<I", len(p)) + p for p in packets)
        stream = args.output / f"{i}.stream"
        stream.write_bytes(bytes.fromhex(api.route["sha256"]) + struct.pack("<I", len(packets)) + blob)
        files[f"fixtures/{i}.stream"] = stream
        files[f"fixtures/{i}.wasm"] = guest
        if args.signed:
            # Stage only public trust material, the test policy and the
            # previously verified monotonic state. Never copy a signing key.
            prefix = f"cell/digit/{i}"
            policy = args.guests / str(i) / "main.policy"
            fields = policy.read_text().splitlines()
            require("trust_root=/cell/digit/root.pem" in fields and
                    f"state_dir=/{prefix}/state" in fields, "unexpected WSEA fixture paths")
            files["cell/digit/root.pem"] = args.guests / "root.pem"
            files[f"{prefix}/main.policy"] = policy
            files[f"{prefix}/state/state"] = policy.parent / "state/state"
        index.append(f"{i} {api.route['key']} {tag}\n")
        for mode in ("int", "aot"):
            expected.append(f"PASS {i} {mode} {tag}")
            ledger.append(dict(host=name, batch=i, target=target, memory=memory, mode=mode,
                               clock="icount" if args.instruction_clock else "default",
                               packets=len(packets), sha256=sha256(blob).hexdigest(),
                               guest_sha256=sha256(guest.read_bytes()).hexdigest()))
            if args.signed:
                ledger[-1]["policy_sha256"] = sha256(policy.read_bytes()).hexdigest()
    files["fixtures/index"] = args.output / "index"
    files["fixtures/index"].write_text("".join(index))
    if args.signed:
        sample = args.output / "host-utc"
        sample.write_text(str(int(time.time())) + "\n")
        files["fixtures/host-utc"] = sample
    boot(args, files)
    lines = guest_lines(args.output / "serial.log", getattr(args, "serial_tcg", False))
    require(lines.count("WSEA_SIGNED_STATE") == int(args.signed), "wrong signed replay mode")
    require([s for s in lines if s.startswith(("PASS ", "DRIVER_FAIL ", "STATE_DONE "))] ==
            expected + [f"STATE_DONE {len(expected)}"], "incomplete replay, inspect serial.log")
    timing = [line.split() for line in lines if line.startswith("TIMING ")]
    require(len(timing) == (len(ledger) if args.timings else 0), "incorrect timing record count")
    for i, row in enumerate(ledger):
        if args.timings:
            fields = timing[i]
            require(len(fields) == 7 and fields[1:4] == [str(row["batch"]), row["mode"], str(row["packets"])],
                    "timing record does not match batch")
            first, last, end = map(int, fields[4:])
            require(0 < first <= last <= end, "nonmonotonic guest times")
            row.update(first_request_ns=first, last_reply_ns=last, elapsed_ns=end)
        if getattr(args, "serial_tcg", False):
            row["serial_tcg"] = True
        print(json.dumps(row))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("audit", "transcript", "host", "cc", "sysroot", "qemu", "kernel", "guests", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--timings", action="store_true",
                        help="record guest monotonic elapsed times to first request, last reply and child exit")
    parser.add_argument("--instruction-clock", action="store_true", help="functional TCG only, no timing claims")
    parser.add_argument("--parts", type=int, default=1)
    parser.add_argument("--shards", default=1, type=int)
    parser.add_argument("--shard", default=0, type=int)
    parser.add_argument("--signed", action="store_true",
                        help="stage WSEA-signed guests, public root and verified per-batch policy state")
    parser.set_defaults(provisioner=None, aot_policy="fast-compile")
    add_serial_tcg(parser)
    args = parser.parse_args()
    if (args.timings or args.serial_tcg) and args.instruction_clock:
        parser.error("timings and --serial-tcg require the default guest clock")
    if not 0 <= args.shard < args.shards <= 15 * args.parts:
        parser.error("invalid shard")
    run(args)
