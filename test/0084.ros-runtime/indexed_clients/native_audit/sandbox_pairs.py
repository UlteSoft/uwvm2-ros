"""One disconnected vendor call per fork, with no inherited device handles."""

import json
import os
import signal
import tempfile
import time
from pathlib import Path

from evidence import ROOT, check, guard


def task(key, entry, callback, limit=6, timeout=8):
    guard()
    check(len(list(Path("/proc/self/task").iterdir())) == 1, "do not fork a multithreaded process")
    check(
        Path(os.environ["TMPDIR"]).resolve().is_relative_to(Path(os.environ["Z"]).resolve()), "scratch path"
    )
    todo = iter((name, side) for name in entry for side in ("native", "wrapped"))
    active = {}
    results = {name: {} for name in entry}

    def launch(name, side):
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(read)
                os.setsid()
                signal.signal(signal.SIGALRM, signal.SIG_DFL)
                signal.alarm(timeout)
                sink = os.open(os.devnull, os.O_RDWR)
                for fd in range(3):
                    os.dup2(sink, fd)
                os.close(sink)
                work = ROOT / "isolated" / key
                work.mkdir(parents=True, exist_ok=True)
                os.chdir(tempfile.mkdtemp(dir=work))
                try:
                    data = callback(name, side)
                except Exception as err:
                    data = dict(error=type(err).__name__, detail=str(err)[:230])
                message = json.dumps(data, allow_nan=False).encode()
                if len(message) > 4000:
                    os._exit(71)
                os.write(write, message)
                os._exit(0)
            except BaseException:
                os._exit(72)
        os.close(write)
        active[pid] = name, side, read, time.monotonic()

    while True:
        while len(active) < limit:
            pair = next(todo, None)
            if pair is None:
                break
            launch(*pair)
        if not active:
            break
        for pid, (name, side, read, started) in list(active.items()):
            which, status = os.waitpid(pid, os.WNOHANG)
            if not which:
                if time.monotonic() - started > timeout + 2:
                    os.kill(pid, signal.SIGKILL)
                continue
            active.pop(pid)
            code = os.waitstatus_to_exitcode(status)
            os.set_blocking(read, False)
            try:
                data = os.read(read, 4096)
            except BlockingIOError:
                data = b""
            os.close(read)
            results[name][side] = (
                json.loads(data) if code == 0 and data else dict(error="process", status=code)
            )
        if active:
            time.sleep(0.001)
    return results
