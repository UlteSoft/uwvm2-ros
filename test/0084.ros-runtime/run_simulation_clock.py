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


# The second rate starts at t=51 ns. Expected values come from the
# forward deadline law, independent of the runtime's phase inversion.
RATIONAL_WAITS = [48, 50, 51] + [51 + (k * 1001000000000 + 15000) // 30000 for k in range(1, 6)]


def scenario(late=False, local=False, width=32, memory=0):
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
        flags += ["--ros-scene-grant", "robot", alias, purpose, alias, "local" if local else "simulation",
                  ",".join(actions + ["resource.observe"])]
        flags += ["--ros-scene-limit", "robot", alias, "max-resources", "1"]
    flags += ["--ros-scene-limit", "robot", "wait", "max-wait-members", "1",
              "--ros-scene-limit", "robot", "wait", "max-wait-ns", "40000000"]
    g = Guest(operations, width, memory)
    clock, timer, wait = [g.open(alias) for alias in ["time", "tick", "wait"]]
    g.call("clock.create", clock, [2])
    source = g.save("source")
    if local:
        g.call("timer.create", timer, [clock, source])
        tick = g.save("timer")
        g.call("timer.reset", timer, [tick, 10, 10])
        g.call("timer.reset", timer, [tick, 10, 30000, 1001], size=32, expected=22)
        return flags, g.render()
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
    g.call("wait.poll", wait, [group, 40000001], expected=13)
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

    def take(due, actual=None, count=1):
        g.call("timer.take", timer, [tick])
        for offset, value in enumerate([due, due if actual is None else actual, count, 1]):
            g.equal(g.word(512 + 8*offset), value)

    # A late initial reset is allowed. It coalesces 0..18. A malformed
    # replacement, invalid length slot or short sink cannot change this.
    g.call("timer.reset", timer, [tick, 0, 400000000, 1], size=32)
    for num, den in [(0, 1), (1, 0), (1000000001, 1), (1, 1000001)]:
        g.call("timer.reset", timer, [tick, 30, num, den], size=32, expected=22)
    for size in [31, 40]:
        g.call("timer.reset", timer, [tick, 30, 1, 1], size=size, expected=22)
    g.call("timer.reset", timer, [tick, 30, 1, 1], size=32, length=152, expected=22)
    g.call("timer.reset", clock, [tick, 30, 1, 1], size=32, expected=13)
    g.call("timer.take", timer, [tick], capacity=31, expected=90)
    take(0, 45, 19)
    for due in [48, 50]:
        g.call("wait.poll", wait, [group, 100])
        take(due)
    # Legacy one-shot replaces a rate, then a new origin starts without drift.
    g.call("timer.reset", timer, [tick, 51, 0])
    g.call("wait.poll", wait, [group, 1])
    take(51)
    g.call("timer.take", timer, [tick], expected=11)
    g.call("timer.reset", timer, [tick, 51, 30000, 1001], size=32)
    take(51)
    for due in RATIONAL_WAITS[3:]:
        g.call("wait.poll", wait, [group, 40000000])
        take(due)
    g.call("timer.cancel", timer, [tick])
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
    assert waits == ([10] if late else [10, 20, 30, 45, *RATIONAL_WAITS]), waits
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
        def compile_guest(**options):
            flags, module = scenario(**options)
            wat.write_text(module)
            subprocess.run(["wat2wasm", "--enable-memory64", "--enable-multi-memory", "--debug-names", wat, "-o", wasm], check=True)
            return [args.runtime.resolve(), f"--runtime-{args.engine}", "--wasm-set-main-module-name", "main",
                    *flags, "--run", wasm]

        command = compile_guest()
        for delay in (0, 0.025):
            exercise(command, delay)
        # No fallback to wall time if the host omitted its simulation source.
        result = subprocess.run(command, capture_output=True, timeout=10)
        assert result.returncode != 0
        exercise(compile_guest(width=64, memory=1), 0)
        exercise(compile_guest(late=True), 0, late=True)
        subprocess.run(compile_guest(local=True), check=True, timeout=10)
        print("PASS local clock accepts the legacy record only")


if __name__ == "__main__":
    main()
