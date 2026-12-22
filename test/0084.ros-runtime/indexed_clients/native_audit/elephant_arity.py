"""Check arity fast path against inspect for all registered Elephant signatures."""

import hashlib
import json
import os
import statistics
import time
from pathlib import Path
from unittest.mock import patch

from core_timing import cpus
from dispatch import sample
from elephant_contracts import local_broker
from evidence import OUT, SDK, check, digest, guard, names


def calls(params):
    args, kw = sample({"parameters": params})
    yield args, kw
    yield [], {}
    required = []
    named = {}
    for i, p in enumerate(params):
        if p["kind"] not in ("POSITIONAL_OR_KEYWORD", "POSITIONAL_ONLY", "KEYWORD_ONLY"):
            continue
        named[p["name"]] = i + 1
        if "default" not in p and "default_expression" not in p:
            required.append(i + 1)
    yield [], named
    yield required, {}
    if required:
        yield required[:-1], {}
    if params:
        yield [5], {params[0]["name"]: 9}
    yield args, {**kw, "__extra_argument": 1}
    yield [1] * (len(params) + 1), {}
    yield [False, None, 3, (), b"", 1.5], {}


def measure(api, b, inputs):
    # Match the original non-cyclic request path. Use the same descriptors,
    # signature cache and wire codec, including the same request validation.
    def old_record(api, route, args, kwargs):
        n = route["native"]
        method = n["model"] + "/" + n["method"]
        b.signature(api.version, method).bind(*args, **kwargs)
        if "fields" in n:
            raise AssertionError(method)
        return {"arguments": b.pack((list(args), kwargs))}

    def old_unpack(api, route, body):
        if not body or body[0]:
            raise ValueError("bad device frame")
        n = route["native"]
        record = api.decode(route["request"], body[1:])
        method = n["model"] + "/" + n["method"]
        pair = b.unpack(record["arguments"])
        if (
            type(pair) is not tuple
            or len(pair) != 2
            or type(pair[0]) is not list
            or type(pair[1]) is not dict
        ):
            raise ValueError("expected positional and named arguments")
        args, kw = pair
        if any(type(k) is not str for k in kw):
            raise ValueError("expected keyword name")
        b.signature(api.version, method).bind(*args, **kw)
        return args, kw

    def trial(fn, unpack):
        with patch.object(b, "args_record", fn):
            start = time.thread_time_ns()
            for key, args, kw, route, request in inputs:
                api.native_request(key, *args, **kw)
                unpack(api, route, request)
            return time.thread_time_ns() - start

    old = (old_record, old_unpack)
    optimized = (b.args_record, b.unpack_call)
    trial(*old)
    trial(*optimized)
    times = []
    for i in range(8):
        if i % 2 == 0:
            a, c = trial(*old), trial(*optimized)
        else:
            c, a = trial(*optimized), trial(*old)
        times.append([a, c])
    return dict(calls=len(inputs), pairs=times, ratio=statistics.median(a / c for a, c in times))


def run():
    guard()
    docs = {}
    timings = []
    with local_broker(SDK) as (api, b):
        corpus = []
        for name in sorted(names("elephant", True)):
            desc = api.native_method(name)
            params = desc["parameters"]
            route = api._routes[api.version + ":call:" + desc["route"]]
            accepted = rejected = 0
            hashes = hashlib.sha256()
            signature = b.signature(api.version, name)
            for args, kw in calls(params):
                try:
                    signature.bind(*args, **kw)
                except TypeError as exc:
                    expect = str(exc)
                else:
                    expect = None
                encoded = b.pack((args, kw))
                body = b"\0" + api.encode(route["request"], {"arguments": encoded})
                for fn, want in (
                    (lambda: api.native_request(name, *args, **kw), {"arguments": encoded}),
                    (lambda: b.unpack_call(api, route, body), (args, kw)),
                ):
                    try:
                        result = fn()
                    except TypeError as exc:
                        check(expect is not None and str(exc) == expect, (name, str(exc), expect))
                    else:
                        check(expect is None and result == want, (name, result))
                if expect is None:
                    accepted += 1
                else:
                    rejected += 1
                hashes.update(bytes.fromhex(digest(body)))
                hashes.update((expect or "ok").encode())
            if not params:
                raw = api.native_request(name)["arguments"]
                check(raw == b.pack(([], {})), name)
                frame = b"\0" + api.encode(route["request"], {"arguments": raw})
                args, kw = b.unpack_call(api, route, frame)
                args.append(1)
                kw["changed"] = True
                check(b.unpack_call(api, route, frame) == ([], {}), name)
            docs[name] = dict(accepted=accepted, rejected=rejected, trace=hashes.hexdigest())
            if b._plain_arity(api.version, name) is not None:
                args = [i + 1 for i in range(len(params))]
                body = b"\0" + api.encode(route["request"], {"arguments": b.pack((args, {}))})
                corpus.append((name, args, {}, route, body))
        check(len(docs) == 5187 and len(corpus) > 5000, "arity coverage")
        affinity = os.sched_getaffinity(0)
        try:
            for kind in ("core", "atom"):
                ids = cpus(Path("/sys/devices/cpu_" + kind + "/cpus"))
                if ids:
                    cpu = ids[len(ids) // 2]
                    os.sched_setaffinity(0, {cpu})
                    timings.append(dict(group=kind, cpu=cpu, **measure(api, b, corpus)))
                    os.sched_setaffinity(0, affinity)
        finally:
            os.sched_setaffinity(0, affinity)
    (OUT / "arity.json").write_text(json.dumps(docs, sort_keys=True) + "\n")
    (OUT / "arity-timing.json").write_text(json.dumps(timings) + "\n")
    print(
        len(docs),
        len(corpus),
        sum(x["accepted"] for x in docs.values()),
        sum(x["rejected"] for x in docs.values()),
        [r["ratio"] for r in timings],
    )


if __name__ == "__main__":
    run()
