"""Full-system counterpart of robot_state_site_matrix.py.

Run one host/language at a time on private disk with PYTHONPATH set to
SDK/platform. The VM and driver execute inside the guest kernel. This is
a test provisioner run. Signed CLI deployments have their own verifier.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from check_robot_release import changed, TEST_MARKERS
from indexed_clients.guest_disk import make, disk_drive
from robot_state import RobotState
from robot_state_digit_stream import trajectory
from verify_industrial_deployment import PROFILES, TARGETS, require, sha

ABIS = {
    "arm": ("arm-linux-gnueabi", "ld-linux.so.3"),
    "armhf": ("arm-linux-gnueabihf", "ld-linux-armhf.so.3"),
    "aarch64": ("aarch64-linux-gnu", "ld-linux-aarch64.so.1"),
}
LANGUAGES = ("c", "c++", "objective-c", "objective-c++", "rust")


SERIAL_TCG_HEADER = "QEMU_TCG single vcpus=2 clock=default"


def add_serial_tcg(parser):
    parser.add_argument("--serial-tcg", action="store_true",
                        help="diagnostic ARM run with two vCPUs on one TCG thread and the default guest clock")


def guest_lines(log, serial_tcg=False):
    """Keep serialized TCG diagnostics separate from default and instruction-clock runs."""
    lines = log.read_text(errors="replace").splitlines()
    headers = [line for line in lines if line.startswith("QEMU_TCG ")]
    require(headers == ([SERIAL_TCG_HEADER] if serial_tcg else []) and lines[:len(headers)] == headers,
            "wrong QEMU TCG mode")
    require(not any("Kernel panic - " in line for line in lines), "guest kernel panic")
    return lines[len(headers):]


def stage_programs(args, *, max_stream_frames=None):
    init = args.output / "init"
    flags = [f'-DWROS_MATRIX_AOT_POLICY="{args.aot_policy}"'] if args.aot_policy else []
    if max_stream_frames is not None:
        require(0 < max_stream_frames < 2**32, "invalid replay count")
        flags.append(f"-DWROS_MATRIX_STREAM={max_stream_frames}")
        if getattr(args, "signed", False):
            flags.append("-DWROS_MATRIX_SIGNED_STATE")
        if getattr(args, "timings", False):
            flags.append("-DWROS_MATRIX_TIMINGS")
    subprocess.run([args.cc, "-O2", "-Wall", "-Wextra", *flags,
                    Path(__file__).with_name("guest_session_arm_init.c"), "-o", init], check=True)
    files = {"init": init, "opt/vm": args.host / "uwvm2-ros", "opt/driver": args.host / "state-driver",
             "opt/provisioner": args.provisioner or args.host / "attachment-provisioner"}
    return stage_libraries(args, files)


def stage_libraries(args, files):
    """Include the runtime libraries needed by the programs on an ARM test disk."""
    triple, loader = ABIS[args.host.name]
    dirs = [args.sysroot / path for path in ("usr/lib/" + triple, "lib/" + triple, "lib", "usr/lib",
                                             "usr/lib/gcc/" + triple + "/14")]
    libraries = {loader, "libc.so.6", "libgcc_s.so.1", "libm.so.6"}
    for program in files.values():
        dynamic = subprocess.check_output(["readelf", "-d", program], text=True,
                                          env=dict(os.environ, LC_ALL="C"))
        libraries.update(re.findall(r"Shared library: \[(.*?)\]", dynamic))
    for library in sorted(libraries):
        src = next((d / library for d in dirs if (d / library).is_file()), None)
        require(src and src.resolve().is_relative_to(args.sysroot.resolve()), f"target library {library}")
        files["lib/" + library] = src.resolve()
    return files


def fixtures(args, files):
    ledger, index = [], []
    for profile in PROFILES:
        api = RobotState(profile + "@1.0.0")
        if profile == "agility-digit-site-full":
            sample = trajectory(args.digit, api)[-1]
        else:
            sample = changed(api, (args.samples / (profile + ".bin")).read_bytes())
        api.decode(sample)
        for target in TARGETS:
            tag = profile.replace("-", "_").upper() + "-" + target + ".wasm"
            guest = args.rust / tag if args.language == "rust" else args.frontends / (args.language + "-" + tag)
            data = guest.read_bytes()
            require(not any(marker in data for marker in TEST_MARKERS), "test marker in SDK module")
            i = len(index)
            packet = args.output / (str(i) + ".packet")
            packet.write_bytes(bytes.fromhex(api.route["sha256"]) + b"\0" + sample)
            index.append(f"{i} {api.route['key']} {profile}-{target}\n")
            files[f"fixtures/{i}.wasm"] = guest
            files[f"fixtures/{i}.packet"] = packet
            for mode in ("int", "aot"):
                ledger.append(dict(host=args.host.name, language=args.language, profile=profile, target=target,
                                   engine=mode, packet=hashlib.sha256(sample).hexdigest(), guest=sha(guest)))
    files["fixtures/index"] = args.output / "index"
    files["fixtures/index"].write_text("".join(index))
    return ledger


def verify_log(log, ledger, serial_tcg=False):
    lines = guest_lines(log, serial_tcg)
    expected = [f"PASS {i//2} {r['engine']} {r['profile']}-{r['target']}" for i, r in enumerate(ledger)]
    require(len(expected) == 30 and lines.count("STATE_DONE 30") == 1 and
            [s for s in lines if s.startswith("PASS ")] == expected, f"incomplete driver exchange in {log}")


def run(args):
    abi = args.host.name
    require(abi in ABIS, "name the host directory arm, armhf or aarch64")
    args.output.mkdir(parents=True)
    files = stage_programs(args)
    ledger = fixtures(args, files)
    boot(args, files)
    verify_log(args.output / "serial.log", ledger, getattr(args, "serial_tcg", False))
    for record in ledger:
        if getattr(args, "serial_tcg", False):
            record["serial_tcg"] = True
        print(json.dumps(record))


def boot(args, files):
    abi = args.host.name
    serial_tcg = getattr(args, "serial_tcg", False)
    instruction_clock = getattr(args, "instruction_clock", False)
    require(not (serial_tcg and instruction_clock), "serial TCG diagnostics require the default clock")
    image = args.output / "state.ext4"
    # The VM runs as uid 1000. Never inherit the build account's umask
    # for the root-owned test Wasm. Only PID 1 reads the observation files.
    modes = {p: 0o755 for p in files if not p.startswith("fixtures/")}
    modes.update({p: 0o444 if p.endswith(".wasm") else 0o400
                  for p in files if p.startswith("fixtures/")})
    # This root must be self-contained. The generic disk writer preserves
    # symlinks, including absolute host paths that do not exist in the guest.
    sources = {name: path.resolve(strict=True) for name, path in files.items()}
    require(all(p.is_file() for p in sources.values()), "expected regular test inputs")
    make(image, sources, ["proc", "sys", "work"], file_modes=modes)
    command = [args.qemu / "bin/qemu-system-aarch64", "-L", args.qemu / "share/qemu", "-M", "virt",
               "-cpu", "max" if abi == "aarch64" else "cortex-a72", "-m", "1024", "-smp", "2",
               "-nographic", "-monitor", "none", "-nic", "none", "-no-reboot", "-object",
               "rng-random,filename=/dev/urandom,id=rng0", "-device", "virtio-rng-device,rng=rng0",
               "-kernel", args.kernel, *disk_drive(image, abi, direct_io=getattr(args, "direct_io", False)), "-append",
               "console=ttyAMA0 root=/dev/vda rootfstype=ext4 rw devtmpfs.mount=0 init=/init panic=1 loglevel=3"]
    # Optional deterministic instruction clock for functional replay under
    # host contention. These runs do not measure wall-clock latency.
    if serial_tcg or instruction_clock:
        command.extend(["-accel", "tcg,thread=single"])
    if instruction_clock:
        command.extend(["-icount", "shift=0,sleep=on"])
    log = args.output / "serial.log"
    try:
        with log.open("xb") as stream:
            if serial_tcg:
                stream.write((SERIAL_TCG_HEADER + "\n").encode())
                stream.flush()
            subprocess.run(command, timeout=4400, stdout=stream, stderr=subprocess.STDOUT, check=True,
                           env=dict(os.environ, LD_LIBRARY_PATH=str(args.qemu / "lib/x86_64-linux-gnu")))
    finally:
        # Every boot uses a fresh image. Once QEMU has exited, the verifier
        # only needs the serial log. Release clean image pages under the
        # shared memory limit without touching other workloads or the image.
        if hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_DONTNEED"):
            try:
                with image.open("rb") as disk:
                    os.posix_fadvise(disk.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            except OSError:
                pass  # Optional filesystem hint, never override a QEMU failure.


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("host", "cc", "sysroot", "qemu", "kernel", "samples", "digit", "frontends", "rust", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--aot-policy", choices=("fast-compile", "default", "balanced", "max"))
    parser.add_argument("--provisioner", type=Path, help="test-only launcher for the selected ABI")
    parser.add_argument("--language", choices=LANGUAGES, required=True)
    add_serial_tcg(parser)
    run(parser.parse_args())
