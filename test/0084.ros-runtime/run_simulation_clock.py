"""Exercise uwvm_ros_v2 time through the actual Linux simulation descriptor."""
import argparse
from pathlib import Path
import re
import socket
import struct
import subprocess
import tempfile
import time

from run_scene_vm import Guest, ROOT, policy


def scenario(late=False):
    source = ROOT / "src/uwvm2/imported/ros/runtime/contract.h"
    operations = [
        dict(name=name, words=int(words), bytes=int(size))
        for name, words, size in re.findall(
            r' X\(\w+,"([^"]+)","[^"]+",(\d+),(-?\d+)\)', source.read_text()
        )
        if name.startswith(("clock.", "timer.", "wait.")) and name != "clock.update"
    ]
    flags = policy(operations)
    for alias, purpose in [("time", "clock.ros"), ("tick", "timer"), ("wait", "wait")]:
        actions = [row["name"] for row in operations if row["name"].startswith(purpose.split(".")[0] + ".")]
        flags += ["--ros-scene-grant", "robot", alias, purpose, alias, "simulation",
                  ",".join(actions + ["resource.observe"])]
        flags += ["--ros-scene-limit", "robot", alias, "max-resources", "1"]
    flags += ["--ros-scene-limit", "robot", "wait", "max-wait-members", "1",
              "--ros-scene-limit", "robot", "wait", "max-wait-ns", "100"]
    g = Guest(operations)
    clock, timer, wait = [g.open(alias) for alias in ["time", "tick", "wait"]]
    g.call("clock.create", clock, [2])
    source = g.save("source")
    g.call("clock.read", clock, [source])
    for offset, value in enumerate([0, 1, 1, 2]):
        g.equal(g.word(512 + 8*offset), value)
    g.call("timer.create", timer, [clock, source])
    tick = g.save("timer")
    g.call("timer.reset", timer, [tick, 10, 10])
    g.call("wait.create", wait)
    group = g.save("group")
    g.call("wait.add", wait, [group, timer, tick, 4, 77])
    g.call("wait.poll", wait, [group, 0], expected=110)
    g.call("wait.poll", wait, [group, 101], expected=13)
    if late:
        # A late reply cannot silently coalesce a missed control cycle.
        g.call("wait.poll", wait, [group, 100], expected=5)
        return flags, g.render()
    for due in [10, 20, 30]:
        g.call("wait.poll", wait, [group, 100])
        for offset, value in enumerate([77, 4, 1], 1):
            g.equal(g.word(512 + 8*offset), value)
        g.call("timer.take", timer, [tick])
        for offset, value in enumerate([due, due, 1, 1]):
            g.equal(g.word(512 + 8*offset), value)
    g.call("timer.cancel", timer, [tick])
    g.call("wait.poll", wait, [group, 15], expected=110)
    g.call("clock.read", clock, [source])
    g.equal(g.word(512), 45)
    return flags, g.render()


def exercise(command, delay, late=False):
    host, guest = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with host, guest:
        host.settimeout(20)
        args = [command[0], "--wasip1-simulation-clock-fd", str(guest.fileno()), *command[1:]]
        child = subprocess.Popen(args, pass_fds=(guest.fileno(),))
        guest.close()
        waits = []
        try:
            now = 0
            while request := host.recv(64):
                op, deadline = struct.unpack("<QQ", request)
                if op == 1:
                    assert deadline >= now
                    time.sleep(delay)
                    now = deadline + int(late)
                    waits.append(deadline)
                else:
                    assert (op, deadline) == (0, 0)
                host.sendall(struct.pack("<Q", now))
            status = child.wait(timeout=10)
            assert status == 0, status
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    assert waits == ([10] if late else [10, 20, 30, 45]), waits
    if late:
        print("PASS ROS clock refuses a late wait reply")
    else:
        print(f"PASS ROS timer and wait boundaries {waits} ns, host delay {delay} s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--engine", choices=["int", "aot"], default="int")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        wat = Path(directory) / "time.wat"
        wasm = wat.with_suffix(".wasm")
        def compile_guest(late=False):
            flags, module = scenario(late)
            wat.write_text(module)
            subprocess.run(["wat2wasm", "--enable-multi-memory", "--debug-names", wat, "-o", wasm], check=True)
            return [args.runtime.resolve(), f"--runtime-{args.engine}", "--wasm-set-main-module-name", "main",
                    *flags, "--run", wasm]

        command = compile_guest()
        for delay in (0, 0.025):
            exercise(command, delay)
        # No fallback to wall time if the host omitted its simulation source.
        result = subprocess.run(command, capture_output=True, timeout=10)
        assert result.returncode != 0
        exercise(compile_guest(late=True), 0, late=True)


if __name__ == "__main__":
    main()
