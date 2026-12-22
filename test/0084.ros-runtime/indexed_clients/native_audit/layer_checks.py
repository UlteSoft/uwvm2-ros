"""Exercise retained DSO handles, pre-invocation expiry and the typed call path."""

import ctypes as C
import gc
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

from evidence import ROOT, check, guard
from kinova_pair import VENDOR, Site, k


def rotation():
    # The independent references deliberately keep earlier objects resident
    # while the Python leases release and reacquire descriptor numbers.
    keys = list(k.layers)
    probes = ["Ethernet_Communication_SendPacket", "Ethernet_GetAPIVersion", "SendPacket", "GetAPIVersion"]
    retained = []
    trace = []
    expected = len(os.listdir("/proc/self/fd"))
    for group in (keys, keys[::-1], keys, keys[::-1]):
        for layer in group:
            site = Site(layer, k.layers[layer])
            if len(retained) < 4:
                retained.append(C.CDLL(str(VENDOR / (layer + ".so"))))
            found = [n for n in probes if site.library.has_symbol(n)]
            check(found == [probes[keys.index(layer)]], (layer, found))
            trace.append([layer, *found])
            del site
            gc.collect()
            check(len(os.listdir("/proc/self/fd")) == expected, layer)
    return trace


def expiry():
    events = []
    results = {}

    def invoke(*args):
        events.append("call")
        return {"return_value": 1, "Response": [1, 2, 3]}

    for available in (True, False):
        lease = SimpleNamespace(
            library=SimpleNamespace(has_symbol=lambda n: available),
            module=SimpleNamespace(invoke=invoke),
            header_adapter=lambda *a: invoke,
            authorize=lambda *a: True,
        )
        ep = k.classic.Endpoint.__new__(k.classic.Endpoint)
        ep.lease = lease
        ep.request = lambda data: {}
        ep.api = SimpleNamespace(encode=lambda key, value: b"sample")
        ep._assets = ()
        ep.route = {"sha256": "ab", "response": "typed"}
        ep.name = "GetAPIVersion"
        ep.key = "test"
        for cutoff in ("initial", "before", "after", "valid"):
            times = dict(initial=[10], before=[8, 10], after=[8, 9, 10], valid=[7, 8, 9])
            events.clear()
            with patch.object(k.classic.time, "monotonic_ns", side_effect=times[cutoff]):
                try:
                    check(ep.transact(b"", 10) == b"\0sample", "control result")
                    code = "ok"
                except (TimeoutError, PermissionError) as exc:
                    code = type(exc).__name__
            check(
                code
                == dict(initial="PermissionError", before="TimeoutError", after="TimeoutError", valid="ok")[
                    cutoff
                ],
                cutoff,
            )
            check(len(events) == int(cutoff in ("valid", "after")), cutoff)
            results[("native" if available else "adapter") + "-" + cutoff] = [code, len(events)]
    return results


if __name__ == "__main__":
    guard()
    out = dict(rotation=rotation(), expiry=expiry())
    (ROOT / "layer-checks.json").write_text(json.dumps(out, sort_keys=True) + "\n")
    print("library switches", len(out["rotation"]), "deadline controls", len(out["expiry"]))
