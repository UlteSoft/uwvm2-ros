"""Run three isolated Linux boots against a previously approved lab observer disk.

Requires the private output of verify_guest_restore.py. Never calls a
signer or prints a fresh deployment approval. Each run clones the disk.
Use a disk-only private test directory and a delegated cgroup.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import shutil
import subprocess
import sys
import time

from indexed_clients.guest_disk import make
from verify_guest_sessions import disk
from verify_guest_storage import direct
from verify_industrial_deployment import HOSTS, require, sha

FIXTURES = Path(__file__).resolve().with_name("observer_continuity")
TRIPLES = dict(x86_64="x86_64-linux-gnu", i686="i386-linux-gnu", aarch64="aarch64-linux-gnu",
               armhf="arm-linux-gnueabihf", arm="arm-linux-gnueabi")
PLAN = "/work/service.json"


def create_suite(args, reviewed, suite, *, customize=None):
    sys.path.insert(0, str(args.sdk / "platform"))
    from robot_state.unattended import CODE, SCHEMA, encode
    site = dict(schema=SCHEMA, approval=reviewed["approval"], manifest_sha256=reviewed["manifest"],
                state_directory="/run/observer", interval_ms=3000, retain_successes=3, start_on_boot=True,
                alarm_socket="/run/notify.sock", alarm_uid=24004, alarm_timeout_ms=None,
                profile="tesla-optimus-site-full@1.0.0", hardware_id="robot", site_uid=24003, max_risk=6,
                expected_startup_denials=[], deployer="/bin/wros-deployer", bundle="/bundle/abi-0-0",
                policy_root="/trust/abi-0-0", runtime="/bin/runtime-signed",
                runtime_elf_signer="/trust/abi-0-0/publisher.pem", elf_verifier="/bin/uwvm2-ros",
                cosign="/bin/cosign", scratch_directory="/run/scratch",
                cgroup_parent="/sys/fs/cgroup/workloads", driver_root="/sandboxes")
    folder = args.output
    plan = folder / "service.json"
    plan.write_bytes(encode(site) + b"\n")
    files = {"service.json": plan, "bench.py": FIXTURES / "bench.py"}
    if args.power_cut:
        files["director.py"] = files["bench.py"]
        files["bench.py"] = FIXTURES / "power_cut.py"
    source = args.sdk / "platform/robot_state"
    code = {name: sha(source / name) for name in CODE}
    for name in CODE:
        files["platform/robot_state/" + name] = source / name
    pin = hashlib.sha256(encode([SCHEMA, PLAN, sha(plan), code])).hexdigest()
    for key, value in (("arch", args.host), ("cycles", str(args.cycles)), ("reviewed.pin", pin)):
        (folder / key).write_text(value)
        files[key] = folder / key
    if getattr(args, "minimum_seconds", 0):
        duration = folder / "minimum-seconds"
        duration.write_text(str(args.minimum_seconds))
        files[duration.name] = duration
    prefix = args.sysroots / args.host if args.host != "x86_64" else Path("/")
    py = "python3.11" if args.host == "arm" else "python3.13"
    binary = prefix / "usr/bin" / py
    files["usr/bin/" + py] = binary.resolve(strict=True)
    libs = prefix / "usr/lib" / py
    for file in libs.rglob("*"):
        if (file.suffix == ".py" or file.suffix == ".so") and file.is_file() and not set(file.parts).intersection(
                {"test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "venv", "dist-packages"}):
            files[file.relative_to(prefix).as_posix()] = file.resolve(strict=True)
    for lib in ("libz.so.1", "libexpat.so.1", "libcrypto.so.3", "libbz2.so.1.0", "liblzma.so.5"):
        options = [prefix / key / TRIPLES[args.host] / lib for key in ("usr/lib", "lib")]
        file = next(f for f in options if f.is_file())
        file = file.resolve(strict=True)
        require(file.is_relative_to(prefix.resolve()), "outside sysroot")
        files["lib/" + lib] = file
    modes = {"service.json": 0o600, "usr/bin/" + py: 0o755}
    if customize is not None:
        customize(files, modes, site, py)
    make(suite, files, set(), file_modes=modes)
    for name in ("service.json", "reviewed.pin", "bench.py", "usr/bin/" + py,
                 *("platform/robot_state/" + n for n in CODE)):
        require(hashlib.sha256(disk(suite, name)).hexdigest() == sha(files[name]), f"readback {name}")
    return pin


def prepare(args, root, suite):
    reviewed, = [r for r in json.loads(args.reviews.read_bytes()) if r["host"] == args.host]
    require(args.batch.isascii() and args.batch.replace("-", "").isalnum(), "expected local batch")
    original = args.lab / "work" / args.batch / args.host / "final-fleet-0/signed.ext4"
    require(sha(original) == reviewed["disk_sha256"], "original disk changed")
    args.output.mkdir(mode=0o700, parents=True)
    shutil.copyfile(original, root)
    require(sha(root) == reviewed["disk_sha256"], "clone changed")
    init = FIXTURES / "init.sh"
    commands = f'rm /init\nwrite "{init}" /init\nset_inode_field /init mode 0100755\n'
    subprocess.run(["/usr/sbin/debugfs", "-w", "-f", "-", root], input=commands.encode(),
                   check=True, stdout=subprocess.DEVNULL)
    require(disk(root, "init") == init.read_bytes(), "init readback")
    for filename, key in (("bin/runtime-signed", "runtime"), ("bin/wros-deployer", "deployer"),
                          ("bundle/abi-0-0/deployment.xml", "manifest"), ("bundle/abi-0-0/guest.wasm", "signed"),
                          ("bundle/abi-0-0/provider", "driver"), ("bundle/abi-0-0/rights.xml", "rights")):
        require(hashlib.sha256(disk(root, filename)).hexdigest() == reviewed[key], f"changed {filename}")
    pin = create_suite(args, reviewed, suite)
    for image in (suite, root):
        with image.open("rb+") as file:
            os.fsync(file.fileno())
        subprocess.run(["/usr/sbin/e2fsck", "-fn", image], check=True, stdout=subprocess.DEVNULL)
    evidence = dict(arch=args.host, source=reviewed["disk_sha256"], approval=reviewed["approval"],
                    pin=pin, initial_disk=sha(root), suite=sha(suite), cycles=args.cycles)
    require(evidence["initial_disk"] == direct(root) and evidence["suite"] == direct(suite),
            "disk readback mismatch before starting VM")
    if getattr(args, "minimum_seconds", 0):
        evidence["minimum_seconds"] = args.minimum_seconds
    (args.output / "build.json").write_text(json.dumps(evidence, indent=2) + "\n")


def boot(args, root, suite, step):
    arm = args.host in ("aarch64", "armhf", "arm")
    dev = "virtio-blk-device" if arm else "virtio-blk-pci"
    q = args.qemu
    if arm:
        command = [q / "bin/qemu-system-aarch64", "-M", "virt", "-cpu",
                   "max" if args.host == "aarch64" else "cortex-a72", "-L", q / "share/qemu",
                   "-object", "rng-random,filename=/dev/urandom,id=rng0", "-device", "virtio-rng-device,rng=rng0"]
        kernel = args.kernels / "Image-arm64"
        tty = "ttyAMA0"
    else:
        kvm = os.access("/dev/kvm", os.R_OK | os.W_OK)
        command = [q / "bin/qemu-system-x86_64", "-machine", "q35", "-accel",
                   "kvm" if kvm else "tcg,thread=multi", "-cpu", "host" if kvm else "max",
                   "-bios", q / "share/seabios/bios-256k.bin", "-L", q / "share/qemu"]
        kernel = args.kernels / "noble-server-cloudimg-amd64-vmlinuz-generic"
        tty = "ttyS0"
    command += ["-nodefaults", "-smp", "2", "-m", "2048", "-display", "none", "-serial", "stdio",
                "-monitor", "none", "-nic", "none", "-no-reboot", "-kernel", kernel]
    # The virtio-mmio bus enumerates in the opposite order to PCI.
    volumes = (("root", root), ("suite", suite))
    for name, image in (reversed(volumes) if arm else volumes):
        ro = ",readonly=on" if name == "suite" else ""
        cache = ",cache=none" if getattr(args, "direct_disks", False) else ""
        if getattr(args, "native_aio", False):
            require(cache, "native AIO requires direct lab disks")
            cache += ",aio=native"
        command += ["-drive", f"file={image},if=none,id={name},format=raw{ro}{cache}",
                    "-device", f"{dev},drive={name}"]
    command += ["-append", f"console={tty} root=/dev/vda rootfstype=ext4 rw devtmpfs.mount=0 init=/init "
                f"quiet panic=1 cgroup_no_v1=all bootstep={step} epoch={int(time.time())}"]
    log = args.output / f"boot-{step}.log"
    if step == 4:
        # This is the only process the test is permitted to terminate. Wait
        # for a whole serial line from the test director, not a fixed delay.
        env = dict(os.environ, LD_LIBRARY_PATH=str(q / "lib/x86_64-linux-gnu"))
        with log.open("xb") as out, subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                                                     stdout=out, stderr=subprocess.STDOUT) as machine:
            try:
                end = time.monotonic() + 5000
                while time.monotonic() < end and machine.poll() is None:
                    raw = log.read_bytes()
                    if raw.endswith(b"\n") and raw.splitlines()[-1].startswith(b'EVIDENCE {"event":"CUT_NOW",'):
                        machine.kill()
                        require(machine.wait() == -signal.SIGKILL, "test VM was not cut")
                        print(args.host, step, "CUT", flush=True)
                        return
                    time.sleep(0.05)
                raise RuntimeError(f"missing in-flight read, inspect {log}")
            finally:
                if machine.poll() is None:
                    machine.kill()
        return
    with log.open("xb") as out:
        status = subprocess.run(command, env=dict(os.environ, LD_LIBRARY_PATH=str(q / "lib/x86_64-linux-gnu")),
                                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, timeout=5000)
    lines = log.read_text(errors="replace").splitlines()
    require(status.returncode == 0 and lines.count(f"CONTINUITY_PASS {step}") == 1
            and "CONTINUITY_FAILED" not in lines, f"boot failed, inspect {log}")
    print(args.host, step, "PASS", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("lab", "reviews", "output", "sysroots", "sdk", "qemu", "kernels"):
        parser.add_argument("--" + key, type=lambda x: Path(x).resolve(), required=True)
    parser.add_argument("--batch", default="relocated")
    parser.add_argument("--host", choices=HOSTS, required=True)
    parser.add_argument("--power-cut", action="store_true", help="abruptly terminate a disposable VM during a read")
    parser.add_argument("--cycles", required=True, type=int, help="test-only first boot sample count")
    parser.add_argument("--minimum-seconds", type=int, default=0, help="test-only first-to-last sample span")
    args = parser.parse_args()
    require(args.minimum_seconds >= 0 and not (args.minimum_seconds and args.power_cut), "invalid duration")
    require(args.cycles >= 2 and not args.output.exists(), "use a fresh output folder and at least two samples")
    require(not args.power_cut or args.cycles == 2, "power-cut uses two baseline samples")
    os.umask(0o077)
    root = args.output / "root.ext4"
    suite = args.output / "suite.ext4"
    prepare(args, root, suite)
    for step in ((4, 5) if args.power_cut else (1, 2, 3)):
        boot(args, root, suite, step)


if __name__ == "__main__":
    main()
