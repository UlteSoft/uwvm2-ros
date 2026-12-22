"""Check each available request and response against rosbags' independent serializers."""

import argparse
import errno
import json
import sys
from hashlib import sha256
from pathlib import Path

import numpy as np
from rosbags.typesys import Stores, get_types_from_msg, get_typestore

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import verify_output
from run_scene_vm import verify_gate


def require(expect, context):
    if not expect:
        raise ValueError(context)


def fails(kind, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except kind:
        return
    raise ValueError(("did not reject", fn, args))


def ref_type(t):
    if isinstance(t, list):
        return ref_type(t[0]) + "[" + (str(t[1]) if t[1] > 0 else "<=" + str(-t[1]) if t[1] < 0 else "") + "]"
    return t


def store_for(group, ros):
    store = get_typestore(Stores.EMPTY)
    defs = {**group["types"]}
    for name, (version, _, _, a, b) in group["methods"].items():
        if version != ros:
            continue
        for side, fields in (("Request", a), ("Response", b)):
            defs[name.replace("/srv/", "/msg/") + "_" + side] = fields
    # Empty messages have one reserved byte in generated ROS 2 types.
    definitions = {}
    for name, fields in defs.items():
        if name in store.fielddefs:
            continue
        src = "\n".join(f"{ref_type(desc)} {key}" for key, desc in fields)
        if not src and ros == 2:
            src = "uint8 reserved"
        definitions.update(get_types_from_msg(src, name))
    store.register(definitions)
    return store


def sample(fields, types, seed=0):
    def field(t, n):
        if isinstance(t, list):
            return [field(t[0], n + i) for i in range(t[1] if t[1] > 0 else min(2, -t[1]) if t[1] < 0 else 2)]
        if t.startswith("string"):
            return "é测" + str(n) if seed else ""
        if "/" in t:
            return sample(types[t], types, n)
        if t == "bool":
            return bool(n % 2)
        if t.startswith("float"):
            return n % 11 - 4.25
        return n % 31 + (1 if t.startswith("u") or t == "byte" else -10)

    return {k: field(desc, i + seed) for i, (k, desc) in enumerate(fields)}


def to_ros(store, name, values):
    def convert(desc, value):
        kind, spec = desc
        if kind == 1:
            return value
        if kind == 2:
            return to_ros(store, spec, value)
        inner, _ = spec
        if inner[0] == 1 and inner[1][0] != "string":
            dtype = {"bool": "bool", "byte": "uint8"}.get(inner[1][0], inner[1][0])
            return np.array(value, dtype=dtype)
        return [convert(inner, item) for item in value]

    return store.types[name](
        *(convert(desc, values[key]) if values else 0 for key, desc in store.fielddefs[name][1])
    )


def run_method(method, store, group, prepared, selector):
    ros = method.ros
    digest = sha256()
    count = 0
    for be in [False, True] if ros == 2 else [False]:
        for seed in [0, 23]:
            trial = []
            for side, fields in [("Request", method._request), ("Response", method._response)]:
                values = sample(fields, group["types"], seed)
                key = method.layout.replace("/srv/", "/msg/") + "_" + side
                obj = to_ros(store, key, values)
                expected = bytes(
                    store.serialize_ros1(obj, key)
                    if ros == 1
                    else store.serialize_cdr(obj, key, little_endian=not be)
                )
                encode = getattr(method, "encode_" + side.lower())
                decode = getattr(method, "decode_" + side.lower())
                actual = encode(values, big_endian=be)
                require(
                    actual == expected,
                    ("serializer", key, be, len(expected), len(actual), expected[:64], actual[:64]),
                )
                require(decode(expected) == values, ("roundtrip", key))
                if expected:
                    fails(ValueError, decode, expected[:-1])
                fails(ValueError, decode, expected + b"X")
                if values:
                    bad = values.copy()
                    bad.pop(next(iter(bad)))
                    fails(ValueError, encode, bad)
                if ros == 2:
                    fails(ValueError, decode, b"\x00\x03" + expected[2:])
                    tail = -len(expected) % 4
                    if tail:
                        padded = expected[:3] + bytes([tail]) + expected[4:] + bytes(tail)
                        require(decode(padded) == values, ("cdr padding", key))
                digest.update(len(actual).to_bytes(4, "little"))
                digest.update(actual)
                trial.append((values, expected))
            (req, rq), (res, rp) = trial
            calls = []

            def exchange(service, body):
                require(service is method and body == rq, service.name)
                calls.append(body)
                return rp

            call = method.bind(exchange, big_endian=be)
            require(call(**req) == res and calls == [rq], method.name)
            fails(ValueError, call, **dict(req, unexpected_parameter=1))
            require(calls == [rq], "sent invalid request")

            def error(service, body):
                calls.append(body)
                raise TimeoutError(method.name)

            fails(TimeoutError, method.bind(error, big_endian=be), **req)
            require(calls == [rq, rq], "unexpected retry")
            if not be:

                def prepared_exchange(service, body):
                    require(
                        (service.name, service.platform, body) == (method.name, method.platform, rq),
                        "snapshot",
                    )
                    return rp

                slot = prepared.prepare(method.platform, method.name, prepared_exchange, **req)
                fails(ValueError, prepared.invoke, selector ^ 1, slot)
                fails(TypeError, prepared.invoke, selector, True)
                require(prepared.invoke(selector, slot) == res, "prepared")
                fails(ValueError, prepared.invoke, selector, slot)
                slot = prepared.prepare(method.platform, method.name, error, **req)
                fails(TimeoutError, prepared.invoke, selector, slot)
                fails(ValueError, prepared.invoke, selector, slot)
                slot = prepared.prepare(method.platform, method.name, prepared_exchange, **req)
                received = []
                dispatch = prepared.dispatcher(lambda key, result: received.append((key, result)))
                require(dispatch(selector, slot) == 0 and received == [(slot, res)], "response")
                require(dispatch(selector, slot) == errno.EINVAL and len(received) == 1, "consumed")
                slot = prepared.prepare(method.platform, method.name, error, **req)
                require(dispatch(selector, slot) == errno.ETIMEDOUT and len(received) == 1, "timeout")
                slot = prepared.prepare(method.platform, method.name, prepared_exchange, **req)
                prepared.cancel(slot)
                fails(ValueError, prepared.invoke, selector, slot)
            count += 1
    return dict(cases=count, signature=digest.hexdigest())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    verify_gate()
    verify_output(args.output.resolve())
    sys.path.insert(0, str(args.sdk / "include/u2rosv2/platform/shared"))
    from ros_services import MissingType, Services

    src = args.sdk / "include/u2rosv2/platform/shared/ros_services.json"
    data = json.loads(src.read_bytes())
    strict = Services(src)
    catalog = Services(src, allow_leju_compat=True)
    from service_bindings import PreparedCalls, describe

    prepared = PreparedCalls(catalog)
    strict_selectors = describe(strict)
    selectors = {(v["platform"], v["name"]): k for k, v in describe(catalog).items()}
    rows = []
    failures = []
    for platform in catalog.platforms:
        group = data[platform]
        stores = {}
        for name in catalog.names(platform):
            info = dict(
                platform=platform, name=name, sha256=group["methods"][name][2], revision=group["revision"]
            )
            try:
                m = catalog.service(platform, name)
                if m.ros not in stores:
                    stores[m.ros] = store_for(group, m.ros)
                selector = selectors[(platform, name)]
                info.update(run_method(m, stores[m.ros], group, prepared, selector), selector=selector)
                if m.layout == name:
                    require(strict_selectors[selector]["name"] == name, name)
                    info.update(status="PASS")
                else:
                    fails(MissingType, strict.service, platform, name)
                    require(selector not in strict_selectors, name)
                    require(m.layout == "motion_capture_ik/srv/" + name.rsplit("/", 1)[-1], name)
                    require(group["methods"][m.layout][2] == m.sha256, name)
                    info.update(status="COMPAT_PASS", layout=m.layout, strict="MISSING_DEPENDENCY")
            except Exception as e:
                if len(failures) < 6:
                    import traceback

                    traceback.print_exc()
                failures.append((platform, name, str(e)[:210]))
                info.update(status="FAIL", reason=str(e)[:210])
            rows.append(info)
        print(platform, len(rows), len(failures), flush=True)
    summary = {
        "passed": sum(r["status"] == "PASS" for r in rows),
        "compatibility": sum(r["status"] == "COMPAT_PASS" for r in rows),
        "total": len(rows),
        "cases": sum(r.get("cases", 0) for r in rows),
        "catalog_sha256": sha256(src.read_bytes()).hexdigest(),
    }
    args.output.write_text(json.dumps(dict(summary=summary, methods=rows), sort_keys=True, indent=1) + "\n")
    print(summary)
    require(not failures and summary["passed"] == 1054 and summary["compatibility"] == 2 and len(rows) == 1056, failures[:4])


if __name__ == "__main__":
    main()
