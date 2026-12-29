"""Only for a disposable guest. Withhold a response during a simulated power loss."""
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys

sys.path.insert(0, "/work")
import director as d


def hold_read():
    expected = (d.BUNDLE / "req").read_bytes()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(d.LOCAL))
        os.setgroups([])
        os.setgid(24003)
        os.setuid(24003)
        server.listen(1)
        print("READY", flush=True)
        peer, _ = server.accept()
        with peer:
            pid, uid, _ = struct.unpack("iII", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            d.check(pid > 0 and uid == 0, "missing deployer")
            raw = peer.recv(64, socket.MSG_WAITALL)
            magic, route, op, size, deadline, sequence = struct.unpack("<8s32sIIqQ", raw)
            d.check(magic == b"WRSPEER1" and route.hex() == d.ROUTE and op == 1
                    and size == len(expected) and deadline == (1 << 63) - 1 and sequence > 0,
                    "wrong read header")
            d.check(not expected or peer.recv(size, socket.MSG_WAITALL) == expected, "wrong read payload")
            print(hashlib.sha256(raw + expected).hexdigest(), flush=True)
            signal.pause()


def run(step):
    os.umask(0o077)
    d.clear_socket()
    d.emit("BOOT", step=step, boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
           arch=Path("/work/arch").read_text(), pin=d.PIN)
    listener = d.relay()
    audit = d.BASE / "latest.json"
    if step == 4:
        d.BASE.mkdir(mode=0o700)
        d.command("enable")
        d.duty(2)
        source = subprocess.Popen(d.PYTHON + [__file__, "hold"], stdin=d.DEVNULL, stdout=subprocess.PIPE)
        d.check(source.stdout.readline() == b"READY\n", "missing test source")
        service = subprocess.Popen(d.LAUNCH + ["run", *d.ARGS], stdin=d.DEVNULL)
        request = source.stdout.readline().decode().strip()
        record, receipt = d.journal(), json.loads(audit.read_bytes())
        d.check(len(request) == 64 and service.poll() is None and record["phase"] == "pending"
                and receipt["status"] == "STARTED" and receipt["stage"] == "supervision", "not in flight")
        d.emit("CUT_NOW", incident=record["incident"], receipt=receipt, request=request)
        signal.pause()
    elif step == 5:
        before, raw = d.journal(), audit.read_bytes()
        d.check(before["phase"] == "pending" and before["passed"] == 2, "lost in-flight record")
        d.command("run", expect=False)
        d.blocked("power_loss")
        d.check(raw == audit.read_bytes() and before["history"] == d.journal()["history"],
                "unexpected replay or history change")
        # Only the test operator can archive these files, after a whole
        # machine reboot. Never feed these remnants to a subsequent launch.
        scratch = Path("/run/scratch")
        remains = sorted(p.name for p in scratch.iterdir())
        d.emit("RECOVERED", incident=before["incident"], receipt=json.loads(raw), remnants=remains)
        if remains:
            blocked = d.journal()
            d.command("resolve", "--incident", blocked["incident"], expect=False)
            d.check(d.journal() == blocked, "released with stale VM directory")
            d.emit("QUARANTINE_REQUIRED", incident=blocked["incident"])
            retained = Path("/run/retained-after-cut")
            retained.mkdir(mode=0o700)
            for name in remains:
                os.rename(scratch / name, retained / name)
            for path in (scratch, retained, retained.parent):
                fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
                os.fsync(fd)
                os.close(fd)
        d.resolve()
        d.duty(1)
        listener.terminate()
        listener.wait()
        d.SOCKET.unlink()
        d.emit("FINAL", step=step, phase=d.journal()["phase"], passed=d.journal()["passed"])
    else:
        raise ValueError(step)


if __name__ == "__main__":
    if sys.argv[1] == "hold":
        hold_read()
    else:
        run(int(sys.argv[1]))
