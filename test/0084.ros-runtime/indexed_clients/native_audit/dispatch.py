"""Probe all model, method and property routes including drivers we cannot initialize."""

import asyncio
import json
from unittest.mock import patch

from elephant_contracts import RELEASE, local_broker
from evidence import OUT, SDK, SITE, check, digest, guard, names


def sample(desc):
    args, kwargs = [], {}
    for i, p in enumerate(desc["parameters"]):
        val = (i, -i - 1, bytes([0, 255]), (1 << 63) + i, "hello", None, True)
        if p["kind"] == "VAR_KEYWORD":
            kwargs["additional_key"] = val
        elif p["kind"] == "KEYWORD_ONLY":
            kwargs[p["name"]] = val
        else:
            args.append(val)
    return args, kwargs


class Recorder:
    def __init__(self, properties):
        self.__dict__.update(properties=properties, events=[])

    def __getattr__(self, attr):
        if attr in self.properties:
            self.events.append((attr, "property_get", [], {}))
            return attr

        def invoke(*args, **kw):
            self.events.append((attr, "call", list(args), kw))
            return (attr, list(args), kw)

        return invoke

    def __setattr__(self, attr, val):
        self.events.append((attr, "property_set", [val], {}))


class Replay:
    def __init__(self, api, broker, model, cases):
        self.api, self.broker = api, broker
        self.results = {}
        self.cases = iter(cases)
        self.current = None
        self.ready = False
        self.closed = False
        self.site = dict(profile=RELEASE, model=model, routes={})
        props = set()
        for name, desc, key, route, raw, args, kw in cases:
            if desc["kind"] == "property_get":
                props.add(desc["attribute"])
            self.site["routes"][key] = dict(sha256=route["sha256"], request_sha256=[digest(raw)])
        self.driver = Recorder(props)
        self.grants = broker.Broker(self.site, factory=lambda *_: self.driver)

    def recv_bytes(self, capacity):
        check(self.ready and not self.driver.events, "unconsumed call")
        try:
            self.current = next(self.cases)
        except StopIteration:
            raise EOFError
        name, _, key, route, raw, *_ = self.current
        signature = bytes.fromhex(route["sha256"])
        check(self.grants.routes[signature][0] == key, name)
        msg = signature + raw
        check(len(msg) <= capacity, name)
        return msg

    def send_bytes(self, data):
        if not self.ready:
            check(data == b"\0", "startup")
            self.ready = True
            return
        name, desc, key, route, raw, args, kw = self.current
        attr, kind = desc["attribute"], desc["kind"]
        check(name not in self.results and data[:2] == b"\0\0", (name, data[:40]))
        value = self.broker.unpack(self.api.decode(route["response"], data[2:])["value"])
        expected = (attr, args, kw) if kind == "call" else attr if kind == "property_get" else None
        check(self.broker.pack(value) == self.broker.pack(expected), name)
        record = [(attr, kind, args, kw)]
        check(self.broker.pack(record) == self.broker.pack(self.driver.events), name)
        self.driver.events.clear()
        self.results[name] = dict(
            request=digest(raw), response=digest(data), observation=digest(self.broker.pack(record))
        )

    def close(self):
        self.closed = True


def rejected(fn, *args):
    try:
        fn(*args)
    except PermissionError:
        return
    raise AssertionError("expected a rejected grant")


def run():
    guard()
    results = {}
    nameset = set(names("elephant", True))
    with local_broker(SDK) as (api, b):
        profiles = json.loads((SITE / "elephant/native_api.json").read_bytes())[RELEASE]
        check(nameset == set(profiles["methods"]), "catalog names")
        for model in profiles["models"]:
            cases = []
            for name in sorted(n for n in nameset if n.startswith(model + "/")):
                desc = api.native_method(name)
                public = api.native_method(name)
                public["attribute"] = "invalid"
                for p in public["parameters"]:
                    p["name"] = "invalid"
                    if isinstance(p.get("default"), list):
                        p["default"].append("invalid")
                check(
                    api.native_method(name) == desc
                    and desc["attribute"] != "invalid"
                    and desc["parameters"] == profiles["methods"][name]["parameters"],
                    name,
                )
                args, kw = sample(desc)
                key = RELEASE + ":call:" + desc["route"]
                route = api._routes[key]
                raw = b"\0" + api.encode(route["request"], api.native_request(name, *args, **kw))
                rejected(b.review, api, route, raw, dict(request_sha256=["0" * 64]))
                cases.append((name, desc, key, route, raw, args, kw))
            if not cases:
                continue
            pipe = Replay(api, b, model, cases)
            rejected(b.Broker, dict(pipe.site, model="different-model"))
            loop = asyncio.new_event_loop()
            with patch.object(asyncio, "new_event_loop", return_value=loop):
                b.run_worker(pipe, pipe.site, lambda *_: pipe.driver)
            check(loop.is_closed() and pipe.closed and len(pipe.results) == len(cases), model)
            results.update(pipe.results)
    check(set(results) == nameset, "dispatch lost a model")
    (OUT / "dispatch.json").write_text(json.dumps(results, sort_keys=True))
    print(len(results), "dispatched with negative digest checks")


if __name__ == "__main__":
    run()
