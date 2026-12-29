"""Test the ten additional ROS service names with the platform SDK and independent rosbags serialization."""

import json
import sys

from evidence import SITE, check, digest, guard, names, output
from service_matrix import sample, store_for, to_ros

sys.path.insert(0, str(SITE / "fanuc"))
import fanuc


def test(api, label):
    version = api.version
    ros = api.release["ros"]
    pair = api.services[label]
    fields = {}

    def add(t):
        if t not in api.records or t in fields:
            return
        fields[t] = []
        for key, kind, n, bound in api.records[t]["fields"]:
            add(kind)
            fields[t].append([key, [kind, n if n > 0 else 0] if n else kind])

    for t in pair:
        add(t)

    # Give the ROS 1 secs/nsecs layout distinct names to preserve field names.
    def alias(t):
        if isinstance(t, list):
            return [alias(t[0]), t[1]]
        return (
            t.replace("/srv/", "/msg/")
            .replace("/action/", "/msg/")
            .replace("builtin_interfaces/", "fixture/")
        )

    layouts = {alias(t): [[n, alias(v)] for n, v in vals] for t, vals in fields.items()}
    store = store_for(dict(types=layouts, methods={}), ros)
    route = next(
        (key for key, row in api._routes.items() if row["type"] == label and row["version"] == version), None
    )
    results = []
    for seed in (0, 11):
        values = [sample(layouts[alias(t)], layouts, seed) for t in pair]
        for be in [False, True] if ros == 2 else [False]:
            encoded = []
            for t, val in zip(pair, values):
                q = alias(t)
                obj = to_ros(store, q, val)
                want = bytes(
                    store.serialize_ros1(obj, q)
                    if ros == 1
                    else store.serialize_cdr(obj, q, little_endian=not be)
                )
                raw = api.encode(t, val, big_endian=be)
                check(raw == want, (version, t, len(want), len(raw)))
                check(api.encode(t, api.decode(t, raw), big_endian=be) == want, t)
                encoded.append(want)
            if route and not be:
                calls = []

                def receive(data):
                    check(data == b"\0" + encoded[0], route)
                    calls.append(data)
                    return b"\0" + encoded[1]

                value = api.exchange(route, values[0], receive, token=1, packet_bytes=65536)
                check(len(calls) == 1 and api.encode(pair[1], value) == encoded[1], route)
            results.append(list(map(digest, encoded)))
    return dict(cases=results, route=route)


def run():
    guard()
    sources = json.loads((SITE / "fanuc/catalog.json").read_bytes())["releases"]
    routes = json.loads((SITE / "fanuc/routes.json").read_bytes())
    results = {}
    for label in names("fanuc"):
        results[label] = dict(level="specification", reason="no matched implementation")
        versions = {}
        for version, meta in sources.items():
            if label not in meta["services"]:
                continue
            api = fanuc.Fanuc(version)
            api._routes = routes
            versions[version] = test(api, label)
        if versions:
            results[label] = dict(
                level="exchange" if all(v["route"] for v in versions.values()) else "codec", versions=versions
            )
    output("fanuc", results)


if __name__ == "__main__":
    run()
