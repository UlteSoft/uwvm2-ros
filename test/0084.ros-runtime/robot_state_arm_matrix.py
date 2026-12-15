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


def stage_programs(args):
    triple, loader = ABIS[args.host.name]
    init = args.output / "init"
    flags = [f'-DWROS_MATRIX_AOT_POLICY="{args.aot_policy}"'] if args.aot_policy else []
    subprocess.run([args.cc, "-O2", "-Wall", "-Wextra", *flags,
                    Path(__file__).with_name("guest_session_arm_init.c"), "-o", init], check=True)
    files = {"init": init, "opt/vm": args.host / "uwvm2-ros", "opt/driver": args.host / "state-driver",
             "opt/provisioner": args.provisioner or args.host / "attachment-provisioner"}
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


def verify_log(log, ledger):
    lines = log.read_text(errors="replace").splitlines()
    expected = [f"PASS {i//2} {r['engine']} {r['profile']}-{r['target']}" for i, r in enumerate(ledger)]
    require(len(expected) == 30 and lines.count("STATE_DONE 30") == 1 and
            [s for s in lines if s.startswith("PASS ")] == expected, f"incomplete driver exchange in {log}")


def run(args):
    abi = args.host.name
    require(abi in ABIS, "name the host directory arm, armhf or aarch64")
    args.output.mkdir(parents=True)
    files = stage_programs(args)
    ledger = fixtures(args, files)
    image = args.output / "state.ext4"
    make(image, files, ["proc", "sys", "work"],
         file_modes={p: 0o755 for p in files if not p.startswith("fixtures/")})
    command = [args.qemu / "bin/qemu-system-aarch64", "-L", args.qemu / "share/qemu", "-M", "virt",
               "-cpu", "max" if abi == "aarch64" else "cortex-a72", "-m", "1024", "-smp", "2",
               "-nographic", "-monitor", "none", "-nic", "none", "-no-reboot", "-object",
               "rng-random,filename=/dev/urandom,id=rng0", "-device", "virtio-rng-device,rng=rng0",
               "-kernel", args.kernel, *disk_drive(image, abi), "-append",
               "console=ttyAMA0 root=/dev/vda rootfstype=ext4 rw devtmpfs.mount=0 init=/init panic=1 loglevel=3"]
    log = args.output / "serial.log"
    with log.open("xb") as stream:
        subprocess.run(command, timeout=4400, stdout=stream, stderr=subprocess.STDOUT, check=True,
                       env=dict(os.environ, LD_LIBRARY_PATH=str(args.qemu / "lib/x86_64-linux-gnu")))
    verify_log(log, ledger)
    for record in ledger:
        print(json.dumps(record))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("host", "cc", "sysroot", "qemu", "kernel", "samples", "digit", "frontends", "rust", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--aot-policy", choices=("fast-compile", "default", "balanced", "max"))
    parser.add_argument("--provisioner", type=Path, help="test-only launcher for the selected ABI")
    parser.add_argument("--language", choices=LANGUAGES, required=True)
    run(parser.parse_args())
