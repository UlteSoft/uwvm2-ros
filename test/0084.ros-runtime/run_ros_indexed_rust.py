#!/usr/bin/env python3
"""Compile each platform's Rust guest with its own staged wrrs selection."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

from run_ros_sdk_matrix import TARGETS, sha, verify_gate

MEMORIES = (
    # width, ADM, MTE/shared flags, page shift, min pages, max pages
    (64, 16, 3, 0, 65536, 65536),
    (32, 0, 0, 16, 1, 1),
    (64, 0, 0, 16, 1, 2),
    (32, 8, 0, 0, 65536, 65536),
)


def source(sample):
    arrays = []
    for key in ("guest", "wire"):
        data = bytes.fromhex(sample[key + "_hex"])
        arrays.append(f"const {key.upper()}: [u8; {len(data)}] = {list(data)};")
    return f"""#![no_std]
use uwrosv2::secondary::{{read, write}};
use wros_robot::RobotClient;

{chr(10).join(arrays)}
const SELECTOR: u64 = {sample["type_id"]};

#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {{ wros_runtime::abort() }}

#[unsafe(no_mangle)]
pub extern "C" fn _start() {{
    let mut length = [0; 8];
    let mut encoded = [0; WIRE.len()];
    let mut decoded = [0; GUEST.len()];
    for (memory, base) in [(1, 0x0fff_0000_0000_0100u64), (2, 256), (3, 256), (4, 0xab00_0100)] {{
        let client = RobotClient::new(memory, 0);
        assert!(client.encode_wire(SELECTOR as u32, false, &GUEST, &mut encoded) == Err(22));
        unsafe {{
            assert!(write(memory, base, &GUEST) == 0);
            assert!(client.encode_wire_at(SELECTOR, base, GUEST.len() as u64,
                                          base+4096, 2048, base+8192) == 0);
            assert!(read(memory, base+8192, &mut length) == 0);
            assert!(u64::from_le_bytes(length) == WIRE.len() as u64);
            assert!(read(memory, base+4096, &mut encoded) == 0 && encoded == WIRE);
            assert!(client.decode_wire_at(SELECTOR, base+4096, WIRE.len() as u64,
                                          base+12288, 2048, base+8192) == 0);
            assert!(read(memory, base+8192, &mut length) == 0);
            assert!(u64::from_le_bytes(length) == GUEST.len() as u64);
            assert!(read(memory, base+12288, &mut decoded) == 0 && decoded == GUEST);
            assert!(client.encode_wire_at(SELECTOR, base, GUEST.len() as u64,
                                          base+4096, 2048, base) == 22);
            assert!(write(memory, 65535, &[7]) == 0);
            assert!(write(memory, 65535, &[8,9]) == 22);
            assert!(read(memory, 65535, &mut length[..1]) == 0 && length[0] == 7);
            assert!(read(memory, 65536, &mut []) == 0);
            assert!(read(memory, 65537, &mut []) == 22);
        }}
    }}
    unsafe {{
        for i in [0, 5, u32::MAX] {{
            assert!(write(i, 256, &GUEST) == 22 && read(i, 256, &mut decoded) == 22);
        }}
        assert!(write(2, 0x1_0000_0100, &GUEST) == 22);
        assert!(write(4, 0x1_ab00_0100, &GUEST) == 22);
        assert!(read(3, u64::MAX-2, &mut length) == 22);
        assert!(RobotClient::new(5, 0).encode_wire_at(SELECTOR, 256, GUEST.len() as u64,
                                                       4096, 2048, 8192) == 22);
    }}
}}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("sdk", "prefixes", "output"):
        parser.add_argument("--"+key, required=True, type=Path)
    parser.add_argument("--jobs", default=1, type=int)
    parser.add_argument("--platforms", nargs="+")
    args = parser.parse_args()
    verify_gate()
    args.output.mkdir(parents=True, exist_ok=False)
    platforms = json.loads((args.sdk/"src/platform/platform_contracts.json").read_text())["platforms"]
    options = []
    for row in MEMORIES:
        options.extend(("--secondary-memory", *map(str, row)))

    def compile_guest(case):
        platform, target, lang = case
        guest = args.output / f"{platform}-{target}.{lang}"
        guest.write_text(source(platforms[platform]["wire_sample"]))
        wasm = guest.with_suffix(".rs.wasm")
        command = [args.prefixes/platform/"bin/wrrs", "--platform", platform,
                   "--no-eh", "--target", target, "--mte" if "_adm" in target else "--no-mte",
                   "--reactor", *options, guest, "-o", wasm]
        with guest.with_suffix(".log").open("wb") as log:
            result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=300)
        print("FAIL" if result.returncode else "PASS", *case, flush=True)
        return dict(case=case, code=result.returncode, sha256=None if result.returncode else sha(wasm))

    cases = [(p,t,"rs") for p in args.platforms or platforms for t in TARGETS]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(compile_guest, cases))
    (args.output/"results.json").write_text(json.dumps(results, indent=2)+"\n")
    if any(row["code"] for row in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
