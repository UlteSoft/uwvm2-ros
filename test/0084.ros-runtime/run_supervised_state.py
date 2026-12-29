"""Run one isolated, read-only site matrix on an ext4 image, then audit it.

Supply a pre-signed offline test bundle, a test-signed runtime and driver,
and a public ELF signer certificate. No private signer is copied. The site
source in the guest reads an immutable recording or synthetic JointState data.
"""
import argparse
import json
import os
from pathlib import Path
import resource
import subprocess
import time
from xml.etree import ElementTree as ET

from indexed_clients.guest_disk import disk_drive, make
from robot_state_arm_matrix import ABIS, add_serial_tcg, boot, stage_libraries
from robot_state_site_fixtures import PROFILES, TARGETS, RobotState, packets_for, stream_bytes
from run_scene_vm import sha, verify_gate
from verify_supervised_state import REFUSALS, audit, audit_refusal, check_vm, require


def write_plan(path, route, engine, wasm, driver):
    root = ET.Element("deployment", id="cell")
    attrs = {"vm-policy": "runtime.policy", "memory-bytes": "536870912", "pids": "8",
             "uid": "10001", "gid": "10001", "recommendations": "read.xml",
             "robot-state-version": route["key"].split(":")[0],
             "engine": "interpreter" if engine == "int" else "aot"}
    if engine == "aot":
        attrs["aot-policy"] = "fast-compile"
    ET.SubElement(root, "vm", id="body", module="body.wasm", sha256=sha(wasm), policy="body.policy", **attrs)
    provider = ET.SubElement(root, "driver", id="source", file="state-driver.elf", sha256=sha(driver),
                             kind="executable", **{"vendor-version": "1", "hardware-id": "source",
                                                   "elf-signer": "vendor.pem"})
    ET.SubElement(provider, "attachment", vm="body", alias="joint-state", sandbox="tracker", uid="24002",
                  gid="24002", **{"contract-sha256": route["sha256"], "memory-bytes": "134217728", "pids": "8",
                                  "cpu-micros": "100000", "request-bytes": "4096", "response-bytes": "4096",
                                  "robot-state-peer-uid": "24003", "robot-state-frame-bytes": "4096",
                                  "robot-state-route": route["key"]})
    ET.ElementTree(root).write(path)


def stage(args):
    folder = args.output
    api = RobotState(PROFILES[args.site])
    data = packets_for(args.site, api, args.recording)
    require(len(data) == 33, "incomplete reference stream")
    (folder / "14.stream").write_bytes(stream_bytes(api, data))
    refusal = getattr(args, "expect_refusal", None)
    init = folder / "init"
    for artifact in (args.vm, args.driver, args.deployer):
        check_vm(artifact, args.host.name)
    subprocess.run([args.cc, "-O2", "-Wall", "-Wextra", "-Werror", "-DWROS_MATRIX_SUPERVISED", "-DWROS_MATRIX_TIMINGS",
                    *(["-DWROS_MATRIX_STALE_APPROVAL"] if refusal == "approval" else []),
                    f"-DWROS_MATRIX_STREAM={len(data)}", f'-DCONTRACT="{api.route["sha256"]}"',
                    Path(__file__).with_name("guest_session_arm_init.c"), "-o", init], check=True)
    files = {"init": init, "opt/vm": args.vm, "opt/deployer": args.deployer, "cell/cosign": args.cosign}
    if args.host.name in ABIS:
        stage_libraries(args, files)
    else:
        # The KVM kernel and PID 1 are x86_64. i686 uses its own target
        # loader, libc, VM, deployer and native driver in the same guest.
        for name in ("ld-linux-x86-64.so.2", "libc.so.6", "libgcc_s.so.1", "libm.so.6",
                     "libstdc++.so.6", "libatomic.so.1"):
            prefix = "lib64/" if name.startswith("ld-") else "lib/x86_64-linux-gnu/"
            files[prefix + name] = Path("/usr/lib/x86_64-linux-gnu") / name
        if args.host.name == "i686":
            for name in ("ld-linux.so.2", "libc.so.6", "libgcc_s.so.1", "libm.so.6", "libatomic.so.1"):
                prefix = "lib/" if name.startswith("ld-") else "lib/i386-linux-gnu/"
                files[prefix + name] = args.sysroot / "usr/lib/i386-linux-gnu" / name
    for path, file in list(files.items()):
        if path.startswith(("lib/", "lib64/")):
            files["site/tracker/" + path] = file
    files["cell/approver.pem"] = args.signer
    files["cell/partners/root.pem"] = args.signed_dir / "root.pem"
    files["fixtures/14.stream"] = folder / "14.stream"
    review = ET.Element("recommendations")
    for name in ("capability.open", "driver.connect", "driver.submit", "driver.result", "driver.disconnect",
                 "robot_state.codec"):
        ET.SubElement(review, "interface", name=name, expose="allow")
    if refusal != "permission":
        ET.SubElement(review, "driver-resource", alias="joint-state", operation=api.route["key"], access="allow")
    ET.ElementTree(review).write(folder / "read.xml")
    index = []
    for abi in TARGETS:
        group = f"{args.site}-{abi}"
        directory = args.signed_dir / group
        prefix = f"cell/partners/{group}/"
        files[prefix + "bundle/read.xml"] = folder / "read.xml"
        files[prefix + "bundle/state-driver.elf"] = args.driver
        files[prefix + "policies/vendor.pem"] = args.signer
        for item in ("policies/body.policy", "policies/runtime.policy", "bundle/body.wasm",
                     "state/state", "runtime-state/state"):
            files[prefix + item] = directory / item
        for mode in ("int", "aot"):
            xml = folder / f"{group}-{mode}.xml"
            write_plan(xml, api.route, mode, directory / "bundle/body.wasm", args.driver)
            files[prefix + f"bundle/supervised-{mode}.xml"] = xml
            index.append(f"{group} {mode}\n")
    (folder / "index").write_text("".join(index))
    files["fixtures/index"] = folder / "index"
    (folder / "host-utc").write_text(str(int(time.time())) + "\n")
    files["fixtures/host-utc"] = folder / "host-utc"
    (folder / "inventory.json").write_text(json.dumps({k: sha(v) for k, v in files.items()}, indent=2))
    return files


def boot_x86(args, files):
    image = args.output / "state.ext4"
    make(image, {name: file.resolve(strict=True) for name, file in files.items()},
         ["proc", "sys", "work"], file_modes={name: 0o755 for name in files})
    command = [args.qemu / "bin/qemu-system-x86_64", "-L", args.qemu / "share/qemu",
               "-bios", args.qemu / "share/seabios/bios-256k.bin", "-M", "pc,accel=kvm", "-cpu", "host",
               "-smp", "2", "-m", "1024", "-nographic", "-vga", "none", "-monitor", "none", "-nic", "none",
               "-no-reboot", "-kernel", args.kernel, *disk_drive(image, "x86_64", direct_io=getattr(args, "direct_io", False)), "-append",
               "console=ttyS0 root=/dev/vda rootfstype=ext4 rw devtmpfs.mount=0 init=/init panic=1 loglevel=3"]
    with (args.output / "serial.log").open("xb") as log:
        subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=1500,
                       env=dict(os.environ, LD_LIBRARY_PATH=str(args.qemu / "lib/x86_64-linux-gnu")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("vm", "driver", "deployer", "cosign", "signer", "signed-dir", "recording", "output",
                "sysroot", "qemu", "kernel", "cc"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--host", type=Path, choices=[Path(h) for h in ("x86_64", "i686", *ABIS)], required=True)
    parser.add_argument("--site", choices=tuple(PROFILES), required=True)
    parser.add_argument("--expect-refusal", choices=REFUSALS,
                        help="negative control. For signer provide a different public cert, for driver an unsigned ELF")
    parser.add_argument("--direct-io", action="store_true",
                        help="compare direct host disk access with guest flushes enabled")
    add_serial_tcg(parser)
    args = parser.parse_args()
    if args.serial_tcg and args.host.name not in ABIS:
        parser.error("--serial-tcg requires an ARM guest")
    verify_gate()
    args.output = args.output.resolve()
    require(args.output.is_relative_to(Path(__file__).resolve().parents[2] / ".tmp"), "use project .tmp")
    args.output.mkdir(parents=True, exist_ok=False)
    files = stage(args)
    start = time.monotonic_ns()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    if args.host.name in ABIS:
        boot(args, files)
    else:
        boot_x86(args, files)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    usage = dict(host=args.host.name, site=args.site, wall_ns=time.monotonic_ns() - start,
                 disk_cache="none" if args.direct_io else "default",
                 mode=("tcg-single" if args.serial_tcg else "tcg-default") if args.host.name in ABIS else "kvm",
                 children_user_us=round((after.ru_utime - before.ru_utime) * 1e6),
                 children_sys_us=round((after.ru_stime - before.ru_stime) * 1e6))
    # Includes the filesystem builder and QEMU, excludes compilation and offline audit.
    (args.output / "image-and-boot.json").write_text(json.dumps(usage) + "\n")
    if args.expect_refusal:
        print(json.dumps(audit_refusal(args)))
        return
    rows = audit(args.output, args.host.name, args.vm, args.deployer, args.driver,
                 site=args.site, recording=args.recording, signed_dir=args.signed_dir, require_timings=True,
                 serial_tcg=args.serial_tcg, cosign=args.cosign, signer=args.signer)
    for row in rows:
        print(json.dumps(row))


if __name__ == "__main__":
    main()

