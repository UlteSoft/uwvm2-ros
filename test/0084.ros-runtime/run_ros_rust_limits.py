#!/usr/bin/env python3
"""Check a real memory64 address above 4 GiB and a wrong WasmMTE tag from wrrs."""
import argparse
import json
from pathlib import Path
import subprocess

from run_ros_sdk_matrix import ENGINES, TARGETS, flags, sha, verify_gate


def source(sample, fault):
    data = bytes.fromhex(sample["guest_hex"])
    wire = bytes.fromhex(sample["wire_hex"])
    return f"""#![no_std]
use uwrosv2::secondary::{{read, write}};
use wros_robot::RobotClient;
#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {{ wros_runtime::abort() }}

#[unsafe(no_mangle)]
pub extern "C" fn _start() {{
    let client = RobotClient::new(1, 0);
    let high = 0x1_0000_0100u64;
    let mut bytes = [0u8; {len(wire)}];
    let mut count = [0; 8];
    unsafe {{
        if {str(fault).lower()} {{
            // The fresh secondary has allocation tag zero.
            let _ = read(1, 0x1000_0000_0000_0100, &mut count);
            wros_runtime::abort();
        }}
        assert!(write(1, 256, &[37]) == 0);
        assert!(write(1, high, &{list(data)}) == 0);
        assert!(read(1, 256, &mut bytes[..1]) == 0 && bytes[0] == 37);
        assert!(client.encode_wire_at({sample["type_id"]}, high, {len(data)}, high+4096,
                                      bytes.len() as u64, high+8192) == 0);
        assert!(read(1, high+4096, &mut bytes) == 0 && bytes == {list(wire)});
        assert!(read(1, high+8192, &mut count) == 0 && u64::from_le_bytes(count) == {len(wire)});
        assert!(read(1, 0x1_0000_fffc, &mut count) == 22);
    }}
}}
"""


def main():
    verify_gate()
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("sdk", "prefix", "output", "runtime"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--platform", default="abb")
    parser.add_argument("--wide", action="store_true", help="include sparse cases on 64-bit hosts")
    args = parser.parse_args()
    entry = json.loads((args.sdk/"src/platform/platform_contracts.json").read_text())["platforms"][args.platform]
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    cases = [("tag", (64, 16, 3, 0, 65536, 65536), 122)]
    if args.wide:
        cases.append(("wide", (64, 0, 0, 16, 65537, 65537), 0))
    results, lines = [], []
    for name, geometry, expected in cases:
        app = out/(name+".rs")
        app.write_text(source(entry["wire_sample"], expected != 0))
        for target in TARGETS:
            path = out/f"{name}-{target}.wasm"
            compiler = [args.prefix/"bin/wrrs", "--platform", args.platform, "--reactor",
                        "--no-eh", "--target", target, "--mte" if "_adm" in target else "--no-mte",
                        "--secondary-memory", *map(str, geometry), app, "-o", path]
            with (out/(path.name+".log")).open("wb") as log:
                subprocess.run(compiler, check=True, timeout=300, stdout=log, stderr=subprocess.STDOUT)
            for engine in ENGINES:
                verify_gate()
                key = f"{name}-{target}-{engine}"
                params = flags(entry["extension_module"], path.name, engine)
                if name == "wide":
                    budget = str(5 << 30)
                    params = ["--wasm-set-resource-limit", "runtime", "memory-single-bytes", budget,
                              "--wasm-set-resource-limit", "runtime", "memory-live-bytes", budget,
                              "--wasm-policy-global", "init.allocation-bytes", budget,
                              "--wasm-set-resource-limit", "initializer", "allocation-bytes", budget, *params]
                lines.append(" ".join([key, str(expected), *params]))
                test = subprocess.run([args.runtime.resolve(), *params], cwd=out, capture_output=True, timeout=150)
                data = test.stdout + test.stderr
                (out/(key+".log")).write_bytes(data)
                passed = test.returncode == expected and (not expected or b"Memory tag mismatch in memory 1" in data)
                results.append(dict(name=key, passed=passed, status=test.returncode, sha256=sha(path)))
                print("PASS" if passed else "FAIL", key, test.returncode, flush=True)
    (out/"argv").write_text("\n".join(lines)+"\n")
    (out/"results.json").write_text(json.dumps(results, indent=2)+"\n")
    if not all(row["passed"] for row in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
