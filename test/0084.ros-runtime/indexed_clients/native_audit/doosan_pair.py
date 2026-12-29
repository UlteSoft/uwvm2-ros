"""Compare direct calls linked from the pinned DRFL archive with SDK wire calls."""

import ctypes as C
import json
import os
import subprocess
import sys
from collections import Counter

import drfl_run as d
from evidence import ROOT, check, digest, guard
from sandbox_pairs import task
from vendor_packages import VENDOR

ENTRIES = {k: m for k, m in d.methods.items() if k.startswith("c/")}
IDS = {name: j for j, name in enumerate(ENTRIES)}
LOCAL = {"_OpenConnection", "_open_connection", "_connect_rt_control"}
CREATES = {"tcp": "_CreateRobotControl", "udp": "_create_robot_control_udp"}
DESTROYS = {"tcp": "_DestroyRobotControl", "udp": "_destroy_robot_control_udp"}
HEADER = """
#include <string>
#include <cstring>
#include <cstdint>
#include "DRFLEx.h"
using namespace DRAFramework;
using rotm=float (*)[3];
"""


def native(key, m):
    # Reuse only the typed fixture arguments from the existing header test.
    # Link the vendor archive directly, outside drfl_worker.cpp.
    index = IDS[key]
    direct = d.direct(key, m, index).splitlines()
    call = direct[-2][:-1].replace("_MultiJog(", "_multi_jog(").replace("&tcp", "h").replace("&udp", "h")
    body = direct[1:-2]
    if m["name"] in LOCAL:
        body = [s.replace('"offline1"', '"127.0.0.1"') for s in body]
    family = "udp" if m["name"] in d.meta["udp_methods"] or m["name"] == CREATES["udp"] else "tcp"
    if any(a["kind"] == "handle" for a in m["params"]):
        body.append(f"auto h={CREATES[family]}(); if(!h)return -2;")
    kind = m["return"]["kind"]
    if kind == "void":
        body.append(call + ";")
    else:
        body.append("auto result=" + call + ";")
    body.append("int n=0;")
    if kind == "create":
        body.append("if(!result)return -2;out[0]=1;n=1;" + DESTROYS[family] + "(result);")
    elif kind == "scalar":
        body.append("n=sizeof(result);std::memcpy(out,&result,n);")
    elif kind in ("text", "record", "matrix"):
        size = {"text": "strnlen(result,65537)", "record": "sizeof(*result)", "matrix": "9*sizeof(float)"}[
            kind
        ]
        body.append(f"if(result){{n={size}; if(n>65536)return -2; std::memcpy(out,result,n);}}else n=-1;")
    for i, p in enumerate(m["params"]):
        if p["kind"] == "out":
            body.append(f"std::memcpy(out+n,&v{i},sizeof(v{i}));n+=sizeof(v{i});")
    if any(a["kind"] == "handle" for a in m["params"]) and m["name"] != DESTROYS[family]:
        body.append(DESTROYS[family] + "(h);")
    return f'extern "C" int direct_{index}(unsigned char *out){{' + "\n".join(body) + "return n;}"


def build():
    source = ROOT / "cpp/direct.cpp"
    source.write_text(HEADER + "\n".join(native(k, m) for k, m in ENTRIES.items()))
    for unit, name in ((source, "direct"), (d.HERE / "drfl_worker.cpp", "worker")):
        subprocess.run(
            [
                os.environ["CXX"],
                "-std=c++17",
                "-fPIC",
                "-shared",
                "-DDRCF_VERSION=3",
                "-Wno-deprecated-declarations",
                "-I" + str(d.INCLUDE),
                unit,
                "-Wl,--no-undefined",
                "-Wl,-rpath,$ORIGIN",
                VENDOR / "libDRFL.a",
                VENDOR / "libPocoNet.so.112",
                VENDOR / "libPocoFoundation.so.112",
                "-o",
                VENDOR / (name + ".so"),
            ],
            check=True,
        )


def response(api, key):
    return api._routes[d.TAG + ":call:/drfl/" + key]


def run(selection=None):
    guard()
    library = VENDOR / "worker.so"
    worker = d.sdk.Library(
        dict(profile=d.TAG, library=library, library_sha256=d.digest(library.read_bytes()), routes={})
    )
    api = worker.api
    linked = C.CDLL(str(VENDOR / "direct.so"))

    def perform(key, side):
        m = ENTRIES[key]
        kind = m["return"]["kind"]
        family = worker.family(m)
        raw = b""
        if side == "native":
            buf = C.create_string_buffer(65536)
            fn = getattr(linked, "direct_" + str(IDS[key]))
            fn.argtypes = [C.c_void_p]
            fn.restype = C.c_int
            n = fn(buf)
            check(-1 <= n <= len(buf), n)
            data = buf.raw[: max(n, 0)]
        else:
            route = response(api, key)
            req = d.sdk.zero(api, route["request"])
            for i, p in enumerate(m["params"]):
                if p["kind"] not in ("handle", "out") and ("/" not in p["wire"] or p["kind"] == "array"):
                    req[p["wire_name"]] = (
                        "127.0.0.1" if p["kind"] == "string" and m["name"] in LOCAL else d.sample(p, i)
                    )
            if "handle" in req:
                req["handle"] = worker.call("c/" + CREATES[family], {})["result"]
            raw = api.encode(route["request"], api.native_request(key, **req))
            original = worker.call(key, api.decode(route["request"], raw))
            payload = api.encode(route["response"], original)
            out = api.decode(route["response"], payload)
            check(api.encode(route["response"], out) == payload, key)
            if kind == "create":
                d.release(worker, family, out["result"])
                out["result"] = 1
            elif "handle" in req and m["name"] != DESTROYS[family]:
                d.release(worker, family, req["handle"])
            check(not worker.handles, key)
            if "handle" in req:
                req["handle"] = 1
            raw = api.encode(route["request"], req)
            payload = api.encode(route["response"], out)
            data = b""
            if kind == "create":
                data = b"\1"
            elif kind == "text":
                data = out["result"].encode()
            elif kind == "matrix":
                data = b"".join(worker.pack("float32", v) for v in out["result"]) if out["valid"] else b""
            elif kind in ("scalar", "record") and out.get("valid", True):
                data = worker.pack(m["return"]["wire"], out["result"])
            for a in m["params"]:
                if a["kind"] == "out":
                    data += worker.pack(a["wire"], out[a["wire_name"]])
            n = len(data) if out.get("valid", True) else -1
        obj = dict(size=n, sha=digest(data))
        if len(data) <= 12:
            obj["hex"] = data.hex()
        if side != "native":
            obj.update(request=digest(raw), response=digest(payload))
        return obj

    keys = selection or ENTRIES
    results = task("doosan", keys, perform, 16, 8)
    for name, pair in results.items():
        pair["kind"] = ENTRIES[name]["return"]["kind"]
        pair["target"] = "_multi_jog" if name == "c/_MultiJog" else ENTRIES[name]["name"]
    (ROOT / ("sample-doosan.json" if selection else "doosan.json")).write_text(
        json.dumps(results, sort_keys=True) + "\n"
    )
    print(
        len(results),
        Counter((r["native"].get("error", "ok"), r["wrapped"].get("error", "ok")) for r in results.values()),
    )


if __name__ == "__main__":
    guard()
    if "--reuse" not in sys.argv:
        build()
    run([k for k in sys.argv if k.startswith("c/")])
