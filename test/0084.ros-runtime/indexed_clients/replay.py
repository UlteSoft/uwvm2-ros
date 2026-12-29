"""Replay local SDK clients against a native VM or a disk-backed Linux guest."""

import argparse
import json
import os
import re
import select
import struct
import subprocess
import sys
from pathlib import Path

from guest_disk import disk_drive, make

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import relay
from run_scene_vm import sha, verify_gate

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--runtime", required=True, type=Path)
parser.add_argument("--arch", required=True, choices=["x86_64", "i686", "aarch64", "armhf", "arm"])
parser.add_argument("--clients", required=True, type=Path, help="Trusted local output from run.py")
parser.add_argument("--output", required=True, type=Path)
for name in ("kernel", "sysroot", "cross-cc", "qemu-prefix"):
    parser.add_argument("--" + name, type=Path)
opts = parser.parse_args()

verify_gate()
abi = opts.arch
root = opts.clients.resolve() / "clients"
relay.verify_output(root)
clients = sorted(root.glob("*/client.json"))
if len(clients) != 25:
    parser.error("expected exactly 25 local carrier clients")
n = len(clients) * len(relay.CASES)
out = opts.output.resolve()
relay.verify_output(out)
out.mkdir(parents=True)
binary = relay.generate(Path(os.environ["SDK"]), out, n)
vm = opts.runtime.resolve()


def flags(mode):
    args = relay.flags(relay.MODULE, binary.name, mode)
    args = [*args[:-2], *relay.WASI, *args[-2:]]
    if abi == "aarch64":
        args[args.index("software")] = "arm-mte"
    return args


def machine():
    triple = {"arm": "arm-linux-gnueabi", "armhf": "arm-linux-gnueabihf", "aarch64": "aarch64-linux-gnu"}[
        abi
    ]
    loader = {"arm": "ld-linux.so.3", "armhf": "ld-linux-armhf.so.3", "aarch64": "ld-linux-aarch64.so.1"}[
        abi
    ]
    if not all([opts.kernel, opts.sysroot, opts.cross_cc, opts.qemu_prefix]):
        parser.error("Arm needs --kernel, --sysroot, --cross-cc and --qemu-prefix")
    s = opts.sysroot.resolve()
    dirs = [
        s / "usr/lib" / triple,
        s / "lib" / triple,
        s / "lib",
        s / "usr/lib",
        s / "usr/lib/gcc" / triple / "14",
    ]
    subprocess.run(
        [
            opts.cross_cc,
            "-O2",
            "-Wall",
            "-Wextra",
            Path(__file__).resolve().with_name("relay-init.c"),
            "-o",
            out / "init",
        ],
        check=True,
    )
    files = {"init": out / "init", "opt/vm": vm}
    libs = {loader, "libc.so.6", "libgcc_s.so.1", "libm.so.6"}
    for p in list(files.values()):
        libs.update(
            re.findall(
                r"Shared library: \[(.*?)\]", subprocess.check_output(["readelf", "-d", p], text=True)
            )
        )
    for lib in sorted(libs):
        path = next((d / lib for d in dirs if (d / lib).is_file()), None)
        if path is None:
            raise RuntimeError(lib)
        files["lib/" + lib] = path.resolve()
    (out / "index").write_text("".join(" ".join([m, str(n), *flags(m)]) + "\n" for m in ("int", "aot")))
    files["fixtures/index"] = out / "index"
    files["fixtures/" + binary.name] = binary
    image = out / "relay.ext4"
    make(
        image,
        files,
        ["proc", "sys", "work"],
        file_modes={p: 0o755 for p in files if not p.startswith("fixtures/")},
    )
    qemu = opts.qemu_prefix.resolve()
    kernel = opts.kernel.resolve()
    command = [
        qemu / "bin/qemu-system-aarch64",
        "-L",
        qemu / "share/qemu",
        "-M",
        "virt,mte=on" if abi == "aarch64" else "virt",
        "-cpu",
        "max" if abi == "aarch64" else "cortex-a72",
        "-m",
        "1536",
        "-smp",
        "2",
        "-accel",
        "tcg,thread=single",
        "-display",
        "none",
        "-monitor",
        "none",
        "-serial",
        "stdio",
        "-nic",
        "none",
        "-no-reboot",
        "-object",
        "rng-random,filename=/dev/urandom,id=rng0",
        "-device",
        "virtio-rng-device,rng=rng0",
        "-kernel",
        kernel,
        *disk_drive(image, abi),
        "-append",
        "console=ttyAMA0 root=/dev/vda rootfstype=ext4 rw devtmpfs.mount=0 init=/init panic=1 loglevel=3",
    ]
    return subprocess.Popen(
        command,
        env=dict(os.environ, LD_LIBRARY_PATH=str(qemu / "lib/x86_64-linux-gnu")),
        stdout=subprocess.PIPE,
        stdin=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    )


proc = None


def line():
    if not select.select([proc.stdout], [], [], 180)[0]:
        raise TimeoutError()
    row = proc.stdout.readline().decode(errors="replace").strip()
    if not row:
        raise RuntimeError("unexpected EOF")
    print(row, flush=True)
    return row


def dispatch(vm, binary, engine, words):
    global index
    packet = struct.pack("<QI5Q", *words)
    if native:
        proc.stdin.write(packet)
        proc.stdin.flush()
        if not select.select([proc.stdout], [], [], 90)[0]:
            raise TimeoutError()
        code = struct.unpack("<I", proc.stdout.read(4))[0]
    else:
        proc.stdin.write((packet.hex() + "\n").encode())
        proc.stdin.flush()
        reply = line().split()
        assert reply[:2] == ["REPLY", str(index)], reply
        code = int(reply[2])
    index += 1
    return code


native = abi in ["x86_64", "i686"]
report = {"abi": abi, "vm": sha(vm), "wasm": sha(binary), "engines": {}}
try:
    if not native:
        proc = machine()
        for _ in range(30):
            ready = line()
            if ready.startswith("READY "):
                break
            if "HWCAP2" in ready:
                report["hwcap"] = ready
        if abi == "aarch64":
            assert report["hwcap"] == "HWCAP2_MTE 1"
    for mode in ("int", "aot"):
        if native:
            proc = subprocess.Popen(
                [vm, *flags(mode)], cwd=out, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0
            )
        else:
            if mode == "aot":
                ready = line()
            assert ready == f"READY {mode} {n}", ready
        index = 0
        results = report["engines"][mode] = {}
        for client in clients:
            launch = json.loads(client.read_text())
            env = dict(os.environ, **launch["env"])
            lang = client.parent.name
            print("CLIENT", abi, mode, lang, flush=True)
            logdir = out / "clients" / lang
            logdir.mkdir(exist_ok=True, parents=True)
            results[lang] = relay.serve(
                launch["argv"], env, client.parent, vm, binary, mode, dispatch, logdir
            )
        assert index == n
        if native:
            proc.stdin.close()
            assert proc.wait(timeout=60) == 0
        else:
            assert line() == "DONE " + mode
    if not native:
        assert line() == "RELAY_PASS"
        assert proc.wait(timeout=120) == 0
    assert report["vm"] == sha(vm) and report["wasm"] == sha(binary)
    (out / "report.json").write_text(json.dumps(report, indent=1))
    print("verified", abi, n * 2, flush=True)
finally:
    if proc and proc.poll() is None:
        proc.kill()
        proc.wait()
