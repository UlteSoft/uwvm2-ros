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


def platform_flags(path, entry):
    flags = command(dict(file=path, libraries=[]))
    return [*flags[:flags.index("--ros-scene")], "--ros-scene", "robot", "platform_extension",
            entry["extension_module"], "enable", "--run", path]


def tag_fault(output, width):
    # Require a fault on the crossing word, including the raw ADM bits.
    address = (0x0f000400 if width == 32 else 0x0fff000000000400) + 9
    lines = {line.strip() for line in output.decode(errors="replace").splitlines()}
    return {"Reason: memory tag mismatch", "Exit status: 122", "Memory index: 1",
            f"Pointer: {address}", "Granule: 1040", "Pointer tag: 0", "Allocation tag: 1"} <= lines


def state_sources(variant):
    """Exact guest source, expected VM status and secondary pointer width."""
    if variant == "workspaces":
        return {"robot_state": (Path(__file__).with_name("state_workspace_guest.c").read_text(), 0, 0)}
    if variant == "wide-boundaries":
        fixture = Path(__file__).with_name("state_wide_boundary_guest.c").read_text()
        return {f"state-wide-{kind}": (f"#define WROS_TEST_{kind.upper()} 1\n" + fixture, 121, 64)
                for kind in ("source", "destination", "length", "empty", "wrap")}
    variants = {"tag-boundaries": ("word",), "bulk-boundaries": ("bulk", "end", "empty")}
    fixture = Path(__file__).with_name("state_tag_boundary_guest.c").read_text()
    cases = {}
    for kind in variants[variant]:
        for width in (32, 64):
            for op in ("read", "write"):
                prefix = "tag" if kind in ("bulk", "word") else "bounds"
                suffix = "" if kind == "word" else "-" + kind
                text = (f"#define WROS_TEST_WIDTH {width}\n#define WROS_TEST_WRITE {int(op == 'write')}\n"
                        f"#define WROS_TEST_{kind.upper()} 1\n" + fixture)
                cases[f"state-{prefix}-{width}-{op}{suffix}"] = (text, 122 if prefix == "tag" else 121, width)
    return cases


def valid_result(code, output, expected, width):
    if code != expected:
        return False
    if expected == 122:
        return tag_fault(output, width)
    if expected == 121:
        return b"memory access out of bounds" in output and b"Exit status: 121" in output
    return expected == 0 and b"[crash]" not in output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("sdk", "compiler", "output", "runtime"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--targets", nargs="+", default=["wasm32", "wasm64", "wasm64_adm16"])
    parser.add_argument("--shared", action="store_true", help="use atomic staging on shared memory 1")
    parser.add_argument("--bridges", action="store_true",
                        help="test the common Ada, Fortran, MoonBit, Pascal and Swift platform bridge")
    parser.add_argument("--state-workspaces", action="store_true",
                        help="use guest.h with memory 0 and five distinct secondary workspaces")
    parser.add_argument("--state-tag-boundaries", action="store_true",
                        help="check mixed-width tagged copies with a compiler supporting typed memtag.store")
    parser.add_argument("--state-bulk-boundaries", action="store_true",
                        help="check typed memory.copy tag and end-of-memory faults in both directions")
    parser.add_argument("--state-wide-boundaries", action="store_true",
                        help="check high memory64 offsets, 64-bit lengths and empty transfers")
    args = parser.parse_args()
    boundaries = args.state_tag_boundaries or args.state_bulk_boundaries or args.state_wide_boundaries
    if sum((args.state_tag_boundaries, args.state_bulk_boundaries, args.state_wide_boundaries)) > 1:
        parser.error("select only one boundary test")
    if boundaries and (args.shared or args.state_workspaces or args.bridges):
        parser.error("the boundary test uses private memory 1 and its own expected fault")
    if args.state_workspaces and (args.shared or args.bridges):
        parser.error("the state workspace test already combines private and shared C and C++ memory access")
    verify_gate()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    if boundaries or args.state_workspaces:
        variant = ("wide-boundaries" if args.state_wide_boundaries else
                   "bulk-boundaries" if args.state_bulk_boundaries else
                   "tag-boundaries" if args.state_tag_boundaries else "workspaces")
        platforms = state_sources(variant)
    else:
        platforms = json.loads((args.sdk/"src/platform/platform_contracts.json").read_text())["platforms"]

    def run(case):
        platform, target, lang = case
        entry = platforms[platform]
        root = args.sdk/"include/u2rosv2/platform"/platform
        src = args.output / f"{platform}-{target}.{lang}"
        if lang == "bridge":
            src = src.with_suffix(".bridge.c")
        path = Path(str(src)+".wasm")
        fault = width = 0
        if boundaries or args.state_workspaces:
            fixture, fault, width = entry
            src.write_text(fixture)
        else:
            src.write_text(source(entry, lang=="c++", args.shared, lang=="bridge"))
        extra = ["-fno-exceptions", "-fno-rtti", "-I", root/"c++"] if lang=="c++" else []
        if lang == "bridge":
            bridge = root/"fortran/wros_platform_c.c"
            for directory in ("ada", "swift", "pascal", "moonbit"):
                other = "wros_platform_imports.c" if directory == "moonbit" else bridge.name
                if (root/directory/other).read_bytes() != bridge.read_bytes():
                    raise ValueError(f"{platform} {directory} has a different indexed bridge")
            extra.append(bridge)
        if args.shared or args.state_workspaces:
            extra.append("-matomics")
        compiler = [args.compiler, target, "-x", ("c" if lang == "bridge" else lang), "-mmultimemory", "-madm", "-mmte", *extra,
                    "-I", root/"c", "-I", args.sdk/"platform/robot_state", "-isystem", args.sdk/"include/sysroot/c",
                    "-isystem", args.sdk/"include/sysroot/c/config"/("mte" if "_adm" in target else "nomte"),
                    src, "-o", path]
        if args.state_workspaces or boundaries:
            flags = command(dict(file=path, libraries=[]))
        else:
            flags = platform_flags(path, entry)
        commands = [compiler, *([args.runtime, "--runtime-"+engine, *flags] for engine in ("int", "aot"))]
        with Path(str(src)+".log").open("wb") as log:
            for step, cmd in enumerate(commands):
                expected = fault if step else 0
                result = subprocess.run(cmd, stdout=subprocess.PIPE if expected else log,
                                        stderr=subprocess.STDOUT, timeout=120)
                if expected:
                    log.write(result.stdout)
                code = result.returncode
                if not valid_result(code, result.stdout or b"", expected, width):
                    print("FAIL", *case, code, flush=True)
                    return dict(case=case, failed=list(map(str, cmd)), code=code, expected=expected)
        print("PASS", *case, flush=True)
        row = dict(case=case, code=0, sha256=sha(path))
        if fault:
            row["expected_fault"] = fault
        return row

    languages = ("bridge",) if args.bridges else ("c", "c++")
    jobs = [(p,t,l) for t in args.targets for p in platforms for l in languages]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(run, jobs))
    (args.output/"results.json").write_text(json.dumps(results, indent=2)+"\n")
    if any("failed" in c for c in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
