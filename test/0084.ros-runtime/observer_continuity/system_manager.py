"""Test director for a disposable Linux guest running systemd as PID 1."""
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import traceback

ROOT = Path("/sys/fs/cgroup")
B = "/bin/busybox"


def check(cond, why):
    if not cond:
        raise RuntimeError(why)


def validate_boot(*, startup=False):
    check(os.environ.get("WROS_SYSTEM_GUEST") == "1" and Path("/work/system-manager").is_file()
          and Path("/proc/1/comm").read_text().strip() == "systemd"
          and Path("/proc/1/exe").samefile("/work/manager/usr/lib/systemd/systemd")
          and "init=/init" in Path("/proc/cmdline").read_text().split(), "not a lab system guest")
    mounts = Path("/proc/mounts").read_text().splitlines()
    for line in mounts:
        _, point, fs, *_ = line.split()
        check(fs not in ("devtmpfs", "tmpfs", "ramfs") and point != "/tmp", line)
    if startup:
        mask, = [r.split() for r in mounts if r.split()[1] == "/dev/shm"]
        check(mask[2] == "ext4" and "ro" in mask[3].split(",") and Path("/dev/shm").samefile("/etc/blocked")
              and Path("/dev/shm").stat().st_mode & 0o777 == 0, "invalid mask")
        # systemd has finished the API mount stage. Remove even the
        # placeholder before authorizing any station process.
        subprocess.run([B, "umount", "/dev/shm"], check=True)
        subprocess.run([B, "mount", "-o", "bind,remount,rw", "/dev"], check=True)
        try:
            Path("/dev/shm").rmdir()
        finally:
            subprocess.run([B, "mount", "-o", "bind,remount,ro", "/dev"], check=True)
    check(not Path("/dev/shm").exists() and not Path("/tmp").exists(), "unexpected temp path")
    check(all(any(r.split()[1:3] == [p, "ext4"] for r in mounts) for p in ("/", "/dev", "/run", "/work")),
          "unexpected guest filesystems")
    print("SYSTEM_MANAGER PID=1 ext4=1", flush=True)


class Started:
    @staticmethod
    def poll():
        return None if Path("/proc/1/comm").read_text().strip() == "systemd" else 1


def ready():
    address = os.environ.pop("NOTIFY_SOCKET")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"READY=1", "\0"+address[1:] if address.startswith("@") else address)
    return Started()


def check_ids():
    ids = []
    for name, uid, gid in (("observer",0,0), ("alert-inbox",24005,24004), ("alert-relay",24004,24004)):
        path = ROOT/"manager/system.slice"/("wros-"+name+".service")
        pid, = (path/"cgroup.procs").read_text().split()
        status = Path(f"/proc/{pid}/status").read_text().splitlines()
        for label, expected in (("Uid:", uid), ("Gid:", gid)):
            values, = [s.split()[1:] for s in status if s.startswith(label)]
            check(set(map(int, values)) == {expected}, f"wrong identity {name}")
        ids.append(f"{name}={uid}/{gid}")
    print("SYSTEM_IDS", *ids, flush=True)


def limited_child():
    # Only a dedicated 16 MiB leaf inside the guest. No global VM policy is changed.
    validate_boot()
    group = ROOT/"fixture-limit"
    group.mkdir()
    (group/"memory.max").write_text("16777216")
    (group/"memory.swap.max").write_text("0")
    child = subprocess.Popen([sys.executable, "-IBS", "-c",
                              "import sys;sys.stdin.buffer.read(1);buf=bytearray(24*1024*1024)"],
                             stdin=subprocess.PIPE)
    try:
        (group/"cgroup.procs").write_text(str(child.pid))
        check((group/"memory.max").read_text().strip()=="16777216" and
              (group/"cgroup.procs").read_text().split()==[str(child.pid)], "test child not isolated")
        child.communicate(b"1")
        counts = dict(r.split() for r in (group/"memory.events").read_text().splitlines())
        check(child.returncode == -signal.SIGKILL and counts["oom_kill"] == "1", "missing guest OOM kill")
        print("GUEST_OOM leaf=16777216 oom_kill=1", flush=True)
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait()
        group.rmdir()


if __name__ == "__main__":
    validate_boot(startup=True)
    try:
        sys.path.insert(0, "/work")
        from bench import main
        step = int(Path("/run/test-step").read_text())
        main(step)
        validate_boot()
        check(not os.listdir("/run/scratch"), "nonempty scratch")
        os.sync()
        print("CONTINUITY_PASS", step, flush=True)
    except Exception:
        traceback.print_exc()
        for path in ("/run/alert.log", "/run/service.log"):
            if Path(path).exists():
                print(Path(path).read_text(errors="replace")[-1400:], flush=True)
        print("CONTINUITY_FAILED", flush=True)
    os.execl(B, B, "poweroff", "-f")
