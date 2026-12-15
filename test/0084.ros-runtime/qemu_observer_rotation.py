"""Exercise reviewed lab releases through a systemd user manager in an isolated Linux guest.

The host signing keys and the authority to approve releases are never put
in the guest. Use separate commissioning disks and fresh, private output.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from qemu_observer_continuity import FIXTURES, boot, create_suite
from verify_guest_storage import sha
from storage_readback import compare
from verify_guest_sessions import disk
from verify_industrial_deployment import HOSTS, require


def manager_files(host, roots, extras):
    """Use the manager ABI of the kernel, including for 32-bit application guests."""
    arm = host in HOSTS[2:]
    triple = "aarch64-linux-gnu" if arm else "x86_64-linux-gnu"
    paths = [extras, roots / "aarch64"] if arm else [Path("/")]
    interp = "lib/ld-linux-aarch64.so.1" if arm else "lib64/ld-linux-x86-64.so.2"
    result = {}
    needs = ["usr/lib/systemd/systemd", "usr/lib/systemd/systemd-executor", interp]
    while needs:
        name = needs.pop()
        if name in result:
            continue
        src = next((p / name for p in paths if (p / name).is_file()), None)
        require(src is not None, f"missing systemd dependency {name}")
        src = src.resolve()
        require(any(src.is_relative_to(p.resolve()) for p in paths), f"untrusted dependency {src}")
        result[name] = src
        elf = subprocess.check_output(["readelf", "-d", src]).decode()
        for dep in re.findall(r"Shared library: \[(.*?)\]", elf):
            if dep.startswith("ld-linux-"):
                continue
            sub = "systemd/" if dep.startswith(("libsystemd-shared-", "libsystemd-core-")) else ""
            needs.append(f"usr/lib/{triple}/{sub}{dep}")
    return result


def alert_services(sdk, files, modes, site, put, system=False):
    """Stage the SDK units. Only the isolated user manager needs the UID bridge."""
    site["alarm_socket"] = "/var/lib/wros/relay/notify.sock"
    templates = sdk / "examples/unattended"
    conf = "wros-observer.service.d/delivery.conf"
    sources = {"units/" + conf: templates / conf, "platform/robot_state/delivery_service.py": sdk / "delivery_service.py"}
    if not system:
        files["test_identity.py"] = FIXTURES / "test_identity.py"
    for role, uid in (("inbox", 24005), ("relay", 24004)):
        name = "wros-alert-" + role + ".service"
        path = templates / name
        sources["units/" + name] = path
        content = path.read_text()
        command, = re.findall(r"^ExecStart=(.*)$", content, re.M)
        require(f"User={uid}\nGroup=24004\n" in content and "Type=notify\n" in content, "service identity changed")
        if system:
            put("units/" + name + ".d/test.conf",
                "[Unit]\nDefaultDependencies=no\nAfter=wros-fixture.service\nRequires=wros-fixture.service\n"
                "[Service]\nEnvironment=LD_LIBRARY_PATH=/work/lib\nStandardOutput=append:/run/alert.log\n"
                "StandardError=append:/run/alert.log\n")
            continue
        put("units/" + name + ".d/test.conf",
            "[Unit]\nDefaultDependencies=no\n[Service]\nUser=root\nGroup=root\n"
            "Environment=LD_LIBRARY_PATH=/work/lib\nStandardOutput=append:/run/alert.log\n"
            "StandardError=append:/run/alert.log\nExecStart=\n"
            f"ExecStart=/usr/bin/python3 -IBS /work/test_identity.py {uid} {command}\n")
    files.update(sources)
    modes.update({key: 0o644 for key in sources})
    return {name: sha(path) for name, path in sources.items()}


def setup(args, root, suite):
    sys.path.insert(0, str(args.sdk / "platform"))
    from robot_state.unattended import ROTATION, encode
    out = args.output
    sdk = args.sdk / "platform/robot_state"
    reviewed = json.loads(args.reviews.read_bytes())[args.host]
    source = args.source / args.host / "final-fleet-0/signed.ext4"
    incident = out.parent / (args.host + ".source-inconsistent")
    require(compare(source, incident)["sha256"] == reviewed["source"], "commissioned disk changed")
    out.mkdir(parents=True)
    shutil.copyfile(source, root)
    require(sha(root) == reviewed["source"], "bad clone")
    script = (FIXTURES / "init.sh").read_text().replace('LD_LIBRARY_PATH=/work/lib /work/usr/bin/python3.??',
        (FIXTURES / "system-setup.sh").read_text() + '\nLD_LIBRARY_PATH=/work/lib /work/usr/bin/python3.??')
    script = script.replace("echo CONTINUITY_FAILED",
        'echo CONTINUITY_FAILED\n    test ! -e /run/service.log || "$b" tail -n 12 /run/service.log')
    system = getattr(args, "system_manager", False)
    if system:
        require(args.systemd_alerts, "system manager fixture needs both alert units")
        script = script.split("LD_LIBRARY_PATH=/work/lib /work/usr/bin/python3.??", 1)[0]
        script += (FIXTURES / "system-manager.sh").read_text()
    (out / "init").write_text(script)
    cmd = 'rm /init\nwrite "' + str(out / "init") + '" /init\nset_inode_field /init mode 0100755\n'
    subprocess.run(["/usr/sbin/debugfs", "-w", "-f", "-", root], input=cmd.encode(),
                   check=True, stdout=subprocess.DEVNULL)
    require(disk(root, "init") == script.encode(), "init readback")
    releases = reviewed["releases"]
    for r in releases:
        for name, digest in r["artifacts"].items():
            import hashlib
            require(hashlib.sha256(disk(root, name)).hexdigest() == digest, f"different {name}")

    def customize(files, modes, site, py):
        import hashlib
        from robot_state.unattended import CODE, SCHEMA
        files["director.py"] = files["bench.py"]
        files["bench.py"] = FIXTURES / "managed.py"
        files["hold.py"] = FIXTURES / "power_cut.py"
        files["platform/robot_state/delivery.py"] = sdk / "delivery.py"
        for name in files:
            if name.startswith("platform/"):
                modes[name] = 0o644

        def put(key, content, mode=0o644):
            path = out / "stage" / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
            files[key], modes[key] = path, mode

        users = "root:x:0:0:root:/root:/bin/sh\n"
        groups = "root:x:0:\n"
        if system:
            users += ("relay:x:24004:24004:Relay:/var/lib/wros/relay:/bin/false\n"
                      "inbox:x:24005:24004:Inbox:/var/lib/wros/inbox:/bin/false\n")
            groups += "wros:x:24004:relay,inbox\n"
        put("manager/etc/passwd", users)
        put("manager/etc/group", groups)
        put("manager/etc/machine-id", os.urandom(16).hex() + "\n")
        for name, src in manager_files(args.host, args.sysroots, args.extra).items():
            files["manager/" + name] = src
            modes["manager/" + name] = 0o755
        put("manager.list", "".join(name[8:] + "\n" for name in files if name.startswith("manager/")))
        unit = "wros-observer.service"
        files["units/" + unit] = sdk / "examples/unattended" / unit
        put("units/default.target", "[Unit]\nDescription=Test boot target\nDefaultDependencies=no\nWants=" + unit + "\n")
        put("units/" + unit + ".d/site.conf", "[Unit]\nDefaultDependencies=no\n[Service]\nMemoryMax=1536M\n"
            "Environment=LD_LIBRARY_PATH=/work/lib\nStandardOutput=append:/run/events\nStandardError=append:/run/service.log\n")
        if system:
            put("system-manager", "1")
            files["system_manager.py"] = FIXTURES / "system_manager.py"
            put("units/wros-fixture.service", "[Unit]\nDefaultDependencies=no\n[Service]\nType=notify\n"
                "EnvironmentFile=/run/fixture.env\nEnvironment=LD_LIBRARY_PATH=/work/lib TMPDIR=/run/staging "
                "TMP=/run/staging TEMP=/run/staging\nMemoryMax=256M\nMemorySwapMax=0\n"
                "ExecStart=/usr/bin/python3 -IBS /work/system_manager.py\n"
                "StandardOutput=tty\nStandardError=tty\nTTYPath=/dev/console\n")
        alerts = alert_services(sdk, files, modes, site, put, system) if args.systemd_alerts else {}
        site["interval_ms"] = getattr(args, "interval_ms", site["interval_ms"])
        schedule = dict(schema=ROTATION, releases=[], recover_read_to="/run/archive")
        code = {key: sha(sdk / key) for key in CODE}
        staged = int(time.time())
        switch = staged + args.switch_after
        if args.minimum_observation_seconds:
            put("minimum-observation-seconds", str(args.minimum_observation_seconds))
            require(staged + args.minimum_observation_seconds < releases[-1]["expires"],
                    "last credential does not cover the requested run")
        for index, r in enumerate(releases):
            role = r["role"]
            key = f"release-{index+1}.json"
            plan = dict(site, approval=r["approval"], bundle=f"/bundle/{role}", policy_root=f"/trust/{role}",
                        runtime=f"/bin/runtime-{role}", runtime_elf_signer=f"/trust/{role}/publisher.pem",
                        manifest_sha256=r["manifest"])
            put(key, encode(plan) + b"\n", 0o600)
            path = "/work/" + key
            pin = hashlib.sha256(encode([SCHEMA, path, sha(files[key]), code])).hexdigest()
            schedule["releases"].append(dict(plan=path, pin=pin, signer_sha256=r["signer"],
                activate_unix=switch if index else r["starts"], expire_unix=r["expires"] if index else switch+300))
        require(switch+300 < min(r["expires"] for r in releases), "renew lab credentials before running")
        put("rotation.json", encode(schedule) + b"\n", 0o600)
        pin = hashlib.sha256(encode([ROTATION, "/etc/wros/observer.json", sha(files["rotation.json"])]))
        put("rotation.pin", pin.hexdigest(), 0o600)
        (out / "service-review.json").write_text(json.dumps(dict(switch=switch, minimum_seconds=args.minimum_observation_seconds, direct_disks=args.direct_disks, interval_ms=site["interval_ms"],
                    native_aio=getattr(args, "native_aio", False), pin=pin.hexdigest(),
                    code=code, system_manager=system, manager=sha(files["manager/usr/lib/systemd/systemd"]),
                    service=sha(files["units/"+unit]), relay=sha(sdk / "delivery.py"), alerts=alerts), indent=2))

    create_suite(args, releases[0], suite, customize=customize)
    for path in (suite, root):
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
        require(compare(path, path.with_suffix(".inconsistent"))["sha256"] == sha(path),
                f"storage inconsistency {path}")
    (out / "initial.json").write_text(json.dumps(dict(root=sha(root), suite=sha(suite))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("reviews", "source", "output", "sysroots", "sdk", "qemu", "kernels", "extra"):
        parser.add_argument("--" + key, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--host", choices=HOSTS, required=True)
    parser.add_argument("--switch-after", type=int, required=True, help="test-only seconds from staging to activation")
    parser.add_argument("--minimum-observation-seconds", type=int, default=0, help="guest test span only")
    parser.add_argument("--system-manager", action="store_true", help="run the actual system manager as guest PID 1")
    parser.add_argument("--systemd-alerts", action="store_true", help="order all alert services via the test manager")
    parser.add_argument("--interval-ms", type=int, default=3000, help="lab sampling interval, included in plan review")
    parser.add_argument("--native-aio", action="store_true", help="use Linux native AIO with --direct-disks")
    parser.add_argument("--direct-disks", action="store_true", help="use direct I/O on test guest disks")
    parser.set_defaults(cycles=2, power_cut=False)
    args = parser.parse_args()
    require(0 <= args.minimum_observation_seconds < 5000 and args.switch_after > 0, "invalid lab time budget")
    require(args.interval_ms > 0, "positive sampling interval required")
    require(not args.native_aio or args.direct_disks, "native AIO requires --direct-disks")
    os.umask(0o077)
    root = args.output / "root.ext4"
    suite = args.output / "suite.ext4"
    # Do not issue several large image copies, fsyncs, and verification
    # scans together on the same disk. Never hold this lock while running.
    args.output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (args.output.parent / ".prepare.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        setup(args, root, suite)
        print(args.host, "PREPARED", flush=True)
    for step in (6, 4, 5):
        boot(args, root, suite, step)
