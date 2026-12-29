"""Test director for an isolated guest. systemd starts the actual production client."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

sys.path.insert(0, "/work")
import director as d

SOCK = Path("/run/delivery.sock")
OUT = Path("/run/events")
LOG = Path("/run/service.log")
SYSTEM = Path("/work/system-manager").is_file()
if SYSTEM:
    import system_manager
ALERT_UNITS = SYSTEM or Path("/work/test_identity.py").is_file()
INBOX = Path("/var/lib/wros/inbox/queue" if ALERT_UNITS else "/run/inbox")
SPOOL = Path("/var/lib/wros/relay/queue" if ALERT_UNITS else "/run/spool")
ARCHIVE = Path("/run/archive")
UNIT = "wros-observer.service"
CG = Path("/sys/fs/cgroup/manager/system.slice" if SYSTEM else "/sys/fs/cgroup/manager/app.slice") / UNIT
PLAN = "/etc/wros/observer.json"


def deliverer(address, uid, sender, base, recipient=False):
    address.unlink(missing_ok=True)
    base.mkdir(mode=0o700, exist_ok=True)
    os.chown(base, uid, uid)
    flags = [] if recipient else ["--recipient", str(SOCK), "--recipient-uid", "24005"]
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as s:
        s.bind(str(address))
        os.chown(address, sender, sender)
        address.chmod(0o600)
        proc = subprocess.Popen([*d.PYTHON, "/work/platform/robot_state/delivery.py", "--bound-fd", str(s.fileno()),
                                 "--peer-uid", str(sender), "--directory", str(base), *flags],
                                user=uid, group=uid, extra_groups=[], pass_fds=(s.fileno(),),
                                stdin=d.DEVNULL, stdout=subprocess.PIPE)
    d.check(proc.stdout.readline() == b"ALERT_READY\n", "recipient startup")
    return proc


def manager():
    if SYSTEM:
        return system_manager.ready()
    os.environ.update(SYSTEMD_UNIT_PATH="/work/units", SYSTEMD_GENERATOR_PATH="",
                      SYSTEMD_ENVIRONMENT_GENERATOR_PATH="", SYSTEMD_LOG_TARGET="console",
                      SYSTEMD_LOG_LEVEL="info", HOME="/root", XDG_RUNTIME_DIR="/run/u")
    return subprocess.Popen(["/usr/lib/systemd/systemd", "--user", "--log-target=console"],
                            env={k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"})


def next_event(handle, mgr, expected):
    deadline = time.monotonic() + 300  # Director only, never a production deadline.
    while True:
        d.check(time.monotonic() < deadline, "check test service startup and stderr")
        pos = handle.tell()
        line = handle.readline()
        if line.endswith("\n"):
            item = json.loads(line)
            if expected != "VERIFIED" or item.get("event") != "VERIFIED":
                d.emit("UNIT_EVENT", body=item)
            d.check(item["event"] == expected, "unexpected service event")
            return item
        handle.seek(pos)
        d.check(mgr.poll() is None, "manager exited")
        time.sleep(.05)


def cpu_counters():
    # Keep the workload parent so the counters survive removal of child groups.
    result = {}
    for group, root in (("manager", CG), ("workloads", Path("/sys/fs/cgroup/workloads"))):
        values = dict(line.split() for line in (root / "cpu.stat").read_text().splitlines())
        result[group] = int(values["usage_usec"])
    return result


def observe(handle, mgr, peer, frame, generation):
    row = next_event(handle, mgr, "VERIFIED")
    # Snapshot the current observation before writing to the emulated serial
    # console. The next scheduled deployment may already be running by the
    # time a slow or descheduled host accepts the previous transcript.
    j = d.journal()
    audit = json.loads((d.BASE / "latest.json").read_bytes())
    d.check(row["generation"] == j["generation"] == generation and audit == j["history"][-1]["receipt"]
            and row["last_verified_attempt"] == audit["attempt_id"], "service receipt mismatch")
    pids = (CG / "cgroup.procs").read_text().split()
    d.check(len(pids) == 1 and (CG / "memory.swap.max").read_text().strip() == "0", "service containment")
    sample = dict(frame=frame, generation=generation, receipt=audit, sequence=row["sequence"],
                  monotonic_ns=time.monotonic_ns(), service_pid=int(pids[0]), cpu_us=cpu_counters(),
                  boot=row["boot"], resources=d.resources(int(pids[0])))
    d.check(peer.communicate()[0] == b"SITE_DATA_PASS\n" and peer.returncode == 0, "test source failed")
    d.emit("UNIT_EVENT", body=row)
    if SYSTEM:
        system_manager.check_ids()
    d.emit("MANAGED_SAMPLE", **sample)
    return int(pids[0])


def check_delivery(blocked):
    name = blocked["alarms"]["FAIL"] + ".json"
    msg = json.loads((INBOX / name).read_bytes())
    d.check(msg["event"] == "FAIL" and msg["event_id"] == blocked["alarms"]["FAIL"]
            and not list(SPOOL.iterdir()), "recipient did not commit the failure")
    d.emit("DELIVERED", message=msg)


def main(step):
    os.umask(0o077)
    d.ARGS[:] = ["--plan", PLAN, "--pin", Path("/work/rotation.pin").read_text()]
    d.emit("BOOT", arch=Path("/work/arch").read_text(), step=step,
           boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    d.clear_socket()
    if step == 6:
        d.BASE.mkdir(mode=0o700)
        ARCHIVE.mkdir(mode=0o700)
        d.command("enable")
    if ALERT_UNITS:
        recipients = []
        for queue, uid in ((INBOX, 24005), (SPOOL, 24004)):
            for path, mode in ((queue.parent, 0o710), (queue, 0o700)):
                path.mkdir(mode=mode, exist_ok=True)
                os.chown(path, uid, 24004)
                path.chmod(mode)
    else:
        recipients = [deliverer(SOCK, 24005, 24004, INBOX, True), deliverer(d.SOCKET, 24004, 0, SPOOL)]
    first = d.journal()["passed"]
    peer, frame = d.start_peer(first + 1)
    OUT.touch(mode=0o600)
    with OUT.open() as stream:
        stream.seek(0, os.SEEK_END)
        mgr = manager()
        if step == 6:
            active = next_event(stream, mgr, "ACTIVATING")
            d.check(active["generation"] == 1, "initial release skipped")
            pid = observe(stream, mgr, peer, frame, 1)
            duration = Path("/work/minimum-observation-seconds")
            until = time.monotonic_ns() + (int(duration.read_text()) * 10**9 if duration.exists() else 0)
            while True:
                peer, frame = d.start_peer(d.journal()["passed"] + 1)
                pos = stream.tell()
                while True:
                    raw = stream.readline()
                    if raw.endswith("\n"):
                        break
                    stream.seek(pos)
                    time.sleep(.05)
                stream.seek(pos)
                if json.loads(raw)["event"] == "ACTIVATING":
                    active = next_event(stream, mgr, "ACTIVATING")
                    d.check(active["generation"] == 2, "unexpected signer switch")
                    d.check(observe(stream, mgr, peer, frame, 2) == pid, "service restarted for rotation")
                    break
                d.check(observe(stream, mgr, peer, frame, 1) == pid, "service restarted")
            peer, frame = d.start_peer(d.journal()["passed"] + 1)
            d.check(observe(stream, mgr, peer, frame, 2) == pid, "service restarted after rotation")
            while time.monotonic_ns() < until:
                peer, frame = d.start_peer(d.journal()["passed"] + 1)
                d.check(observe(stream, mgr, peer, frame, 2) == pid, "service restarted during endurance run")
            os.kill(pid, signal.SIGTERM)
            next_event(stream, mgr, "STOPPED")
            d.clear_socket()
        elif step == 4:
            observe(stream, mgr, peer, frame, 2)
            d.clear_socket()
            stalled = subprocess.Popen(d.PYTHON + ["/work/hold.py", "hold"], stdout=subprocess.PIPE)
            d.check(stalled.stdout.readline() == b"READY\n", "absent source")
            request = stalled.stdout.readline().decode().strip()
            audit = json.loads((d.BASE / "latest.json").read_bytes())
            d.check(len(request) == 64 and audit["stage"] == "supervision" and audit["status"] == "STARTED",
                    "read not in flight")
            if SYSTEM:
                system_manager.limited_child()
            d.emit("CUT_NOW", incident=d.journal()["incident"], receipt=audit, request=request)
            signal.pause()
        else:
            blocked = next_event(stream, mgr, "BLOCKED")
            d.check(blocked["reason"] == "interrupted", "no interruption notice")
            check_delivery(blocked)
            recovered = next_event(stream, mgr, "RECOVERED_READ")
            folder = ARCHIVE / blocked["incident"]
            before = json.loads((folder / "latest.json").read_bytes())
            d.check(recovered["archived_attempt"] == before["attempt_id"] and len(list(folder.glob("vm-*"))) == 1,
                    "missing interrupted read")
            d.emit("ARCHIVE", receipt=before, incident=folder.name)
            observe(stream, mgr, peer, frame, 2)
            d.clear_socket()
            # Stop the site. Receipt and recipient event must identify the same failure.
            offline = next_event(stream, mgr, "BLOCKED")
            check_delivery(offline)
            failure = json.loads((d.BASE / "latest.json").read_bytes())
            message = json.loads((INBOX / (offline["alarms"]["FAIL"] + ".json")).read_bytes())
            d.check(failure["status"] == "FAIL" and failure["stage"] == "supervision"
                    and message["attempt_id"] == failure["attempt_id"], "misattributed site failure")
            d.emit("OFFLINE", receipt=failure)
        for proc in recipients:
            proc.terminate()
            proc.wait()
        d.emit("FINAL", step=step, phase=d.journal()["phase"], passed=d.journal()["passed"])


if __name__ == "__main__":
    main(int(sys.argv[1]))
