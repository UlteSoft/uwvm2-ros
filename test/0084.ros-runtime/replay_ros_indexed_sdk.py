#!/usr/bin/env python3
"""Replay a complete indexed SDK build on Linux, or audit a finished ARM test disk.

Use run_ros_indexed_sdk.py with the default three targets to populate the four
platform-* directories below --compiled. Use the same SDK checkout for replay.
For --state, point --compiled to the matching --state-* output directory.
Use --also-state VARIANT DIRECTORY to batch additional complete state matrices
in one boot. Pass the same arguments in the same order for --audit-disk.
Set PYTHONPATH to the SDK's platform directory and work in a disk-backed .tmp.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import tempfile

from robot_state_arm_matrix import ABIS, add_serial_tcg, boot, guest_lines, stage_libraries
from run_ros_indexed_sdk import platform_flags, source, state_sources, valid_result
from run_ros_memory_types import Memory, command, read_uleb as decode_uleb
from run_scene_vm import sha, verify_gate


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def read_uleb(data, offset, bits=32):
    value, end = decode_uleb(data, offset, bits)
    require(value < 1 << bits, "unsigned LEB exceeds field width")
    return value, end


def check_imports(section):
    # A memory import would silently renumber both local memories. These
    # freestanding probes need only function imports, including the ROS calls.
    count, pos = read_uleb(section, 0)
    for _ in range(count):
        for _ in range(2):
            size, pos = read_uleb(section, pos)
            pos += size
        require(section[pos:pos + 1] == b"\0", "unexpected non-function import")
        _, pos = read_uleb(section, pos + 1)
    require(pos == len(section), "invalid import section")


def memory_layout(data):
    """Check the actual Wasm declarations, independently of directory names."""
    require(data[:8] == b"\0asm\1\0\0\0", "bad Wasm header")
    expected_flags = {"wasm32": 0, "wasm64": 4, "wasm64_adm16": 4 | 16 | 32}
    sections = {}
    offset = 8
    try:
        while offset < len(data):
            kind = data[offset]
            size, start = read_uleb(data, offset + 1)
            offset = start + size
            require(offset <= len(data), "truncated Wasm section")
            if kind in (2, 5):
                require(kind not in sections, "duplicate import or memory section")
                sections[kind] = data[start:offset]
        if 2 in sections:
            check_imports(sections[2])
        require(5 in sections, "missing memory section")
        section = sections[5]
        count, pos = read_uleb(section, 0)
        require(count > 0, "missing primary memory")
        flags, pos = read_uleb(section, pos)
        target = next((name for name, value in expected_flags.items() if flags & ~1 == value), None)
        require(target, "unexpected primary pointer ABI or MTE")
        if flags & 16:
            adm, pos = read_uleb(section, pos)
            require(adm == 16, "invalid primary ADM width")
        width = 64 if flags & 4 else 32
        minimum, pos = read_uleb(section, pos, width)
        page_limit = 1 << (width - 16 - (16 if flags & 16 else 0))
        require(0 < minimum <= page_limit, "invalid primary storage")
        if flags & 1:
            maximum, pos = read_uleb(section, pos, width)
            require(minimum <= maximum <= page_limit, "invalid primary memory limits")
        return target, count - 1, section[pos:]
    except IndexError as exc:
        raise ValueError("truncated Wasm declaration") from exc


def check_memories(data, target, shared):
    workspace = Memory(64, ignored=16, tagged=True, shared=shared, custom=True)
    require(memory_layout(data) == (target, 1, workspace.binary()),
            "different primary ABI, workspace type, limits or page size")


def plan(sdk, compiled, host):
    registry = json.loads((sdk / "src/platform/platform_contracts.json").read_text())["platforms"]
    require(registry, "empty registry")
    targets = ("wasm32", "wasm64", "wasm64_adm16")
    files, jobs = {}, []
    for variant in ("private", "shared", "bridge", "bridge-shared"):
        directory = compiled / ("platform-" + variant)
        rows = json.loads((directory / "results.json").read_text())
        languages = ("bridge",) if variant.startswith("bridge") else ("c", "c++")
        wanted = {(p, t, l) for p in registry for t in targets for l in languages}
        require(len(rows) == len(wanted) and {tuple(r["case"]) for r in rows} == wanted,
                f"incomplete or duplicate cases in {variant}")
        for row in rows:
            platform, target, lang = row["case"]
            require(type(row["code"]) is int and row["code"] == 0 and "failed" not in row, row)
            suffix = "bridge.c" if lang == "bridge" else lang
            name = f"{platform}-{target}.{suffix}.wasm"
            require(re.fullmatch(r"[a-z0-9_+.-]+", name), name)
            path = directory / name
            require(sha(path) == row["sha256"], path)
            shared = variant.endswith("shared")
            require(path.with_suffix("").read_text() == source(registry[platform], lang == "c++", shared,
                                                              lang == "bridge"), "different SDK test source")
            check_memories(path.read_bytes(), target, shared)
            fixture = variant + "-" + name
            files["fixtures/" + fixture] = path
            flags = platform_flags(fixture, registry[platform])
            require(all(word and not any(c.isspace() for c in word) for word in flags), flags)
            for engine in ("int", "aot"):
                key = fixture + "-" + engine
                args = ["--runtime-" + engine, "--wasm-policy-global", "runtime.llvm.policy",
                        "fast-compile", *flags]
                receipt = dict(host=host, variant=variant, case=row["case"], mode=engine, sha256=row["sha256"])
                jobs.append((key, args, receipt))
    require(len(files) * 2 == len(jobs), "colliding fixture names")
    return files, jobs


def state_plan(compiled, host, variant):
    cases = state_sources(variant)
    rows = json.loads((compiled / "results.json").read_text())
    wanted = {(p, t, l) for p in cases for t in ("wasm32", "wasm64", "wasm64_adm16") for l in ("c", "c++")}
    require(len(rows) == len(wanted) and {tuple(r["case"]) for r in rows} == wanted,
            f"incomplete or duplicate cases in {variant}")
    files, jobs = {}, []
    for row in rows:
        case, target, lang = row["case"]
        text, status, width = cases[case]
        require(type(row["code"]) is int and row["code"] == 0 and "failed" not in row and
                row.get("expected_fault", 0) == status, row)
        name = f"{case}-{target}.{lang}.wasm"
        path = compiled / name
        require(path.with_suffix("").read_text() == text and sha(path) == row["sha256"], path)
        files["fixtures/" + name] = path
        flags = command(dict(file=name, libraries=[]))
        for engine in ("int", "aot"):
            args = ["--runtime-" + engine, "--wasm-policy-global", "runtime.llvm.policy", "fast-compile", *flags]
            receipt = dict(host=host, case=row["case"], mode=engine, status=status, width=width, sha256=row["sha256"])
            jobs.append((f"{case}-{target}-{lang}-{engine}", args, receipt))
    return files, jobs


STATE_VARIANTS = ("workspaces", "tag-boundaries", "bulk-boundaries", "wide-boundaries")


def combined_state_plan(host, suites):
    """Share a boot and disk while keeping each fixture in a fresh VM process."""
    files, jobs, seen, keys = {}, [], set(), set()
    for variant, directory in suites:
        require(variant in STATE_VARIANTS and variant not in seen, f"invalid or repeated suite {variant}")
        seen.add(variant)
        inputs, cases = state_plan(Path(directory), host, variant)
        require(files.keys().isdisjoint(inputs), "duplicate state fixture")
        files.update(inputs)
        for case in cases:
            require(case[0] not in keys, "duplicate state test key")
            keys.add(case[0])
            jobs.append(case)
    require(jobs, "empty replay")
    return files, jobs


def native(vm, files, jobs, workers):
    def execute(job):
        _, args, receipt = job
        path = files["fixtures/" + args[-1]]
        result = subprocess.run([vm, *args[:-1], path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=120)
        require(valid_result(result.returncode, result.stdout, receipt.get("status", 0), receipt.get("width", 0))
                and sha(path) == receipt["sha256"],
                (path, result.returncode, result.stdout[:512]))

    with ThreadPoolExecutor(workers) as pool:
        for _ in pool.map(execute, jobs):
            pass


def audit_disk(folder, vm, files, index, jobs, serial_tcg=False):
    """Check the actual guest inputs as well as the ordered PID 1 results."""
    image = (folder / "state.ext4").resolve(strict=True)
    require((folder / "index").read_bytes() == index, "changed launch index")
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        root = Path(temp)
        for request in ("rdump /fixtures .", "dump /opt/vm vm", "dump /init init"):
            subprocess.run(["/usr/sbin/debugfs", "-R", request, image], cwd=root, check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        require(not any(path.is_symlink() for path in root.rglob("*")), "unexpected link on guest disk")
        require(sha(root / "vm") == sha(vm) and sha(root / "init") == sha(folder / "init"),
                "different guest programs")
        require((root / "fixtures/index").read_bytes() == index, "different disk launch index")
        names = {str(p.relative_to(root)) for p in (root / "fixtures").iterdir()}
        require(names == set(files) | {"fixtures/index"}, "unexpected fixture set")
        actual = {key: sha(root / key) for key in files}
        require(set(actual) == {"fixtures/" + args[-1] for _, args, _ in jobs}, "unreferenced fixture")
        for _, args, row in jobs:
            require(actual["fixtures/" + args[-1]] == row["sha256"], args[-1])
    lines = guest_lines(folder / "serial.log", serial_tcg)
    events = [line for line in lines if line.startswith(("PASS ", "FAIL ", "MATRIX_DONE "))]
    expected = [f"PASS {key} {row.get('status', 0)}" for key, _, row in jobs]
    require(events == expected + [f"MATRIX_DONE {len(jobs)} 0"], "incomplete or reordered serial log")


def arm(args, vm, files, jobs):
    index = "".join(" ".join([key, str(row.get("status", 0)), *flags]) + "\n" for key, flags, row in jobs).encode()
    if not args.audit_disk:
        args.output.mkdir(parents=True, exist_ok=False)
        init = args.output / "init"
        source = Path(__file__).parent / "indexed_clients/host-init.c"
        subprocess.run([args.cc, "-O2", "-Wall", "-Wextra", source, "-o", init], check=True)
        programs = stage_libraries(args, {"init": init, "opt/vm": vm})
        schedule = args.output / "index"
        schedule.write_bytes(index)
        boot(args, {**programs, **files, "fixtures/index": schedule})
    audit_disk(args.output, vm, files, index, jobs, getattr(args, "serial_tcg", False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sdk", "compiled", "host"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("cc", "sysroot", "qemu", "kernel", "output"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--state", choices=STATE_VARIANTS,
                        help="replay the matching robot_state guest directory including expected failures")
    parser.add_argument("--also-state", action="append", nargs=2, metavar=("VARIANT", "DIRECTORY"),
                        default=[], help="add a complete state suite to the same disk and ordered audit")
    parser.add_argument("--audit-disk", action="store_true", help="audit an existing ARM run without booting")
    parser.add_argument("--jobs", type=int, default=1, help="parallel native executions")
    add_serial_tcg(parser)
    args = parser.parse_args()
    verify_gate()
    host = args.host.name
    vm = args.host / "uwvm2-ros"
    if host not in (*ABIS, "x86_64", "i686") or args.jobs < 1:
        parser.error("expected a supported host directory and positive job count")
    check_vm(vm, host)
    if args.also_state and not args.state:
        parser.error("--also-state requires --state")
    if args.state:
        files, jobs = combined_state_plan(host, [(args.state, args.compiled), *args.also_state])
    else:
        files, jobs = plan(args.sdk, args.compiled, host)
    if host in ABIS:
        if not args.output or (not args.audit_disk and not all((args.cc, args.sysroot, args.qemu, args.kernel))):
            parser.error("ARM needs --output and fresh boots need --cc --sysroot --qemu --kernel")
        arm(args, vm, files, jobs)
    else:
        if args.audit_disk or args.serial_tcg:
            parser.error("--audit-disk and --serial-tcg require an ARM guest")
        native(vm, files, jobs, args.jobs)
    for _, _, row in jobs:
        if getattr(args, "serial_tcg", False):
            row["serial_tcg"] = True
        print(json.dumps(row))


def check_vm(vm, host):
    with vm.open("rb") as binary:
        header = binary.read(52)
    elf = {"x86_64": (2, 62), "i686": (1, 3), "arm": (1, 40), "armhf": (1, 40), "aarch64": (2, 183)}
    require(len(header) == 52 and header[:4] == b"\x7fELF" and header[5] == 1 and
            (header[4], int.from_bytes(header[18:20], "little")) == elf[host], "VM architecture mismatch")
    if host in ("arm", "armhf"):
        require(int.from_bytes(header[36:40], "little") & 0x600 == (0x400 if host == "armhf" else 0x200),
                "VM float ABI mismatch")


if __name__ == "__main__":
    main()
