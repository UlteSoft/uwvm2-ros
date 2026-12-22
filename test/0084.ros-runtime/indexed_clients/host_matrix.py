"""Prepare and replay SDK method, delivery and codec probes on disk-backed hosts.

Run in an isolated project .tmp workspace, with a fresh build directory per run.
ARM defaults to a complete Linux kernel on a regular ext4 disk. Explicit --qemu-user
uses the host kernel and writes distinct Linux-user receipts.
The GO wrapper is selected by WRGO, as in the indexed SDK jobs.
"""

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guest_disk import make, disk_drive
from run_scene_vm import sha, verify_gate
from run_ros_sdk_matrix import flags
from generic import WASI
from direct import go_flags
from relay import verify_output
from verify_hosts import HOSTS, LINUX_AOT_POLICIES, arm_elf, catalog, guest_receipt, linux_commands

STAGES = ("delivery", "frames", "codecs", "dispatch", "carriers", "tagged")


def tiny(build, platform):
    b = build.resolve()
    p = platform
    d = b / "tiny-fields" / p
    src = d / "tiny"
    orig = b / "typed" / p / "go"
    tmp = d / "tmp"
    tmp.mkdir(parents=True)
    shutil.copytree(orig / p, src / p)
    shutil.copyfile(orig / "probe.go", src / "probe.go")
    (src / "go.mod").write_text((orig / "go.mod").read_text().replace("go 1.25", "go 1.24.2"))
    env = dict(
        os.environ,
        TMPDIR=str(tmp),
        TMP=str(tmp),
        TEMP=str(tmp),
        GOTOOLCHAIN="local",
        GOTELEMETRY="off",
        GOMAXPROCS="2",
        GOPATH=str(d / "gopath"),
        GOCACHE=str(d / "cache"),
        GOTMPDIR=str(tmp),
        GOPROXY="off",
    )
    with (d / "log").open("w") as log:
        code = subprocess.call(
            [env["WRGO"], "--tinygo", src, "--target", "wasm32", "--no-eh", "-o", d / "probe.wasm"],
            cwd=d,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    print(p, code, flush=True)
    if code:
        raise RuntimeError(p)


def prepare(stage, sdk, jobs):
    b = Path("build")
    if stage == "carriers":
        subprocess.run(
            [sys.executable, Path(__file__).with_name("replay_carriers.py"), "--sdk", sdk, "--build", b],
            check=True,
        )
        return
    registry = json.loads((sdk / "src/platform/platform_contracts.json").read_text())["platforms"]
    if stage == "codecs":
        with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
            list(pool.map(lambda p: tiny(b, p), registry))
    b = Path("build")
    dst = b / (stage + "-input")
    dst.mkdir(exist_ok=False)
    rows = []

    def add(name, filename, kind, p, expected=None):
        stem = name + ".wasm"
        binary = dst / stem
        shutil.copyfile(filename, binary)
        if expected is not None:
            (dst / (stem + ".out")).write_bytes(expected)
        for engine in ["int", "aot"]:
            module = registry.get(p, {}).get("extension_module", "")
            args = flags(module, binary, engine)
            if kind == "go":
                args = go_flags(sdk, binary.resolve(), engine, module)
            elif kind == "plain":
                args = [
                    "--runtime-" + engine,
                    "--runtime-compile-threads",
                    "1",
                    "--runtime-llvm-jit-cache-path",
                    "disable",
                    "--run",
                    stem,
                ]
            elif kind == "write":
                args = [
                    "--runtime-" + engine,
                    "--runtime-compile-threads",
                    "1",
                    "--runtime-llvm-jit-cache-path",
                    "disable",
                    "--wasm-set-main-module-name",
                    "main",
                    *WASI,
                    "--run",
                    stem,
                ]
            elif p == "generic":
                args = [
                    *args[: args.index("--ros-scene")],
                    "--ros-scene-interface",
                    "robot",
                    "abi",
                    "allow",
                    "--run",
                    stem,
                ]
            assert args[-2] == "--run", args
            args[-1] = stem
            rows.append(" ".join([name + "-" + engine, "0", *map(str, args)]))

    if stage == "delivery":
        bundle = b / "rust-bundle"
        for x in sorted(bundle.glob("*.wasm")):
            shutil.copyfile(x, dst / x.name)
        rows.extend((bundle / "argv").read_text().splitlines())
        for item in json.loads((b / "examples/examples.json").read_text())["rows"]:
            p, l, t = map(item.get, ("platform", "language", "target"))
            file = b / "examples" / p / l / (t + ".wasm")
            assert item["wasm"] == sha(file) and item["runs"] == {"int": 0, "aot": 0}, item
            add("pack-" + p + "-" + l + "-" + t, file, "ros", p)
    elif stage in ("codecs", "frames"):
        for p in sorted(registry):
            if stage == "codecs":
                for lang in ["rust", "go", "zig", "as"]:
                    add(
                        lang + "-" + p,
                        (b / "tiny-fields" / p if lang == "go" else b / "typed" / p / lang) / "probe.wasm",
                        lang,
                        p,
                    )
                continue
            add("wat-" + p, b / "projected" / p / "wat/test.wasm", "plain", p)
            for lang in ["c", "c++"]:
                orig = b / "fields" / p / lang
                add(
                    "send-" + lang + "-" + p,
                    orig / "test.wasm",
                    "write",
                    p,
                    (orig / "expected.bin").read_bytes(),
                )
    elif stage == "dispatch":
        wrappers = json.loads((b / "wrappers/clients.json").read_text())["rows"]
        for r in wrappers:
            if r["language"] != "wat":
                continue
            p = r["platform"]
            f = b / "wrappers" / p / "wat/guest.wasm"
            if sha(f) != r["guest"]:
                raise ValueError(f)
            add("dispatch-" + p, f, "ros", p)
    elif stage == "tagged":
        src = b / "carriers-input"
        for f in src.glob("*.wasm"):
            (dst / f.name).hardlink_to(f)
        rows = (
            (src / "argv")
            .read_text()
            .replace("runtime.memtag-backend software", "runtime.memtag-backend arm-mte")
            .splitlines()
        )
    else:
        raise ValueError(stage)
    assert len(rows) == len(set(r.split()[0] for r in rows))
    (dst / "argv").write_text("\n".join(rows) + "\n")
    (dst / "manifest.json").write_text(json.dumps({x.name: sha(x) for x in dst.iterdir()}, sort_keys=True))
    print(len(rows), "inputs")


def native(stage, host, jobs, *, qemu=None, prefix=None, case_timeout=None, aot_policy=None):
    base = Path("build") / "vm" / host
    folder = Path("build") / (stage + "-input")
    vm = (base / "uwvm2-ros").resolve()
    stamp = sha(vm)
    manifest_sha = sha(folder / "manifest.json")
    timeout = case_timeout or (1200 if qemu else 140)
    runner = []
    metadata = {}
    if qemu:
        arm_elf(vm, host)
        qemu, prefix = qemu.resolve(strict=True), prefix.resolve(strict=True)
        loader = prefix / "lib" / {"arm": "ld-linux.so.3", "armhf": "ld-linux-armhf.so.3",
                                    "aarch64": "ld-linux-aarch64.so.1"}[host]
        runner = [qemu, "-L", prefix, "-cpu", "max"]
        metadata = dict(host=host, emulator=dict(mode="linux-user", cpu="max", binary=sha(qemu), loader=sha(loader)))
    manifest = json.loads((folder / "manifest.json").read_text())
    assert all(sha(folder / k) == v for k, v in manifest.items())

    def execute(line):
        key, rc, *args = line.split()
        verify_gate()
        try:
            proc = subprocess.run([*runner, vm, *args], cwd=folder, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            (base / (key + ".log")).write_bytes((error.stdout or b"") + (error.stderr or b""))
            print("FAIL", key, "timeout", timeout, flush=True)
            return (key, None, False)
        buf = proc.stderr
        ok = proc.returncode == int(rc)
        if rc == "122":
            index = "0" if key.startswith("wasi__") else "2" if "second-tag" in key else "1"
            ok = (
                ok
                and ("Memory tag mismatch in memory " + index).encode() in buf
                and b"[crash] memory-protection" in buf
                and b"Exit status: 122" in buf
            )
        elif rc == "121":
            reason = (
                b"unaligned atomic memory access" if "unaligned" in key else b"memory access out of bounds"
            )
            ok = ok and reason in buf and b"Exit status: 121" in buf
        else:
            ok = ok and b"[crash]" not in buf
        if key.startswith("send-"):
            ok = ok and proc.stdout == (folder / (args[-1] + ".out")).read_bytes()
        if key.startswith("wasi__"):
            ok = ok and proc.stdout == (b"MT-WASI\n" if "-0-" in key else b"")
            if rc == "122":
                ok = (
                    ok
                    and b"Memory index: 0\n" in buf
                    and (
                        b"Reason: host interface memory tag mismatch\n" in buf
                        or b"Reason: memory tag mismatch\n" in buf
                    )
                )
        if not ok:
            (base / (key + ".log")).write_bytes(proc.stdout + buf)
        print("PASS" if ok else "FAIL", key, proc.returncode, flush=True)
        return (key, proc.returncode, ok)

    commands = (folder / "argv").read_text().splitlines()
    if aot_policy is not None:
        if not qemu:
            raise ValueError("an explicit AOT policy requires Linux-user")
        commands, digest = linux_commands(commands, aot_policy)
        metadata.update(aot_policy=aot_policy, commands_sha256=digest)
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as e:
        results = list(e.map(execute, commands))
    if sha(vm) != stamp:
        raise RuntimeError("VM changed during host tests")
    if qemu and (sha(qemu) != metadata["emulator"]["binary"] or sha(loader) != metadata["emulator"]["loader"]):
        raise ValueError("emulator or guest loader changed")
    if sha(folder / "manifest.json") != manifest_sha or any(sha(folder / k) != v for k, v in manifest.items()):
        raise ValueError("test inputs changed")
    suffix = ".linux-user.json" if qemu else ".json"
    receipt = dict(runtime=stamp, manifest=manifest_sha, cases=results, case_timeout=timeout, **metadata)
    failed = [key for key, _, ok in results if not ok]
    if failed:
        (base / (stage + ".failed" + suffix)).write_text(json.dumps(receipt, indent=1))
        raise RuntimeError((host, stage, "failed", len(failed), failed[:5]))
    (base / (stage + suffix)).write_text(json.dumps(receipt, indent=1))


def arm(args):
    abi, stage, shard, parts = args.host, args.stage, args.shard, args.parts
    if any(x is None for x in (args.sysroot, args.cross_cc, args.kernel, args.qemu_prefix)):
        raise ValueError("ARM requires sysroot, cross compiler, kernel and QEMU prefix")
    group = f"{stage}-{shard}-of-{parts}-1"
    fixture = stage + "-input"
    qemu = args.qemu_prefix.resolve()
    kernel = args.kernel.resolve()
    triple = {"arm": "arm-linux-gnueabi", "armhf": "arm-linux-gnueabihf", "aarch64": "aarch64-linux-gnu"}[abi]
    loader = {"arm": "ld-linux.so.3", "armhf": "ld-linux-armhf.so.3", "aarch64": "ld-linux-aarch64.so.1"}[abi]
    base = Path.cwd() / "build" / "vm" / abi
    out = base / group
    out.mkdir(exist_ok=False)
    s = args.sysroot.resolve()
    dirs = [
        s / "usr/lib" / triple,
        s / "lib" / triple,
        s / "lib",
        s / "usr/lib",
        s / "usr/lib/gcc" / triple / "14",
    ]
    subprocess.run(
        [
            args.cross_cc,
            "-O2",
            "-Wall",
            "-Wextra",
            Path(__file__).with_name("host-init.c"),
            "-o",
            out / "init",
        ],
        check=True,
    )
    files = {"init": out / "init", "opt/vm": (base / "uwvm2-ros").resolve()}
    libs = {loader, "libc.so.6", "libgcc_s.so.1", "libm.so.6"}
    for p in list(files.values()):
        libs.update(
            re.findall(r"Shared library: \[(.*?)\]", subprocess.check_output(["readelf", "-d", p], text=True))
        )
    for lib in sorted(libs):
        path = next((d / lib for d in dirs if (d / lib).is_file()), None)
        if path is None:
            raise RuntimeError(lib)
        files["lib/" + lib] = path.resolve()
    folder = Path("build") / fixture
    items = (folder / "argv").read_text().splitlines()
    items = [line for i, line in enumerate(items) if (i // 2) % parts == shard]
    (out / "index").write_text("".join(l + "\n" for l in items))
    files["fixtures/index"] = out / "index"
    hashes = json.loads((folder / "manifest.json").read_text())
    for row in items:
        name = row.split()[-1]
        for f in [name, name + ".out"]:
            if f not in hashes:
                continue
            assert sha(folder / f) == hashes[f]
            files["fixtures/" + f] = folder / f
    image = out / "state.ext4"
    make(
        image,
        files,
        ["proc", "sys", "work"],
        file_modes={p: 0o755 for p in files if not p.startswith("fixtures/")},
    )
    command = [
        qemu / "bin/qemu-system-aarch64",
        "-L",
        qemu / "share/qemu",
        "-M",
        ("virt,mte=on" if stage == "tagged" else "virt"),
        "-cpu",
        "max" if abi == "aarch64" else "cortex-a72",
        "-m",
        "1536",
        "-smp",
        "2",
        "-accel",
        "tcg,thread=single",
        "-nographic",
        "-monitor",
        "none",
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
    log = Path("logs", group + "-" + abi + "-kernel")
    with log.open("wb") as stream:
        subprocess.run(
            command,
            env=dict(os.environ, LD_LIBRARY_PATH=str(qemu / "lib/x86_64-linux-gnu")),
            timeout=args.timeout,
            stdout=stream,
            stderr=subprocess.STDOUT,
            check=True,
        )

    expected = {r.split()[0]: int(r.split()[1]) for r in items}
    if not expected or guest_receipt(log) != expected:
        raise RuntimeError(log)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("prepare", "run"))
    p.add_argument("stage", choices=STAGES)
    p.add_argument("--host", choices=HOSTS)
    p.add_argument("--sdk", type=Path, required=True)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--linux-aot-policy", choices=LINUX_AOT_POLICIES,
                   help="override only Linux-user AOT invocations and record the executed commands digest")
    p.add_argument("--case-timeout", type=int, help="seconds per native or Linux-user invocation")
    p.add_argument("--parts", type=int, default=1)
    p.add_argument("--shard", type=int, default=0)
    p.add_argument("--timeout", type=int, default=10000)
    p.add_argument("--qemu-user", type=Path, help="QEMU Linux user-mode binary, requires target --qemu-prefix")
    for param in ("kernel", "sysroot", "cross-cc", "qemu-prefix"):
        p.add_argument("--" + param, type=Path)
    args = p.parse_args()
    verify_gate()
    verify_output(Path.cwd().resolve())
    verify_output(Path(os.environ["HOME"]).resolve())
    for mask in ("/tmp", "/dev/shm"):
        if Path(mask).exists() and not os.statvfs(mask).f_flag & os.ST_RDONLY:
            raise RuntimeError("mask " + mask)
    build = Path("build").resolve()
    verify_output(build)
    sdk = args.sdk.resolve()
    if args.linux_aot_policy and (args.action != "run" or not args.qemu_user):
        p.error("--linux-aot-policy requires run and --qemu-user")
    if args.action == "prepare":
        prepare(args.stage, sdk, args.jobs)
    catalog(build, args.stage + "-input", sdk)
    if args.action == "prepare":
        return
    if not args.host or not 0 <= args.shard < args.parts:
        p.error("give --host and a valid shard")
    if args.stage == "tagged" and args.host != "aarch64":
        p.error("tagged requires aarch64")
    root = (build / "vm" / args.host).resolve()
    verify_output(root)
    Path("logs").mkdir(exist_ok=True)
    if args.jobs < 1 or (args.case_timeout is not None and args.case_timeout < 1):
        p.error("--jobs and --case-timeout must be positive")
    if args.qemu_user:
        if args.host not in HOSTS[2:] or not args.qemu_prefix or args.parts != 1 or args.kernel or args.sysroot:
            p.error("Linux-user requires one ARM batch, --qemu-prefix and no system guest options")
        native(args.stage, args.host, args.jobs, qemu=args.qemu_user, prefix=args.qemu_prefix,
               case_timeout=args.case_timeout, aot_policy=args.linux_aot_policy)
    elif args.host in HOSTS[:2]:
        if args.parts != 1:
            p.error("native runs use --jobs")
        native(args.stage, args.host, args.jobs, case_timeout=args.case_timeout)
    else:
        if args.case_timeout is not None:
            p.error("system guests use --timeout")
        arm(args)


if __name__ == "__main__":
    main()
