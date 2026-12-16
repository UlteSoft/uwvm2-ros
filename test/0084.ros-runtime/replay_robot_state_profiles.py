"""Boot registered robot_state_abi.py fixtures with the disk-backed Linux test PID 1.

The chosen directory must contain one ABI's complete registry. Only the test
deadline marker is replaced, as in robot_state_abi.exercise(..., unbounded=True).
With --site-workspace, supply the corresponding check_robot_release.py output
instead. Those binaries run unchanged and receive fresh observation inputs.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import tempfile

from check_robot_release import TEST_MARKERS, changed
from replay_ros_indexed_sdk import check_memories, check_vm, memory_layout
from run_ros_memory_types import Memory
from robot_state import RobotState, ROUTES
from robot_state_abi import MARK
from robot_state_arm_matrix import ABIS, add_serial_tcg, boot, guest_lines, stage_programs
from run_scene_vm import sha, verify_gate
from verify_industrial_deployment import require


def profile_layout(wasm):
    """Match the complete set of secondary memories defined by the SDK test guests."""
    target, count, declarations = memory_layout(wasm)
    # The four C regions have normal pages, minimum 1 and maximum 2.
    regions = (Memory(32), Memory(64), Memory(64, 16), Memory(64, 16, tagged=True))
    typed = b"".join(m.binary()[:-1] + b"\x02" for m in regions)
    rust = Memory(64, 16, tagged=True, shared=True, custom=True)
    layouts = {(0, b""): "primary", (4, typed): "typed", (1, rust.binary()): "shared"}
    require((count, declarations) in layouts, "unexpected profile memory declarations")
    return target, layouts[count, declarations]


def fixtures(directory, samples, abi, *, target=None, layout=None):
    expected = None
    index, files, ledger = [], {}, []
    for i, tag in enumerate(sorted(ROUTES)):
        api = RobotState(tag)
        route = api.route
        packet = (samples / (route["name"] + ".bin")).read_bytes()
        require(api.encode(api.decode(packet)) == packet, f"sample mismatch for {tag}")
        peer = (directory / f"{i}.packet").read_bytes()
        require(peer == bytes.fromhex(route["sha256"]) + bytes(1) + packet, f"wrong contract for {tag}")
        wasm = (directory / f"{i}.wasm").read_bytes()
        require(wasm.startswith(b"\0asm\1\0\0\0") and wasm.count(MARK) == 1, f"unexpected fixture for {tag}")
        actual = profile_layout(wasm)
        if expected is None:
            expected = (target or actual[0], layout or actual[1])
        require(actual == expected, f"wrong or inconsistent ABI or layout for {tag}")
        wasm = wasm.replace(MARK, struct.pack("<Q", (1 << 63) - 1))
        index.append(f"{i} {route['key']} {tag}\n")
        files[f"{i}.wasm"] = wasm
        files[f"{i}.packet"] = peer
        for engine in ("int", "aot"):
            ledger.append(dict(host=abi, index=i, profile=tag, engine=engine, packet=sha256(packet).hexdigest(),
                               guest=sha256(wasm).hexdigest()))
    files["index"] = "".join(index).encode()
    require(ledger and files["index"] == (directory / "index").read_bytes(), "incomplete fixture index")
    return files, ledger


def site_fixtures(directory, samples, abi, workspace):
    """Use the exact site binaries built by check_robot_release.py."""
    index, files, ledger = [], {}, []
    for tag, route in sorted(ROUTES.items()):
        if route["source"] == "mujoco":
            continue
        api = RobotState(tag)
        packet = changed(api, (samples / (route["name"] + ".bin")).read_bytes())
        require(api.encode(api.decode(packet)) == packet, f"sample mismatch for {tag}")
        for target in ("wasm32", "wasm64", "wasm64_adm16"):
            path = directory / f"{route['name']}-{target}.wasm"
            wasm = path.read_bytes()
            require(not any(token in wasm for token in (*TEST_MARKERS, MARK, b"wasi_snapshot_preview1",
                                                        b"wire.encode", b"wire.decode", b"clock.read")),
                    f"unexpected dependency in {path}")
            check_memories(wasm, target, workspace == "shared")
            i = len(index)
            label = f"{tag}-{target}"
            index.append(f"{i} {route['key']} {label}\n")
            files[f"{i}.wasm"] = wasm
            files[f"{i}.packet"] = bytes.fromhex(route["sha256"]) + bytes(1) + packet
            for engine in ("int", "aot"):
                ledger.append(dict(host=abi, index=i, profile=tag, engine=engine, packet=sha256(packet).hexdigest(),
                                   guest=sha256(wasm).hexdigest(), workspace=workspace, target=target))
    require(ledger, "no site profiles")
    files["index"] = "".join(index).encode()
    return files, ledger


def audit(args, fixtures, ledger):
    image = (args.output / "state.ext4").resolve(strict=True)
    programs = {"init": args.output / "init", "opt/vm": args.host / "uwvm2-ros",
                "opt/driver": args.host / "state-driver", "opt/provisioner": args.host / "attachment-provisioner"}
    with tempfile.TemporaryDirectory(dir=args.output) as tmp:
        for directory in ("fixtures", "opt", "init"):
            subprocess.run(["/usr/sbin/debugfs", "-R", f"rdump /{directory} .", image],
                           cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        require(not any(path.is_symlink() for path in Path(tmp).rglob("*")), "unexpected link on guest disk")
        folder = Path(tmp) / "fixtures"
        require({p.name for p in folder.iterdir()} == set(fixtures), "unexpected disk contents")
        for name, data in fixtures.items():
            require((folder / name).read_bytes() == data, f"wrong guest input {name}")
        for key, program in programs.items():
            require(sha(Path(tmp) / key) == sha(program), f"unexpected guest program {key}")
    lines = guest_lines(args.output / "serial.log", getattr(args, "serial_tcg", False))
    if args.aot_policy:
        require([line for line in lines if line.startswith("AOT_POLICY ")] == ["AOT_POLICY " + args.aot_policy],
                "different AOT policy")
    expected = []
    for r in ledger:
        label = r["profile"] + ("-" + r["target"] if "target" in r else "")
        expected.append(f"PASS {r['index']} {r['engine']} {label}")
    require([s for s in lines if s.startswith(("PASS ", "DRIVER_FAIL ", "STATE_DONE "))] ==
            expected + [f"STATE_DONE {len(ledger)}"], "incomplete or reordered attachment results")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("compiled", "samples", "output", "host"):
        parser.add_argument("--" + key, type=Path, required=True)
    for key in ("cc", "kernel", "sysroot", "qemu"):
        parser.add_argument("--" + key, type=Path)
    parser.add_argument("--site-workspace", choices=("private", "shared"),
                        help="run site probes built with the corresponding --workspace setting")
    parser.add_argument("--target", choices=("wasm32", "wasm64", "wasm64_adm16"),
                        help="require this primary ABI across the profile set")
    parser.add_argument("--layout", choices=("primary", "typed", "shared"),
                        help="require only memory 0, four typed regions, or one shared custom-page region")
    parser.add_argument("--audit-disk", action="store_true")
    parser.add_argument("--aot-policy", choices=("fast-compile", "default", "balanced", "max"))
    parser.set_defaults(provisioner=None)
    add_serial_tcg(parser)
    args = parser.parse_args()
    verify_gate()
    if args.host.name not in ABIS or (not args.audit_disk and not all((args.cc, args.kernel, args.sysroot, args.qemu))):
        parser.error("expected an ARM ABI host directory, plus cc, kernel, sysroot and qemu for a fresh boot")
    check_vm(args.host / "uwvm2-ros", args.host.name)
    if args.site_workspace:
        if args.target or args.layout:
            parser.error("--site-workspace requires all three ABIs and selects its own layout")
        inputs, ledger = site_fixtures(args.compiled, args.samples, args.host.name, args.site_workspace)
    else:
        inputs, ledger = fixtures(args.compiled, args.samples, args.host.name,
                                  target=args.target, layout=args.layout)
    if not args.audit_disk:
        args.output.mkdir(parents=True)
        files = stage_programs(args)
        for name, data in inputs.items():
            path = args.output / name
            path.write_bytes(data)
            files["fixtures/" + name] = path
        boot(args, files)
    audit(args, inputs, ledger)
    for record in ledger:
        if getattr(args, "serial_tcg", False):
            record["serial_tcg"] = True
        print(json.dumps(record))


if __name__ == "__main__":
    main()
