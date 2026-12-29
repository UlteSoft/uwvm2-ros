"""Boot an isolated x86_64 Linux station for the two systemd network timers.

The guest has only a loopback interface. The writable disk contains disposable
lab keys and must remain private. The emitted review contains no key material.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from qemu_observer_continuity import FIXTURES, boot, make, require
from qemu_observer_rotation import manager_files
from storage_readback import compare, save
from verify_guest_sessions import disk
from verify_guest_storage import sha


def populate(args):
    out = args.output
    sdk = args.sdk / "platform/robot_state"
    sys.path.insert(0, str(sdk.parent))
    from robot_state.unattended import CODE, ownership, private_read, encode
    from robot_state.delivery import decode
    out.mkdir(mode=0o700)
    root, suite = out/"root.ext4", out/"suite.ext4"
    files, inputs = {}, {}
    with ownership(out):
        for path in args.records:
            data = private_read(path)
            event = decode(data)
            eid = event["event_id"]
            require(path.name == eid+".json" and event["event"] == "FAIL" and data == encode(event) and
                    eid not in inputs, "not a committed guest failure")
            inputs[eid] = sha(path)
            files["records/"+path.name] = path
    def text(name, value):
        path = out/"stage"/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
        files[name] = path
        return path

    units = sdk/"examples/unattended"
    for unit in ("wros-duty", "wros-renew"):
        for suffix in ("timer", "service"):
            name = unit+"."+suffix
            files["units/"+name] = units/name
        # Accelerate timer intervals only in the guest. Production service commands are unchanged.
        base = "[Unit]\nDefaultDependencies=no\nRequires=wros-fixture.service\nAfter=wros-fixture.service\n"
        text("units/"+unit+".timer.d/lab.conf", base +
             "[Timer]\nOnBootSec=\nOnUnitInactiveSec=\nOnBootSec=1s\nOnUnitInactiveSec=4s\nAccuracySec=1s\n")
        text("units/"+unit+".service.d/lab.conf", base +
             "[Service]\nStandardOutput=append:/run/results.log\nStandardError=append:/run/diagnostics.log\n")
    text("units/default.target", "[Unit]\nDefaultDependencies=no\nWants=wros-duty.timer wros-renew.timer\n")
    text("units/wros-fixture.service", "[Unit]\nDefaultDependencies=no\n[Service]\nType=notify\n"
         "EnvironmentFile=/run/fixture.env\nEnvironment=TMPDIR=/run/staging TMP=/run/staging TEMP=/run/staging\n"
         "ExecStart=/usr/bin/python3 -IB /work/endpoint_director.py\nStandardOutput=tty\n"
         "StandardError=tty\nTTYPath=/dev/console\n")
    text("system-manager", "1")
    for name in ("system_manager.py", "endpoint_director.py"):
        files[name] = FIXTURES/name
    for name in (*CODE, "delivery.py", "relay_https.py", "renew_publisher.py"):
        files["platform/robot_state/"+name] = sdk/name
    files["platform/robot_state/tests/remote_lab.py"] = FIXTURES/"remote_lab.py"
    system = manager_files("x86_64", Path("/"), Path("/"))
    system["etc/passwd"] = text("accounts", "root:x:0:0:Root:/root:/bin/sh\n"
                                  "inbox:x:24005:24004:Inbox:/var/lib/wros/inbox:/bin/false\n"
                                  "wros-publisher:x:24006:24006:Issuer:/var/lib/wros/publisher:/bin/false\n")
    system["etc/group"] = text("groups", "root:x:0:\nwros:x:24004:inbox\nwros-publisher:x:24006:\n")
    system["etc/machine-id"] = text("machine", os.urandom(16).hex()+"\n")
    for name, source in system.items():
        files["manager/"+name] = source
    text("manager.list", "".join(name+"\n" for name in system))
    init = (FIXTURES/"init.sh").read_text().split("for arg in")[0] + """
step=7
"$b" mkdir -p /etc/wros /var/lib/wros /opt/wros/sdk /run/systemd/system /root
"$b" ip link set lo up
while read -r name;do
  if [ ! -e "/$name" ];then
    "$b" mkdir -p "$("$b" dirname "/$name")"
    "$b" ln -s "/work/manager/$name" "/$name"
  fi
done </work/manager.list
"$b" ln -s /work/platform /opt/wros/sdk/platform
""" + (FIXTURES/"system-manager.sh").read_text()
    script = out/"init"
    script.write_text(init)
    busy = Path("/bin/busybox").resolve()
    python = Path("/usr/bin/python3").resolve()
    image = {"init":script, "bin/busybox":busy, "bin/sh":busy, "usr/bin/python3":python}
    standard = Path("/usr/lib") / python.name
    packages = Path("/usr/lib/python3/dist-packages")
    for folder in (standard, packages/"cryptography"):
        for path in folder.rglob("*"):
            if path.suffix in (".py",".so") and not set(path.parts).intersection(("test","tests","tkinter","idlelib")):
                image[path.relative_to("/").as_posix()] = path.resolve(strict=True)
    for path in [*packages.glob("_cffi_backend*.so"), packages/"typing_extensions.py"]:
        image[path.relative_to("/").as_posix()] = path.resolve(strict=True)
    provider = Path("/usr/lib/x86_64-linux-gnu/ossl-modules/legacy.so")
    if provider.is_file():
        image[provider.relative_to("/").as_posix()] = provider.resolve()
    todo = [v for k,v in image.items() if k.endswith(".so")] + [python]
    while todo:
        for dep in re.findall(r"Shared library: \[(.*?)\]", subprocess.check_output(["readelf","-d",todo.pop()],text=True)):
            key = "usr/lib/x86_64-linux-gnu/"+dep
            if key not in image and key not in system and not dep.startswith("ld-linux-"):
                image[key] = (Path("/")/key).resolve(strict=True)
                todo.append(image[key])
    make(root, image, ["proc","sys","run"], file_modes={k:0o755 if not k.endswith(".py") else 0o644 for k in image})
    make(suite, files, [], file_modes={k:0o755 if k.startswith(("manager/usr/","manager/lib64/")) else 0o644 for k in files})
    return root, suite, inputs, {k:sha(v) for k,v in files.items()}


def run(args):
    os.umask(0o077)
    args.host, args.direct_disks, args.native_aio = "x86_64", True, True
    root, suite, inputs, hashes = populate(args)

    def readback(file):
        return compare(file, file.with_suffix(".inconsistent"))["sha256"]

    before = readback(suite)
    initial = readback(root)
    boot(args, root, suite, 7)
    lines = (args.output/"boot-7.log").read_text().splitlines()
    passed, = [json.loads(row.split(" ",1)[1]) for row in lines if row.startswith("TIMERS_PASS ")]
    require(lines.count("SYSTEM_MANAGER PID=1 ext4=1") >= 2 and passed["events"] == inputs, "wrong guest events")
    require(readback(suite) == before, "read-only suite changed")
    results = disk(root, "run/results.log").decode().splitlines()
    diagnostics = disk(root, "run/diagnostics.log").decode()
    require("RENEWAL_FAILED" in diagnostics and "DELIVERY_UNCONFIRMED" in diagnostics, "missing failure alarms")
    status = [json.loads(r) for r in results]
    require(any(r.get("candidate") == passed["candidate"] for r in status) and
            sum(r.get("acknowledged",0) for r in status) == len(inputs), "CLI results differ")
    save(args.output/"review.json", json.dumps(dict(inputs=hashes, root=initial, suite=before, final=readback(root),
         log=sha(args.output/"boot-7.log"), results=status, retries=passed), indent=2).encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sdk","output","kernels","qemu"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--records", type=Path, nargs="+", required=True)
    run(parser.parse_args())
