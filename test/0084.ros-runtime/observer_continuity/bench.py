"""Guest-only test director. Never import or install this file on a robot."""
import dataclasses
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

sys.path.insert(0, "/work/platform")
from robot_state import RobotState

BASE = Path("/run/observer")
BUNDLE = Path("/bundle/abi-0-0")
SOCKET = Path("/run/notify.sock")
PLAN = Path("/work/service.json")
PIN = Path("/work/reviewed.pin").read_text().strip()
PYTHON = [sys.executable, "-IBS"]
LAUNCH = PYTHON + ["/work/platform/robot_state/unattended.py"]
ARGS = ["--plan", str(PLAN), "--pin", PIN]
DEVNULL = subprocess.DEVNULL
PEERS = Path("/sandboxes/robot-state-peers")
ROUTE = (BUNDLE / "digest").read_text().strip()
LOCAL = PEERS / ROUTE


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def journal():
    return json.loads((BASE / "journal.json").read_bytes())["record"]


def emit(event, **fields):
    print("EVIDENCE", json.dumps(dict(event=event, **fields), separators=(",", ":")), flush=True)


def relay_process(mode):
    output = open("/run/relay.jsonl", "ab", buffering=0)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as server:
        server.bind(str(SOCKET))
        os.setgroups([])
        os.setgid(24004)
        os.setuid(24004)
        server.listen()
        print("READY", flush=True)
        while True:
            client, _ = server.accept()
            with client:
                event = json.loads(client.recv(16384))
                output.write(json.dumps(event).encode() + b"\n")
                os.fsync(output.fileno())
                if mode == "barrier":
                    print("BARRIER", flush=True)
                    check(sys.stdin.readline() == "release\n", "missing probe release")
                    mode = "relay"
                if mode == "hold":
                    print("HOLD", flush=True)
                    signal.pause()
                client.sendall(b"ACK " + event["event_id"].encode())


def relay(mode="relay"):
    if SOCKET.is_socket():
        SOCKET.unlink()
    p = subprocess.Popen(PYTHON + [__file__, mode], stdin=subprocess.PIPE if mode == "barrier" else DEVNULL,
                         stdout=subprocess.PIPE)
    check(p.stdout.readline() == b"READY\n", "relay not ready")
    return p


def command(name, *extra, expect=True):
    r = subprocess.run(LAUNCH + [name, *ARGS, *extra], stdout=subprocess.PIPE, stdin=DEVNULL)
    print(r.stdout.decode().strip(), flush=True)
    check((r.returncode == 0) == expect, f"{name} exit {r.returncode}")
    return r.stdout


def clear_socket():
    if LOCAL.is_socket():
        LOCAL.unlink()


def start_peer(serial):
    clear_socket()
    profile = json.loads(PLAN.read_bytes())["profile"]
    api = RobotState(profile)
    sample = api.decode((BUNDLE / "res").read_bytes()[1:])
    frame = b"\0" + api.encode(dataclasses.replace(sample, sec=serial, nanosec=1))
    path = Path("/run/live.bin")
    path.write_bytes(frame)
    p = subprocess.Popen(["/bin/site", ROUTE, BUNDLE / "req", path, "read"], stdin=DEVNULL, stdout=subprocess.PIPE)
    check(p.stdout.readline() == b"SITE_READY\n", "test peer not listening")
    return p, hashlib.sha256(frame).hexdigest()


def resources(pid):
    status = Path(f"/proc/{pid}/status").read_text().splitlines()
    rss = next(int(line.split()[1]) for line in status if line.startswith("VmRSS:"))
    fds = len(os.listdir(f"/proc/{pid}/fd"))
    fs = os.statvfs(BASE)
    groups = [p.name for p in Path("/sys/fs/cgroup/workloads").iterdir() if p.is_dir()]
    check(not groups and not os.listdir("/run/scratch"), "unexpected live workload after verification")
    if Path("/work/system-manager").is_file():
        from system_manager import validate_boot
        validate_boot()
    else:
        check(not Path("/tmp").exists() and not Path("/dev/shm").exists(), "unexpected temp mount")
    return dict(rss_kib=rss, descriptors=fds, journal_bytes=(BASE / "journal.json").stat().st_size,
                journal_files=len(os.listdir(BASE)), disk_free=fs.f_bavail * fs.f_frsize,
                residual_groups=len(groups), scratch_files=len(os.listdir("/run/scratch")))


def duty(count, barrier=None, minimum_seconds=0):
    first = journal()["passed"]
    peer, frame = start_peer(first + 1)
    runner = subprocess.Popen(LAUNCH + ["run", *ARGS], stdin=DEVNULL, stdout=subprocess.PIPE)
    if barrier is not None:
        check(barrier.stdout.readline() == b"BARRIER\n", "probe barrier")
        check(json.loads(command("status"))["writer_active"], "missing active writer")
        command("once", expect=False)
        emit("CONCURRENT_REFUSED")
        barrier.stdin.write(b"release\n")
        barrier.stdin.flush()
    i = 0
    started = None
    while True:
        raw = runner.stdout.readline()
        check(raw, "observer stopped without a verified receipt")
        item = json.loads(raw)
        metrics = resources(runner.pid)
        when = time.monotonic_ns()
        if started is None:
            started = when
        done = i + 1 >= count and when - started >= minimum_seconds * 1_000_000_000
        if done:
            runner.terminate()
        check(item["event"] == "VERIFIED" and item["passed"] == first + i + 1, repr(item))
        check(peer.communicate()[0] == b"SITE_DATA_PASS\n" and peer.returncode == 0, "site exchange failed")
        record = journal()
        receipt = record["history"][-1]["receipt"]
        check(receipt == json.loads((BASE / "latest.json").read_bytes()), "stale audit copy")
        check(item["last_verified_attempt"] == receipt["attempt_id"], "stale event")
        emit("SAMPLE", frame=frame, receipt=receipt, sequence=item["sequence"], probe=item["probe"],
             resources=metrics,
             boot=item["boot"], monotonic_ns=when)
        if done:
            count = i + 1
            break
        i += 1
        peer, frame = start_peer(first + i + 1)
    emit("DRAIN_REQUESTED")
    end = json.loads(runner.stdout.readline())
    check(runner.wait() == 0 and end["event"] == "STOPPED" and end["passed"] == first + count,
          "failed to drain service")
    clear_socket()
    emit("DRAINED", passed=end["passed"])


def blocked(label):
    record = journal()
    check(record["phase"] == "blocked" and record["incident"], label)
    command("once", expect=False)
    check(journal() == record, "retry after fault")
    emit("HELD", label=label, incident=record["incident"], alarms=record["alarms"],
         reason=record["reason"], sequence=record["sequence"])


def resolve():
    record = journal()
    command("resolve", "--incident", "wrong", expect=False)
    check(journal() == record, "wrong incident changed state")
    command("resolve", "--incident", record["incident"])
    check(journal()["phase"] == "ready", "resolution failed")


def run(step):
    os.umask(0o077)
    clear_socket()
    emit("BOOT", step=step, boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
         arch=Path("/work/arch").read_text(), pin=PIN)
    listener = relay("barrier" if step == 1 else "relay")
    if step == 1:
        BASE.mkdir(mode=0o700)
        command("enable")
        command("enable", expect=False)
        duration = Path("/work/minimum-seconds")
        duty(int(Path("/work/cycles").read_text()), barrier=listener,
             minimum_seconds=int(duration.read_text()) if duration.exists() else 0)
    elif step == 2:
        duty(2)
        rights = BUNDLE / "rights.xml"
        saved = rights.read_bytes()
        try:
            rights.write_bytes(saved + b"\n")
            command("once", expect=False)
            blocked("changed_rights")
            audit = json.loads((BASE / "latest.json").read_bytes())
            check(audit["status"] == "FAIL" and audit["stage"] == "approval", "unexpected approval result")
            emit("DEPLOY_FAIL", label="changed_rights", receipt=audit)
        finally:
            rights.write_bytes(saved)
        resolve()
        command("once", expect=False)
        blocked("offline")
        audit = json.loads((BASE / "latest.json").read_bytes())
        check(audit["status"] == "FAIL" and audit["stage"] == "supervision", "unexpected outage result")
        emit("DEPLOY_FAIL", label="offline", receipt=audit)
        resolve()
        listener.terminate()
        listener.wait()
        SOCKET.unlink()
        before = (BASE / "latest.json").read_bytes()
        command("once", expect=False)
        blocked("alarm_unavailable")
        check(before == (BASE / "latest.json").read_bytes(), "unmonitored start")
        resolve()
        listener = relay("hold")
        worker = subprocess.Popen(LAUNCH + ["run", *ARGS], stdin=DEVNULL)
        check(listener.stdout.readline() == b"HOLD\n", "missing probe")
        worker.kill()
        check(worker.wait() == -signal.SIGKILL and journal()["phase"] == "pending", "missing crash journal")
        check(before == (BASE / "latest.json").read_bytes(), "unexpected deployment before probe")
        emit("INTERRUPTED", incident=journal()["incident"])
    elif step == 3:
        before = (BASE / "latest.json").read_bytes()
        command("run", expect=False)
        blocked("interrupted")
        check(before == (BASE / "latest.json").read_bytes(), "blind replay after crash")
        resolve()
        duty(1)
    else:
        raise ValueError(step)
    listener.terminate()
    listener.wait()
    SOCKET.unlink()
    emit("FINAL", step=step, phase=journal()["phase"], passed=journal()["passed"])


if __name__ == "__main__":
    arg = sys.argv[1]
    if arg in ("hold", "relay", "barrier"):
        relay_process(arg)
    else:
        run(int(arg))
