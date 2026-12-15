#!/usr/bin/env python3
"""Run platform C, C++ and optional foreign-language bridges against VM imports.

The compiler argument uses the same freestanding target wrapper as robot_state_abi.
Both plain C pointers and nonzero offsets are tested in the very same module.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

from run_ros_memory_types import command, sha, verify_gate


def source(item, cpp, shared, bridge=False):
    ident = item["ident"]
    sample = item["wire_sample"]
    raw, wire = (bytes.fromhex(sample[k + "_hex"]) for k in ("guest", "wire"))
    selector = sample["type_id"]
    prefix = f"uwrosv2_{ident}_client"
    if cpp:
        header = "robot.hpp"
        client = f"uwrosv2::{ident}::RobotClient client(1);"
        method = lambda name: f"client.{name}("
    else:
        header = "robot.h"
        client = f"{prefix}_t client = {prefix}_init(1, 0);"
        method = lambda name: f"{prefix}_{name}(&client, "
    # Test the externally linked bridge with its actual declaration. The
    # included C client also lets us check the memory-zero pointer guard.
    declarations = "" if not bridge else """
uint32_t wros_plat_encode_at(uint64_t, uint32_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t);
uint32_t wros_plat_decode_at(uint64_t, uint32_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t);
"""
    def at(name, slot=1):
        if bridge:
            return f"wros_plat_{name}_at({selector}u, {slot}u, "
        return method(name + "_wire_at") + f"{selector}u, "

    invalid = f"CHECK({at('encode', 2)}base, sizeof src, base+4096, 2048, base+8192) == 22);" if bridge else ""
    return f"""#include <uwrosv2/{ident}/{header}>
{declarations}
#include "memory.h"
__builtin_wasm_memory_define_pages(1,64,16,{3 if shared else 1},65536,65536,"",0);
WROS_STATE_DEFINE_{"SHARED_" if shared else ""}MEMORY(exchange, wasm64_adm16, 1, 0)
#define CHECK(x) do {{ if (!(x)) __builtin_trap(); }} while (0)
static const uint8_t src[] = {{{','.join(map(str,raw))}}};
static const uint8_t wire[] = {{{','.join(map(str,wire))}}};
__attribute__((export_name("_start"))) void run(void) {{
    {client}
    exchange_pointer p = __builtin_wasm_memtag_pointer_insert((exchange_pointer)UINT64_C(0xffff000000000100), 0);
    uint64_t base = (uint64_t)p;
    CHECK(base > UINT32_MAX);
    uint64_t used = 0;
    uint8_t dummy = 0;
    CHECK({method("encode_wire")}{selector}u, 0, src, sizeof src, &dummy, 1, &used) == 22);
    wros_state_memory m;
    CHECK(exchange_bind(&m, p, 65536) == 22);
    CHECK(!exchange_bind(&m, p, 16384));
    CHECK(m.index == 1 && m.address == base);
    m.copy(base, (void *)src, sizeof src, 1);
    uint8_t bytes[2048];
    {invalid}
    CHECK(!{at("encode")}base, sizeof src, base+4096, 2048, base+8192));
    m.copy(base+8192, &used, 8, 0);
    CHECK(used == sizeof wire);
    m.copy(base+4096, bytes, sizeof wire, 0);
    for (unsigned i = 0; i != sizeof wire; ++i) CHECK(bytes[i] == wire[i]);
    CHECK(!{at("decode")}base+4096, sizeof wire, base+12288, 2048, base+8192));
    m.copy(base+8192, &used, 8, 0);
    CHECK(used == sizeof src);
    m.copy(base+12288, bytes, sizeof src, 0);
    for (unsigned i = 0; i != sizeof src; ++i) CHECK(bytes[i] == src[i]);
    CHECK({at("encode")}base, sizeof src, base+4096, 2048, base) == 22);
}}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("sdk", "compiler", "output", "runtime"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--targets", nargs="+", default=["wasm32", "wasm64", "wasm64_adm16"])
    parser.add_argument("--shared", action="store_true", help="use atomic staging on shared memory 1")
    parser.add_argument("--bridges", action="store_true",
                        help="test the common Ada, Fortran, MoonBit, Pascal and Swift platform bridge")
    args = parser.parse_args()
    verify_gate()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    platforms = json.loads((args.sdk/"src/platform/platform_contracts.json").read_text())["platforms"]

    def run(case):
        platform, target, lang = case
        entry = platforms[platform]
        root = args.sdk/"include/u2rosv2/platform"/platform
        src = args.output / f"{platform}-{target}.{lang}"
        if lang == "bridge":
            src = src.with_suffix(".bridge.c")
        path = Path(str(src)+".wasm")
        src.write_text(source(entry, lang=="c++", args.shared, lang=="bridge"))
        extra = ["-fno-exceptions", "-fno-rtti", "-I", root/"c++"] if lang=="c++" else []
        if lang == "bridge":
            bridge = root/"fortran/wros_platform_c.c"
            for directory in ("ada", "swift", "pascal", "moonbit"):
                other = "wros_platform_imports.c" if directory == "moonbit" else bridge.name
                if (root/directory/other).read_bytes() != bridge.read_bytes():
                    raise ValueError(f"{platform} {directory} has a different indexed bridge")
            extra.append(bridge)
        if args.shared:
            extra.append("-matomics")
        compiler = [args.compiler, target, "-x", ("c" if lang == "bridge" else lang), "-mmultimemory", "-madm", "-mmte", *extra,
                    "-I", root/"c", "-I", args.sdk/"platform/robot_state", "-isystem", args.sdk/"include/sysroot/c",
                    "-isystem", args.sdk/"include/sysroot/c/config"/("mte" if "_adm" in target else "nomte"),
                    src, "-o", path]
        flags = command(dict(file=path, libraries=[]))
        flags = [*flags[:flags.index("--ros-scene")], "--ros-scene", "robot", "platform_extension",
                 entry["extension_module"], "enable", "--run", path]
        commands = [compiler, *([args.runtime, "--runtime-"+engine, *flags] for engine in ("int", "aot"))]
        with Path(str(src)+".log").open("wb") as log:
            for cmd in commands:
                code = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=120).returncode
                if code:
                    print("FAIL", *case, code, flush=True)
                    return dict(case=case, failed=list(map(str, cmd)), code=code)
        print("PASS", *case, flush=True)
        return dict(case=case, code=0, sha256=sha(path))

    languages = ("bridge",) if args.bridges else ("c", "c++")
    jobs = [(p,t,l) for t in args.targets for p in platforms for l in languages]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(run, jobs))
    (args.output/"results.json").write_text(json.dumps(results, indent=2)+"\n")
    if any(c["code"] for c in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
