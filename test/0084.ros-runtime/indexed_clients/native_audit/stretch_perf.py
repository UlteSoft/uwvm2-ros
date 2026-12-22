"""Exercise the Stretch site codec, timeouts and exact wire compatibility with the previous SDK."""

import array
import importlib.util
import json
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import stretch_run as s
from stretch_run import site
import native_worker as worker
from core_timing import cpus
from evidence import ROOT, OUT, check, guard, digest
from validation import matrix, outcome, original, benchmark

PINS = {
    "native.py": "8a9cc5be0d82b6bbff1bb509a96e207c22599b8dcb74042d0b8b1eadf97ee43f",
    "native_worker.py": "a3ed8f25244de57fc3499d877aa59f19d38be06f68ded4a1f90fa56a634cb68c",
}


def previous():
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        for name in PINS:
            shutil.copyfile(Path(site.__file__).with_name(name), Path(tmp) / name)
        subprocess.run(
            [
                "patch",
                "--batch",
                "-s",
                "--fuzz=0",
                "-p0",
                "-i",
                str(Path(__file__).with_name("stretch_before.diff").resolve()),
            ],
            cwd=tmp,
            check=True,
        )
        for name, pin in PINS.items():
            check(digest((Path(tmp) / name).read_bytes()) == pin, name)
        spec = importlib.util.spec_from_file_location("stretch_previous", Path(tmp) / "native.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def socket_checks():
    seen = []
    desc = dict(owner="test", method="probe", declared="test", kind="method")
    profile = dict(version="test", archive_sha256="source")
    a, b = socket.socketpair()
    with a, b:
        client = worker.Client(a, os.getuid(), "key", "hash", profile)

        def respond():
            for i in [1, 2]:
                packet = worker.read_packet(b, time.monotonic_ns() + 5_000_000_000)
                seen.append(packet["sequence"])
                worker.write_packet(
                    b, dict(sequence=i, version="test", source="source", value=packet["data"]["marker"])
                )

        def rejected(deadline, data, error):
            seq = client.sequence
            try:
                client.call(desc, data, deadline)
            except error:
                pass
            else:
                raise AssertionError("sent rejected packet")
            check(client.sequence == seq and not select.select([b], [], [], 0)[0], "peer sequence advanced")

        rejected(1, {}, IOError)
        with patch.object(worker, "now", side_effect=[1, 10]):
            rejected(10, {}, IOError)
        rejected(time.monotonic_ns() + 5_000_000_000, {"bad": float("nan")}, ValueError)
        server = threading.Thread(target=respond)
        server.start()
        try:
            for i in (11, 22):
                rejected(1, {}, IOError)
                check(
                    client.call(desc, dict(marker=i), time.monotonic_ns() + 5_000_000_000) == i,
                    "packet reply",
                )
        finally:
            server.join(6)
        check(not server.is_alive() and seen == [1, 2], seen)
    return seen


def deadlines():
    api = site.HelloRobot("ai-client@0.3.3")
    module = "stretch.core.task"
    name = next(
        n
        for n, (_, d) in site.operations(api.version, module + ".Task").items()
        if d["kind"] == "method" and not d["parameters"]
    )
    op = module + ".Task." + name
    key, record = api.native_request(op)
    ep = object.__new__(site.Endpoint)
    ep.api, ep.route, ep.profile = api, api._routes[key], s.md["profiles"][api.version]
    raw = b"\0" + api.encode(ep.route["request"], record)
    events = {}

    def trial(stage):
        trace = []

        def action(k, value=None):
            trace.append(k)
            return value

        class Task:
            def __getattr__(self, n):
                check(n == name, n)
                return action("member", lambda: action("call", 7))

        obj = Task()
        mod = ModuleType(module)
        mod.Task = Task
        ep.session = SimpleNamespace(
            authorize=lambda *a: action("policy", True), resolve=lambda owner: action("resolve", obj)
        )
        ep._check_module = lambda m: action("module")
        ep.worker = (
            SimpleNamespace(call=lambda *a: action("worker", 7)) if stage.startswith("worker") else None
        )
        with (
            patch.dict(sys.modules, {module: mod}),
            patch.object(
                site,
                "time",
                SimpleNamespace(monotonic_ns=lambda: 100 if stage == "queued" or stage in trace else 1),
            ),
        ):
            try:
                reply = ep._invoke(raw, 100)
            except TimeoutError:
                check(stage not in ("ok", "worker_ok"), stage)
            else:
                check(
                    stage in ("ok", "worker_ok")
                    and site.native_result(api._unframe(ep.route["response"], reply)) == 7,
                    stage,
                )
        events[stage] = trace
        expected = (
            ["policy", "worker"] if ep.worker else ["policy", "module", "module", "resolve", "member", "call"]
        )
        if stage == "queued":
            expected = []
        elif stage in expected:
            expected = expected[: len(expected) - expected[::-1].index(stage)]
        check(trace == expected, (stage, trace))

    for stage in ("queued", "policy", "module", "resolve", "member", "call", "ok", "worker", "worker_ok"):
        trial(stage)
    return events


def vectors(before):
    data = []
    for code in "bBhHiIlLqQfd":
        for values in ([], [0, 1, 7], [0.25, -1.5, 0.0, -0.0] if code in "fd" else [12, 117, 43]):
            val = array.array(code, values)
            wire = site._encode(val)
            check(wire == before._encode(val) == worker.encode(val, None), code)
            for fn in (site._decode, before._decode, worker.decode):
                got = fn(json.loads(json.dumps(wire)), None)
                check(got.typecode == code and got.tobytes() == val.tobytes(), code)
            data.append(wire)
    invalid = [
        ("f", [1e300]),
        ("f", [float("nan")]),
        ("d", [float("-inf")]),
        ("B", [256]),
        ("b", [-129]),
        ("b", {}),
        ("u", []),
    ]
    for code, items in invalid:
        for fn in (site._decode, worker.decode):
            try:
                fn({"$array": [code, items]}, None)
            except (ValueError, OverflowError):
                pass
            else:
                raise AssertionError(code)
    for fn, val in [
        (site._decode, {"$array": ["b", [1]]}),
        (worker.decode, {"$array": ["b", [1]]}),
        (site._encode, array.array("B", [1])),
    ]:
        try:
            fn(val, None, 24)
        except ValueError:
            pass
        else:
            raise AssertionError("nesting")
    for val in [memoryview(b"z").cast("B", []), memoryview(bytearray(8)).cast("h", [2, 2]), memoryview(b"")]:
        got = site._decode(site._encode(val))
        check(
            (val.format, val.shape, val.readonly, val.tobytes())
            == (got.format, got.shape, got.readonly, got.tobytes()),
            "memoryview",
        )
    return dict(
        array_cases=len(data), invalid=len(invalid), wire=digest(json.dumps(data, sort_keys=True).encode())
    )


def run():
    guard()
    old = previous()
    rows, meta = matrix()
    checks = []
    for desc, args, kw in rows:
        for size in range(len(args) + 3):
            vals = list(range(size))
            ref = outcome(original, desc, vals, {})
            check(outcome(site._validate_args, desc, vals, {}) == ref, desc)
            checks.append(ref)

    def request(lib):
        def send(ctx, args, kw):
            api, op = ctx
            key, msg = lib.native_request(api, op, args, kw)
            return api.encode(api._routes[key]["request"], msg)

        return send

    clients = {}
    samples = []
    for name, ver, mod, _, _, _, desc, _ in s.locate():
        if ver not in clients:
            clients[ver] = site.HelloRobot(ver)
        samples.append(((clients[ver], mod + "." + name), *s.vectors(desc["parameters"], False)))
    requests = []
    for row in samples:
        current = request(site)(*row)
        check(current == request(old)(*row), row[0][1])
        requests.append(digest(current))

    def codec(lib):
        def call(v, *_):
            return lib._decode(json.loads(json.dumps(lib._encode(v), allow_nan=False, separators=(",", ":"))))

        return call

    report = dict(
        before=PINS,
        signature=meta,
        arities=len(checks),
        outcomes=digest(s.canonical(checks)),
        requests=len(requests),
        wire=digest(s.canonical(requests)),
        buffers=vectors(old),
        sequence=socket_checks(),
        deadlines=deadlines(),
    )
    timings = {}
    mask = os.sched_getaffinity(0)
    try:
        for kind in ("core", "atom"):
            os.sched_setaffinity(0, mask)
            ids = cpus(Path("/sys/devices/cpu_" + kind + "/cpus"))
            if not ids:
                continue
            cpu = ids[-1]
            os.sched_setaffinity(0, {cpu})
            timings[kind] = dict(
                cpu=cpu,
                binder=benchmark(rows, old._validate_args, site._validate_args, 2),
                request=benchmark(samples, request(old), request(site), 1),
                float8=benchmark(
                    [(array.array("f", [0.25, -1.5] * 4), None, None)], codec(old), codec(site), 400
                ),
                bytes4096=benchmark(
                    [(array.array("B", range(256)) * 16, None, None)], codec(old), codec(site), 6
                ),
            )
            check(os.sched_getaffinity(0) == {cpu}, kind)
    finally:
        os.sched_setaffinity(0, mask)
    (OUT / "stretch-perf.json").write_text(
        json.dumps(dict(checks=report, timings=timings), sort_keys=True, allow_nan=False)
    )
    print(
        "Stretch compatibility",
        len(checks),
        len(requests),
        {k: [round(v["speedup"], 2) for v in r.values() if isinstance(v, dict)] for k, r in timings.items()},
    )


if __name__ == "__main__":
    run()
