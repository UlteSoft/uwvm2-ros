"""Interleaved thread CPU costs with fixed ABI recorders. No device or transport latency."""

import ctypes
import importlib.util
import json
import os
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

import drfl_run as d
import kinova_run as k
from core_timing import cpus
from evidence import ROOT, check, digest, guard


def previous():
    folder = Path(tempfile.mkdtemp(dir=ROOT))
    src = [
        (k.HERE / "classic.py", "8e8557c1a0082441b3f58ffc2038f3ebc515a0a0fb0d26f4b7e88143b6babe55"),
        (d.HERE / "drfl_native.py", "55c978a1fd1206f5766f074f8f74698aa0c934ee5d3ee3855426dcf2eeda774b"),
    ]
    for path, _ in src:
        shutil.copyfile(path, folder / path.name)
    subprocess.run(
        [
            "patch",
            "-s",
            "--batch",
            "--fuzz=0",
            "-p0",
            "-i",
            str(Path(__file__).resolve().with_name("driver_before.diff")),
        ],
        cwd=folder,
        check=True,
    )
    for path, pin in src:
        file = folder / path.name
        check(digest(file.read_bytes()) == pin, path)
        spec = importlib.util.spec_from_file_location("before_" + path.stem, file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        yield mod


def drfl(worker, key):
    lib = worker.lib
    api = worker.api
    m = d.methods[key]
    route = api._routes[d.TAG + ":call:/drfl/" + key]
    req = d.sdk.zero(api, route["request"])
    for i, p in enumerate(m["params"]):
        if p["kind"] not in ("handle", "out") and ("/" not in p["wire"] or p["kind"] == "array"):
            req[p["wire_name"]] = d.sample(p, i)
    req["handle"] = next(iter(worker.handles))
    data = api.decode(route["request"], api.encode(route["request"], api.native_request(key, **req)))

    def one():
        lib.clear_calls()
        return worker.call(key, data)

    reply = one()
    trace = lib.read_calls()
    check(trace, key)
    return one, digest(trace + api.encode(route["response"], reply))


def kinova(module):
    layer = "usbcommand"
    name = "GetAPIVersion"
    spec = k.layers[layer]
    site = k.Local(layer, spec)
    key = site.key = k.TAG + ":call:/classic/" + layer + "/" + name
    route = k.classic.catalog(k.HERE / "routes.json")[key]
    site.sha = route["sha256"]
    end = module.Endpoint(key, site)
    req = {p["name"]: k.fixture(spec, p, i) for i, p in enumerate(spec["functions"][name]["arguments"])}
    data = b"\0" + end.api.encode(route["request"], req)
    site.expected = end.api._unframe(route["request"], data)

    def one():
        return end.transact(data, 2**63 - 1)

    reply = one()
    check(reply[:1] == b"\0", name)
    return one, digest(reply)


def measure(pair, count):
    (a, h1), (b, h2) = pair
    check(h1 == h2, "before/after bytes")
    times = [[], []]
    for f in a, b:
        for _ in range(50):
            f()
    for i in range(10):
        for j in (i % 2, 1 - i % 2):
            f = (a, b)[j]
            t = time.thread_time_ns()
            for _ in range(count):
                f()
            times[j].append(time.thread_time_ns() - t)
    old, new = times
    return dict(
        digest=h1,
        n=count,
        before_ns=old,
        after_ns=new,
        speedup=statistics.median(old) / statistics.median(new),
    )


def main():
    guard()
    kb, db = previous()
    file = d.BUILD / "drfl.so"
    cfg = dict(profile=d.TAG, library=file, library_sha256=digest(file.read_bytes()), routes={})
    workers = [m.Library(cfg) for m in (db, d.sdk)]
    for w in workers:
        w.lib.read_calls.restype = ctypes.c_char_p
        w.call("c/_CreateRobotControl", {})
    cases = {"usbcommand.GetAPIVersion": ([kinova(m) for m in (kb, k.classic)], 4000)}
    for key, n in [("c/_get_robot_state", 4000), ("c/_movej", 1500), ("c/_movesj", 180)]:
        cases[key] = ([drfl(w, key) for w in workers], n)
    original = os.sched_getaffinity(0)
    data = []
    try:
        for group in ["core", "atom"]:
            choices = cpus(Path("/sys/devices/cpu_" + group + "/cpus"))
            if not choices:
                continue
            cpu = choices[len(choices) // 2]
            os.sched_setaffinity(0, {cpu})
            results = {name: measure(*args) for name, args in cases.items()}
            check(os.sched_getaffinity(0) == {cpu}, group)
            data.append(dict(cpu=cpu, group=group, results=results))
            print(group, cpu, {name: round(r["speedup"], 3) for name, r in results.items()}, flush=True)
            os.sched_setaffinity(0, original)
    finally:
        os.sched_setaffinity(0, original)
        for w in workers:
            d.release(w, "tcp", next(iter(w.handles)))
    (ROOT / "driver-bench.json").write_text(json.dumps(data, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
