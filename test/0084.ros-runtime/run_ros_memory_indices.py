#!/usr/bin/env python3
"""Probe caller-relative indices on all SDK memory imports and real platform wire samples.

The unprivileged scene has no driver grants. Nonzero results may also mean an
earlier admission check rejected the call. Valid codec controls and canaries
distinguish actual memory selection from blanket rejection.
"""
import argparse
import json
from pathlib import Path
import subprocess

from run_ros_memory_types import (Memory, CHECK, MAGIC, NS, PROFILE, TYPE, compile_guest,
                                  command, sha, verify_gate)

SCENE = "uwvm_ros_v2"
RECORD = ["i64", "i32", "i64", "i64", "i64", "i64", "i64"]
OPEN = ["i32", "i64", "i64", "i64"]
PARAMS = {"abi": [], "capability.close": ["i64"], "capability.open": OPEN}


def groups(sdk):
    contract = json.loads((sdk / "src/abi/contract.json").read_text())
    assert contract["module"] == SCENE
    for item in contract["operations"]:
        params = item["parameters"]
        assert [p["type"] for p in params] == PARAMS.get(item["name"], RECORD)
        if len(params) > 1:
            assert params[int(len(params) == 7)]["name"] == "memory"
    yield "scene", SCENE, [op["name"] for op in contract["operations"]], None
    platforms = json.loads((sdk / "src/platform/platform_contracts.json").read_text())
    for name, item in platforms["platforms"].items():
        yield name, item["extension_module"], item["host_imports"], item["wire_sample"]
    frame = (MAGIC.to_bytes(8, "little") + bytes(16)).hex()
    yield "robot_state", NS, ["profile", "version", "wire.encode", "wire.decode",
                              "feedback.submit", "feedback.take"], dict(
        guest_hex=frame, wire_hex=frame, type_id=TYPE)


def check_bytes(memory, offset, data):
    return "".join(f'(call $check (i32.eq (i32.load8_u {memory} (i{32+32*memory}.const {offset+i})) '
                   f'(i32.const {byte})))\n' for i, byte in enumerate(data))


def guest(path, module, fields, sample):
    mems = (Memory(32), Memory(64, 16, True))
    header, probes, names, valid = [], [], [], []
    tag = mems[1].metadata
    seed = bytes.fromhex(sample["guest_hex"]) if sample else bytes(16)
    wire = bytes.fromhex(sample["wire_hex"]) if sample else bytes(16)
    primary = bytes([0xc5])*8
    secondary = bytes([0x5c])*8
    data = []
    for idx, pattern in enumerate((primary, secondary)):
        for off, value in ((128, seed), (4096, pattern), (8192, pattern), (12288, pattern)):
            literal = "".join(f"\\{x:02x}" for x in value)
            data.append(f'(data (memory {idx}) (i{mems[idx].width}.const {off}) "{literal}")')
    for name in fields:
        if name in ("abi", "capability.close", "version", "profile"):
            continue
        types = PARAMS.get(name, RECORD)
        names.append(name)
        header.append(f'(import "{module}" "{name}" (func ${name} (param {" ".join(types)}) (result i32)))')

        def invoke(values):
            args = " ".join(f"({t}.const {v})" for t, v in zip(types, values, strict=True))
            return f"(call ${name} {args})"

        codec = name.endswith((".encode", ".decode"))
        key = sample["type_id"] if codec else 0
        body = []
        for index in (2, 0xffffffff):
            values = ([index, 128, len(seed), 8192] if types == OPEN else
                      [key, index, 128, len(seed), 4096, 2048, 8192])
            body.append(f"(call $check (i32.ne {invoke(values)} (i32.const 0)))")
        probes.append(f'(func $reject.{name} {" ".join(body)})')
        if codec:
            encoding = name.endswith(".encode")
            src, dst, value = (128, 4096, wire) if encoding else (4096, 12288, seed)
            size = len(seed) if encoding else len(wire)
            call = invoke([key, 1, tag+src, size, tag+dst, 2048, tag+8192])
            # A real nonzero selector must work with all ignored address bits preserved.
            valid.append((not encoding, f"(call $check (i32.eqz {call}))\n" +
                          check_bytes(1, 8192, len(value).to_bytes(8, "little")) + check_bytes(1, dst, value)))
    protect = lambda idx, pattern: "".join(check_bytes(idx, off, pattern) for off in (4096, 8192, 12288))
    wat = ["(module", *header, *(m.wat(i) for i, m in enumerate(mems)), *data, CHECK, *probes,
           '(func (export "_start")', *(f"(call $reject.{name})" for name in names),
           protect(0, primary), protect(1, secondary), *(s for _, s in sorted(valid)),
           protect(0, primary), "))"]
    assert len(valid) == (2 if sample else 0)
    compile_guest(path, "\n".join(wat), mems)
    return len(names)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("sdk", "runtime", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    verify_gate()
    args.output.mkdir(parents=True, exist_ok=True)
    cases = []
    for label, module, fields, sample in groups(args.sdk):
        path = args.output / (label + ".wasm")
        checked = guest(path, module, fields, sample)
        flags = command(dict(file=path, libraries=[]))
        flags = flags[:flags.index("--ros-scene")]
        if module == SCENE:
            for field in fields:
                flags += ["--ros-scene-interface", "robot", field, "allow"]
        else:
            flags += ["--ros-scene", "robot", "platform_extension", module, "enable"]
            if module == NS:
                flags += ["--ros-scene", "robot", "platform_extension.version", NS, PROFILE]
        for mode in ("int", "aot"):
            cmd = [args.runtime, "--runtime-" + mode, *flags, "--run", path]
            result = subprocess.run(cmd, capture_output=True, timeout=45)
            (args.output / f"{label}-{mode}.log").write_bytes(result.stdout+result.stderr)
            print(label, mode, checked, result.returncode, flush=True)
            cases.append(dict(group=label, engine=mode, imports=checked, sha256=sha(path),
                              flags=cmd[1:-1], exit=result.returncode))
    (args.output / "results.json").write_text(json.dumps(cases, indent=2)+"\n")
    if any(row["exit"] for row in cases):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
