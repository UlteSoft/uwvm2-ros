"""Verify released Kortex clients, SDK endpoints and notification parsers on an in-process peer."""

import argparse
from concurrent.futures import Future
from functools import lru_cache
from hashlib import sha256
from importlib import metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import verify_output
from run_scene_vm import verify_gate, sha


def require(ok, context):
    if not ok:
        raise ValueError(context)


def reject(error, fn, *args):
    try:
        fn(*args)
    except error:
        return
    raise AssertionError((fn, error))


def samples(row):
    @lru_cache(None)
    def sample(name, depth=0):
        fields = {}
        used = set()
        for key, _, kind, label, target, group, _ in row["messages"][name]:
            if group is not None and group in used:
                continue
            if kind == 11:
                if depth >= 2:
                    continue
                value = sample(target, depth + 1)
            elif kind == 14:
                value = next((v for v in row["enums"].get(target, {}).values() if v), 0)
            else:
                value = {1: 1.25, 2: 1.25, 8: True, 9: "kinova", 12: b"\x12\x34"}.get(kind, 1)
            fields[key] = [value] if label == 3 else value
            used.add(group)
        return fields

    return sample


class Peer:
    """Only the router transport is local. Client methods run unmodified from the wheel."""

    def __init__(self):
        self._transport = SimpleNamespace(_isNamespaceSupported=lambda: True)
        self.calls = 0
        self.closing = False
        self.error = False
        self.callbacks = {}

    def registerNotificationCallback(self, service, callback):
        self.callbacks[service] = callback

    def _registerNotificationCallback(self, method, namespace, callback):
        self.callback = callback

    def _unregisterNotificationCallback(self, identifier, namespace):
        pass

    def _isAlive(self, service, namespace, timeout):
        return timeout > 0

    def send(self, payload, version, uid, device, options):
        return self._send(payload, version, uid, device, None, options)

    def _send(self, payload, version, uid, device, namespace, options):
        require(device == 17 and 0 < options.timeout_ms <= 5000, (device, options.timeout_ms))
        future = Future()
        if self.closing:
            future.set_result(SimpleNamespace(payload=b""))
            return future
        require((getattr(uid, "value", uid), version) == (self.uid, self.version), (uid, version))
        require((payload or b"") == self.request, uid)
        self.calls += 1
        if self.error:
            future.set_exception(TimeoutError("offline transport"))
        else:
            future.set_result(SimpleNamespace(payload=self.response))
        return future


class OfflineSite:
    def __init__(self, clients):
        self.clients = clients
        self.router = Peer()
        self.device_id = 17
        self.namespace = None
        self.allow = False

    def open_session(self, key, digest):
        require((key, digest) == self.expected, key)
        return self

    def notification_callback(self, key, kind):
        return lambda msg: None

    def owns_notification(self, service, device, identifier):
        return device == self.device_id and identifier == 1

    def authorize(self, key, deadline):
        return self.allow and key == self.expected[0] and deadline > time.monotonic_ns()

    def close(self):
        pass


def until():
    return time.monotonic_ns() + 5_000_000_000


def exercise(api, ep, peer, site, sample):
    key = ep.key
    reject(TimeoutError, ep.transact, b"", 0)
    if ep.mode == "alive":
        require(api._unframe(ep.route["response"], ep.transact(b"\0", until())) == {"alive": True}, key)
        return {"mode": ep.mode, "route": key}
    spec = ep.spec
    peer.uid = spec["uid"]
    peer.version = ep.client.serviceVersion
    peer.request = api.encode("kortex/proto/" + spec["request"], sample(spec["request"]) if spec["parameter"] else {})
    peer.response = api.encode("kortex/proto/" + spec["response"], sample(spec["response"]) if spec["has_return"] else {})
    previous = peer.calls
    if ep.mode == "event":
        # Deliver the event after the real subscription has installed its parser.
        peer.request = b""
        subscribe = getattr(ep.client, ep.method)
        notice = api.encode("kortex/proto/" + spec["notification"], sample(spec["notification"]))

        def deliver(*args, **kwargs):
            handle = subscribe(*args, **kwargs)
            if hasattr(ep.client, "notificationHandler"):
                ep.client.notificationHandler.call(handle.identifier, notice)
            else:
                peer.callback(notice)
            return handle

        setattr(ep.client, ep.method, deliver)
        try:
            require(ep.transact(b"", until()) == b"\0" + notice, key)
        finally:
            setattr(ep.client, ep.method, subscribe)
        require(peer.calls == previous + 1, key)
    else:
        payload = b"\0" + peer.request
        site.allow = False
        reject(PermissionError, ep.transact, payload, until())
        site.allow = True
        require(peer.calls == previous, key)
        peer.error = True
        try:
            reject(TimeoutError, ep.transact, payload, until())
        finally:
            peer.error = False
        require(peer.calls == previous + 1, key)
        require(ep.transact(payload, until()) == b"\0" + peer.response, key)
        require(peer.calls == previous + 2, key)
    result = dict(mode=ep.mode, route=key, uid=peer.uid, service_version=peer.version,
                  method=ep.service + "/" + ep.method, calls=peer.calls - previous,
                  request_sha256=sha256(peer.request).hexdigest(), response_sha256=sha256(peer.response).hexdigest())
    if ep.mode == "event":
        result["notification_sha256"] = sha256(notice).hexdigest()
    return result


def verify_release(args, version, contract):
    configure = args.sdk / "platform/kinova"
    row = contract[version]
    wheel, = (args.wheels / version).glob("*.whl")
    require(sha(wheel) == row["wheel"]["sha256"], wheel)
    protobuf = "5.27.2" if version == "3.4.0" else "3.20.0"
    sys.path[:0] = [str(configure), str(wheel), str(args.deps / protobuf)]
    require(metadata.version("protobuf") == protobuf, protobuf)
    from kinova import Kinova
    from native import Endpoint, ServiceClients

    profile = "kortex@" + version
    api = Kinova(profile)
    sample = samples(row)
    site = OfflineSite(ServiceClients())
    peer = site.router
    results = []
    for key, route in api._routes.items():
        if route["version"] != profile:
            continue
        require(route["native"]["wheel_sha256"] == row["wheel"]["sha256"], key)
        site.expected = key, route["sha256"]
        site.allow = True
        peer.closing = False
        ep = Endpoint(key, site)
        try:
            require(str(wheel) + "/" in sys.modules[type(ep.client).__module__].__file__, key)
            results.append(exercise(api, ep, peer, site, sample))
        finally:
            peer.closing = True
            ep.close()
    invoked = [r["method"] for r in results if r["mode"] == "invoke"]
    require(len(invoked) == len(set(invoked)) and set(invoked) == row["methods"].keys(), version)
    print(version, len(invoked), "methods", len(results), "routes", flush=True)
    return dict(version=version, wheel=sha(wheel), protobuf=protobuf, routes=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sdk", "wheels", "deps", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--release")
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output.resolve())
    contract = json.loads((args.sdk / "platform/kinova/native_api.json").read_bytes())
    args.output.mkdir(parents=True, exist_ok=True)
    if args.release:
        result = verify_release(args, args.release, contract)
        (args.output / (args.release + ".json")).write_text(json.dumps(result, sort_keys=True) + "\n")
    else:
        for version in contract:
            subprocess.run([sys.executable, "-B", __file__, *sys.argv[1:], "--release", version],
                           env=dict(os.environ, PYTHONNOUSERSITE="1", PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION="python"),
                           check=True, timeout=240)


if __name__ == "__main__":
    main()
