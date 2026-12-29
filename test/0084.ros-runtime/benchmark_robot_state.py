"""Measure warm WROS wire imports inside Wasm, excluding startup and compilation."""
import argparse
import json
from pathlib import Path
import runpy
import statistics
import struct
import subprocess
import sys

from check_robot_state import NS

# Same memory, input, generated loop, clock rights and output checks for both VMs.
LOOP = """(module
(import "wasi_snapshot_preview1" "clock_time_get" (func $now (param i32 i64 i32)(result i32)))
(import "wasi_snapshot_preview1" "fd_write" (func $write (param i32 i32 i32 i32)(result i32)))
(import "{ns}" "wire.{direction}" (func $convert (param i64 i32 i64 i64 i64 i64 i64)(result i32)))
(memory (export "memory") 1)
(data (i32.const 256) "{literal}")
(func $loop (param $n i32)
 (loop $again
   (if (call $convert (i64.const {type_id}) (i32.const 0) (i64.const 256) (i64.const {size})
                       (i64.const 20000) (i64.const 16384) (i64.const 32)) (then unreachable))
   (br_if $again (local.tee $n (i32.sub (local.get $n)(i32.const 1))))))
(func (export "_start") (local $i i32) (local $j i32)
 (call $loop (i32.const 500))
 (loop $batch
  (if(call $now(i32.const 1)(i64.const 1)(i32.const 0))(then unreachable))
  (call $loop(i32.const 12000))
  (if(call $now(i32.const 1)(i64.const 1)(i32.const 8))(then unreachable))
  (if(i64.ne(i64.load(i32.const 32))(i64.const {size}))(then unreachable))
  (local.set $j (i32.const 0))
  (loop $verify
   (if(i32.ne(i32.load8_u offset=256(local.get $j))(i32.load8_u offset=20000(local.get $j)))(then unreachable))
   (br_if $verify (i32.lt_u(local.tee $j(i32.add(local.get $j)(i32.const 1)))(i32.const {size}))))
  (i64.store(i32.const 16)(i64.sub(i64.load(i32.const 8))(i64.load(i32.const 0))))
  (i32.store(i32.const 64)(i32.const 16))(i32.store(i32.const 68)(i32.const 8))
  (if(call $write(i32.const 1)(i32.const 64)(i32.const 1)(i32.const 72))(then unreachable))
  (br_if $batch(i32.lt_u(local.tee $i(i32.add(local.get $i)(i32.const 1)))(i32.const 11))))))
"""


def prepare(args, api, helper, direction):
    p = api.route
    data = (args.samples / (p["name"] + ".bin")).read_bytes()
    assert api.encode(api.decode(data)) == data
    wat = LOOP.format(ns=NS, direction=direction, type_id=p["type_id"], size=len(data),
                      literal="".join(f"\\{x:02x}" for x in data))
    wasm = args.output / f"{p['name']}-{direction}.wasm"
    subprocess.run(["wat2wasm", "-", "-o", wasm], input=wat.encode(), check=True)
    imports, _ = helper["require_entry"](wasm.read_bytes())
    rights = helper["runtime_permissions"](imports, {"clock_time_get": ("monotonic-clock",),
                                                     "fd_write": ("stdout.write",)})
    return wasm, rights, len(data), api.decode(data)


def measure(args, api, helper, direction):
    p = api.route
    before = prepare(args, api, helper, direction)
    after, after_profile = before, p["profile"]
    if args.full_site:
        from robot_state import RobotState
        full = RobotState(p["name"] + "-full@1.0.0")
        after = prepare(args, full, helper, direction)
        after_profile = full.route["profile"]
        legacy, upgraded = before[-1], after[-1]
        assert legacy.stamp_ns == upgraded.sec * 10**9 + upgraded.nanosec
        order = sorted(range(len(upgraded.name)), key=upgraded.name.__getitem__)
        assert legacy.names == tuple(upgraded.name[i] for i in order)
        for key in ("position", "velocity", "effort"):
            channel = getattr(upgraded, key)
            assert getattr(legacy, key) == (tuple(channel[i] for i in order) if channel else ())
    for mode in ("int", "aot"):
        timings = {"before": [], "after": []}
        for label in ("before", "after", "after", "before"):
            wasm, rights, _, _ = before if label == "before" else after
            tag = p["profile"] if label == "before" else after_profile
            command = [getattr(args, label), "--runtime-" + mode, "--runtime-compile-threads", "1",
                       "--runtime-llvm-jit-cache-path", "disable", "--wasm-set-main-module-name", "main",
                       "--ros-scene-create", "robot", "--ros-scene-bind", "robot", "main",
                       "--ros-scene", "robot", "platform_extension.version", NS, tag,
                       "--ros-scene", "robot", "platform_extension", NS, "enable", *rights, "--run", wasm]
            elapsed = subprocess.check_output(command, timeout=120)
            timings[label].extend(n / 12000 for n in struct.unpack("<11Q", elapsed))
        stats = {k: dict(median=round(statistics.median(v), 2), p95=round(sorted(v)[20], 2))
                 for k, v in timings.items()}
        print(json.dumps(dict(profile=p["name"], size=before[2], after_size=after[2], after_profile=after_profile,
                              mode=mode, method=direction, ns=stats)),
              flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "after", "output", "samples", "sdk"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--profile", action="append")
    parser.add_argument("--full-site", action="store_true",
                        help="compare sorted site packets with full ROS packets for the same observations")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(args.sdk / "platform"))
    from robot_state import RobotState
    helper = runpy.run_path(str(args.sdk / "src/xmake/run_guest.py"))
    if args.full_site and not args.profile:
        args.profile = [name + "-site" for name in ("tesla-optimus", "boston-dynamics-atlas",
                                                    "boston-dynamics-stretch", "agility-digit")]
    for name in args.profile or ["mj-bd-atlas", "mj-bd-stretch", "mj-agility-digit-v3", "mj-iit-softfoot",
                                 "agility-digit-llapi", "tesla-optimus-site"]:
        for method in ("encode", "decode"):
            measure(args, RobotState(name + "@1.0.0"), helper, method)
