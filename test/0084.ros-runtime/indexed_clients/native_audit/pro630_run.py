"""Disconnect transport, then compare the optional per-device validator to the OEM branch."""

import copy
import io
import json
import signal
import time
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import elephant_run as raw
from elephant_contracts import RELEASE, local_broker
from evidence import OUT, SDK, check, digest, guard

MODEL = "Pro630Client"
VECTORS = ("angles_min", "angles_max", "coords_min", "coords_max")


def controls(api, b, cls, original, config):
    outcomes = {}
    site = dict(profile=RELEASE, model=MODEL, pro630_client_limits=config)

    def rejects(label, fn, kind=ValueError):
        try:
            fn()
        except kind as error:
            check(type(error) is kind, label)
            outcomes[label] = type(error).__name__
        else:
            raise AssertionError(label)

    def prepare(v):
        return b._site_calibration(api, dict(site, pro630_client_limits=v))

    def variant(k, v):
        limits = copy.deepcopy(config)
        limits[k][0] = v
        return limits

    check(b._site_calibration(api, dict(model=MODEL)) is None, "default settings")
    outcomes["default"] = "unchanged"
    rejects("other_model", lambda: b._site_calibration(api, dict(site, model="Pro630")))
    rejects("other_release", lambda: b._site_calibration(SimpleNamespace(version="pymycobot@4.0.7"), site))
    rejects("null", lambda: prepare(None))
    rejects("extra", lambda: prepare(dict(config, more=[])))
    rejects("missing", lambda: prepare(dict(list(config.items())[:-1])))
    rejects("length", lambda: prepare(dict(config, angles_max=[0] * 5)))
    rejects("type", lambda: prepare(dict(config, angles_max=tuple(config["angles_max"]))))
    for label, value in (
        ("nan", float("nan")),
        ("inf", float("inf")),
        ("bool", False),
        ("text", "12"),
        ("large", 10**500),
    ):
        rejects(label, lambda: prepare(variant("angles_max", value)))
    for k, vals in config.items():
        delta = 1 if k.endswith("_max") else -1
        rejects(k, lambda: prepare(variant(k, vals[0] + delta)))
    rejects("empty_range", lambda: prepare(variant("angles_max", config["angles_min"][0])))
    rejects("inverted", lambda: prepare(variant("coords_min", config["coords_max"][0] + 1)))
    with patch.dict(b._PRO630_SOURCES, {"pymycobot.robot_info": "0" * 64}):
        rejects("source", lambda: prepare(config), PermissionError)
    loader = b.importlib.import_module

    def with_existing(name):
        module = loader(name)
        if name != "pymycobot.robot_info":
            return module
        return SimpleNamespace(
            __file__=module.__file__, RobotLimit=SimpleNamespace(robot_limit={MODEL: config})
        )

    with patch.object(b.importlib, "import_module", with_existing):
        rejects("existing", lambda: prepare(config))

    def factory(*args):
        opened.append(True)

    opened = []
    replies = []
    pipe = SimpleNamespace(close=lambda: None, send_bytes=replies.append)
    b.run_worker(pipe, dict(site, pro630_client_limits={}), factory)
    check(not opened and replies == [b"\1ValueError"], "invalid config activated factory")
    outcomes["before_open"] = "ValueError"
    narrow = variant("angles_max", 10)
    restrict = prepare(narrow)
    narrow["angles_max"][0] = 30
    normal = prepare(config)
    a = object.__new__(cls)
    c = object.__new__(cls)
    rejects("wrong_device", lambda: restrict(SimpleNamespace(calibration_parameters=original)))
    rejects("missing_validator", lambda: restrict(a))
    a.calibration_parameters = lambda **kw: None
    rejects("foreign_validator", lambda: restrict(a))
    a.calibration_parameters = c.calibration_parameters = original
    restrict(a)
    restrict(a)
    normal(c)
    rejects("cross_instance", lambda: restrict(c))
    for device in (a, c):
        device.calibration_parameters(class_name=MODEL, angles=[10] + [0] * 5)
    c.calibration_parameters(class_name=MODEL, angles=[20] + [0] * 5)
    rejects("narrow", lambda: a.calibration_parameters(class_name=MODEL, angles=[20] + [0] * 5))
    rejects("vendor_unchanged", lambda: original(class_name=MODEL, angles=[0] * 6), KeyError)
    return outcomes


def run():
    guard()
    signal.signal(signal.SIGPROF, raw.alarm)
    classes, *hooks = raw.original()
    cls = classes[MODEL]
    original = hooks[-1]
    tables = original.__globals__["RobotLimit"].robot_limit
    check(MODEL not in tables, "unexpected upstream table")
    source = copy.deepcopy(tables)
    # Exercise the widest allowed site configuration as a synthetic test vector.
    # No device is instantiated via the SDK constructor in this harness.
    config = {k: list(tables["Pro630"][k]) for k in VECTORS}

    def reference(**kw):
        check(kw["class_name"] == MODEL, "unexpected reference model")
        return original(**{**kw, "class_name": "Pro630"})

    install = raw.install

    def configure(obj, hooks, trace):
        device = install(obj, hooks, trace)
        # CloseLoop.__init__ sets sync_mode before device communication starts.
        device.sync_mode = True
        return device

    class Session(raw.Pipe):
        def recv_bytes(self, size):
            # Reset disconnected I/O before each sample, retaining the SDK's validator.
            self.hooks = [*hooks[:-1], self.obj.calibration_parameters]
            return super().recv_bytes(size)

        def send_bytes(self, data):
            if self.current and data == b"\1ValueError":
                name, *_ = self.current
                check(name == "Pro630Client/go_home" and not self.events, name)
                self.current[-1].update(response=digest(data), outcome="six_axis_rejection")
                self.count += 1
                return
            super().send_bytes(data)
            if self.current:
                self.current[-1]["worker_observation"] = digest(self.broker.pack(self.events))

    results = {}
    with (
        local_broker(SDK) as (api, b),
        patch.object(raw, "install", configure),
        patch.object(time, "sleep", lambda _: None),
    ):
        checks = controls(api, b, cls, original, config)
        (OUT / "pro630-checks.json").write_text(json.dumps(checks, sort_keys=True) + "\n")
        baseline = json.loads((OUT / "elephant.json").read_bytes())
        for name, r in baseline.items():
            if r["level"] != "vendor_error":
                continue
            check(name.startswith(MODEL + "/") and r["reason"] == "KeyError: 'Pro630Client'", name)
            desc = raw.METHODS[name]
            args = b.decode_value(r["inputs"])
            key = RELEASE + ":call:" + desc["route"]
            route = api._routes[key]
            body = b"\0" + api.encode(route["request"], api.native_request(name, *args))
            check(digest(body) == r["request"], name)
            item = results[name] = dict(source=desc["source"], request=digest(body))
            try:
                trace, value = raw.direct(cls, [*hooks[:-1], reference], desc, args)
                expected = b"\0\0" + api.encode(route["response"], {"value": b.pack(value)})
                item.update(outcome="match", events=[e[0] for e in trace], expected_response=digest(expected))
            except ValueError as exc:
                check(name == "Pro630Client/go_home" and "must be 6" in str(exc), (name, str(exc)))
                trace, value = [], None
            pipe = Session(api, b, MODEL, cls, hooks, [(name, key, body, trace, value, item)])
            pipe.site["pro630_client_limits"] = copy.deepcopy(config)

            def factory(*_):
                return configure(pipe.obj, hooks, pipe.events)

            b.run_worker(pipe, pipe.site, factory)
            check(pipe.count == 1 and pipe.obj.calibration_parameters is not original, (name, item))
            check(tables == source, "global limits changed")
    return results


if __name__ == "__main__":
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        results = run()
    (OUT / "pro630.json").write_text(json.dumps(results, sort_keys=True) + "\n")
    from collections import Counter

    print(len(results), Counter(r["outcome"] for r in results.values()))
