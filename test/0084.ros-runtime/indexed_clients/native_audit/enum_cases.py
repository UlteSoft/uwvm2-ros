"""Exercise enum arguments as positional, named and invalid wire values."""

import contextlib
import enum
import io
import json
import signal
import sys
import time
from unittest.mock import patch

import elephant_run as raw
from elephant_contracts import RELEASE, local_broker
from evidence import OUT, SDK, check, digest, guard


def run():
    guard()
    signal.signal(signal.SIGPROF, raw.alarm)
    classes, *hooks = raw.original()
    full = json.loads((OUT / "elephant.json").read_bytes())
    proof = {}
    with local_broker(SDK) as (api, b), patch.object(time, "sleep", lambda _: None):
        for name, record in sorted(full.items()):
            model, method = name.split("/")
            if model not in ("Phoenix", "ElephantRobot") or "inputs" not in record:
                continue
            desc = raw.METHODS[name]
            params = [p["name"] for p in desc["parameters"]]
            # Choose the exact enum-valued arguments used by the independent OEM oracle.
            args = next(
                (
                    values
                    for values in raw.candidates(name, desc)
                    if b.encode_value(values) == record["inputs"]
                ),
                None,
            )
            if "state_cases" in record:
                from elephant_components import Sample

                args = Sample(name, False).args
                check(b.encode_value(args) == record["inputs"], name)
            check(args is not None, name)
            slots = [i for i, v in enumerate(args) if isinstance(v, enum.Enum)]
            if not slots:
                continue
            cls = classes[model]
            route_key = RELEASE + ":call:" + desc["route"]
            route = api._routes[route_key]

            def frame(args, kw):
                return b"\0" + api.encode(route["request"], api.native_request(name, *args, **kw))

            def success(values, named):
                body = frame([], dict(zip(params, values))) if named else frame(values, {})
                pos, kw = b.unpack_call(api, route, body)
                b._vendor_enums(object.__new__(cls), model, desc, pos, kw)
                for i, val in enumerate(values):
                    actual = kw[params[i]] if named else pos[i]
                    check(type(actual) is type(val) and actual == val, (name, i, "enum identity"))
                trace, value = raw.direct(cls, hooks, desc, values)
                item = {}
                pipe = raw.Pipe(api, b, model, cls, hooks, [(name, route_key, body, trace, value, item)])
                b.run_worker(pipe, pipe.site, lambda *_: pipe.obj)
                check(pipe.count == 1 and item["request"] == digest(body), name)
                return item

            sample = proof[name] = dict(
                slots={params[i]: type(args[i]).__name__ for i in slots},
                named=success(args, True),
                invalid={},
            )
            for key in ("response", "observation"):
                check(sample["named"][key] == record[key], (name, key))
            for i in slots:
                for label, v, kind in (("boolean", True, "TypeError"), ("unknown", 1 << 28, "ValueError")):
                    bad = list(args)
                    bad[i] = v
                    body = frame([], dict(zip(params, bad))) if label == "boolean" else frame(bad, {})
                    pipe = raw.FailurePipe(
                        api, b, model, cls, hooks, [(name, route_key, body, None, None, {})]
                    )
                    pipe.expected_code = b"\1" + kind.encode()
                    b.run_worker(pipe, pipe.site, lambda *_: pipe.obj)
                    check(pipe.observed and not pipe.events, (name, i, label))
                    sample["invalid"][params[i] + "/" + label] = dict(
                        request=digest(body), response=digest(pipe.expected_code)
                    )
            if name == "Phoenix/jog_stop":
                m = sys.modules[cls.__module__]
                sample["axis"] = success([m.JogMode.JOG_TELEOP, m.Axis.Z], True)
            if name == "Phoenix/set_mode":
                sample["step"] = success(["STEP_MODE"], True)
    return proof


if __name__ == "__main__":
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        proof = run()
    (OUT / "enums.json").write_text(json.dumps(proof, sort_keys=True) + "\n")
    print(
        len(proof),
        sum(len(v["slots"]) for v in proof.values()),
        sum(len(v["invalid"]) for v in proof.values()),
    )
