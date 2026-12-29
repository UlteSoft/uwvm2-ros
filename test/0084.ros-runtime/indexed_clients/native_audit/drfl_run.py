"""DRFL header-inlined execution vs the real site adapter with terminal C recorders."""

import ctypes as C
import json
import math
import os
import subprocess
import sys

from evidence import ROOT, SITE, SOURCE, check, digest, guard, names, output

TAG = "drfl-v3@1.33.5"
HERE = SITE / "doosan"
INCLUDE = SOURCE / TAG / "include"
BUILD = ROOT / "cpp"
BUILD.mkdir(exist_ok=True)
sys.path.insert(0, str(HERE))
import drfl_native as sdk

meta = json.loads((HERE / "drfl_api.json").read_bytes())[TAG]
methods = meta["methods"]
domains = sdk.enum_domains(meta)

PROLOGUE = r"""
#include <string>
#include <type_traits>
#include <sstream>
#include "DRFLEx.h"
using namespace DRAFramework;
using rotm = float (*)[3];
static std::string logline;
static int tcp,udp;
extern "C" const char* read_calls(){return logline.c_str();}
extern "C" void clear_calls(){logline.clear();}
template<class T> void arg(T v){
    logline += "|";
    if constexpr (std::is_enum_v<T> || std::is_integral_v<T>) logline+=std::to_string((long long)v);
    else if constexpr (std::is_floating_point_v<T>) logline+=std::to_string(v);
    else if constexpr(std::is_same_v<T, std::string>) logline+=v;
    else if constexpr(std::is_same_v<T,void*>) logline+=v==&tcp?"TCP":v==&udp?"UDP":"other";
    else if constexpr(std::is_pointer_v<T>) logline+=v?"pointer":"null";
    else logline+="record";
}
namespace DRAFramework {
"""


def named(t, name):
    if "(*)" in t:
        return t.replace("(*)", "(*" + name + ")")
    return t + " " + name


def recorder(m):
    ret = m["return_cpp"]
    decl = ",".join(named(p["cpp"], "x" + str(i)) for i, p in enumerate(m["params"]))
    code = [f'{ret} {m["name"]}({decl}){{logline+="{m["name"]}";']
    for i, p in enumerate(m["params"]):
        v = "x" + str(i)
        if p["kind"] == "string":
            code.append(f"arg(std::string({v}));")
        elif p["kind"] == "array":
            dims = p["dims"]
            check(1 <= len(dims) <= 2, p)
            code.append(f"for(int a=0; a<{dims[0]}; ++a){{")
            if p["cpp"] == "MOVE_POSB *":
                code.append(f"for(auto &row:{v}[a]._fTargetPos) for(float elem:row) arg(elem);")
                code.append(f"arg({v}[a]._iBlendType);arg({v}[a]._fBlendRad);")
            elif len(dims) == 1:
                code.append(f"arg({v}[a]);")
            else:
                code.append(f"for(int b=0;b<{dims[1]};++b) arg({v}[a][b]);")
            code.append("}")
        elif p["kind"] in ("span", "serial"):
            # The fixture passes nSize=1 and iSize=1. Inspect only the requested payload.
            code.append(f"arg({v}[0]);")
        else:
            code.append("arg(" + v + ");")
    code.append('logline+=";";')
    kind = m["return"]["kind"]
    if kind == "create":
        code.append("return &" + ("udp" if "udp" in m["name"] else "tcp") + ";")
    elif kind == "text":
        code.append('return "offline";')
    elif kind in ("matrix", "record"):
        code.append("return nullptr;")
    elif kind == "scalar":
        code.append(
            "return static_cast<" + ret + ">(" + str(min(domains[ret]) if ret in domains else 1) + ");"
        )
    return "\n".join(code + ["}"])


def sample(p, i):
    kind, t = p["kind"], p["cpp"].removeprefix("const ")
    if kind == "array":
        if t == "MOVE_POSB *":
            return [
                dict(fTargetPos=[k * 12 + j + 0.25 for j in range(12)], iBlendType=k % 2, fBlendRad=k + 0.5)
                for k in range(p["dims"][0])
            ]
        return [
            (j + i) % 2 if p["base"] == "uint8" else i + j / 16 + 0.25 for j in range(math.prod(p["dims"]))
        ]
    if kind == "span":
        return [3, 1, 2, 4]
    if kind == "serial":
        return [8]
    if kind == "callback":
        return False
    if kind == "string":
        return "offline" + str(i)
    if t in domains:
        return min(domains[t], key=lambda x: (abs(x), x))
    if p["wire_name"] in ("nSize", "nCnt", "nPosCount", "iSize"):
        return 1
    if t == "bool":
        return True
    if t in ("float", "double"):
        return i + 0.25
    return i + 1


def direct(key, m, j):
    code = [f'extern "C" void direct_{j}(){{']
    args = []
    if m["kind"] in ("cpp", "destroy"):
        code.append("auto self=new CDRFLEx;clear_calls();")
    if m["kind"] == "create":
        code.append("auto self=new CDRFLEx;")
    if m["kind"] in ("c", "cpp"):
        for i, p in enumerate(m["params"]):
            t = p["cpp"]
            v = "v" + str(i)
            kind = p["kind"]
            if kind == "handle":
                args.append("&udp" if m["name"] in meta["udp_methods"] else "&tcp")
            elif kind == "callback":
                args.append("nullptr")
            elif kind == "out":
                base = {"LPSYSTEM_VERSION": "SYSTEM_VERSION", "LPROBOT_LINK_INFO": "ROBOT_LINK_INFO"}.get(
                    t, t.rstrip(" &*")
                )
                code.append(f"{base} {v}{{}};")
                args.append(v if "&" in t else "&" + v)
            elif kind == "string":
                code.append(f'char {v}[]="{sample(p, i)}";')
                args.append(v)
            elif kind in ("span", "array", "serial"):
                base = t.split(" ")[0]
                extent = "".join(f"[{n}]" for n in p.get("dims", [4]))
                if t == "MOVE_POSB *":
                    code.append(f"MOVE_POSB {v}{extent}{{}};")
                    code.append(f"for(int k=0;k<{p['dims'][0]};++k){{")
                    code.append(
                        f"for(int x=0;x<2;++x) for(int y=0;y<6;++y) {v}[k]._fTargetPos[x][y]=k*12+x*6+y+0.25f;"
                    )
                    code.append(f"{v}[k]._iBlendType=k%2;{v}[k]._fBlendRad=k+0.5f;}}")
                    args.append(v)
                    continue
                initial = ",".join(str(x) + ("f" if isinstance(x, float) else "") for x in sample(p, i))
                if t.startswith("unsigned char"):
                    base = "unsigned char"
                code.append(base + " " + v + extent + "{" + initial + "};")
                args.append(v)
            elif "/" in p["wire"]:
                code.append(f"{t} {v}{{}};")
                args.append(v)
            else:
                args.append(f"static_cast<{t}>({str(sample(p, i)).lower()})")
        call = "self->" if m["kind"] == "cpp" else ""
        code.append(call + m["name"] + "(" + ",".join(args) + ");")
    if m["kind"] == "destroy":
        code.append("delete self;")
    elif m["kind"] in ("create", "cpp"):
        code.append("auto saved=logline;delete self;logline=saved;")
    return "\n".join(code + ["}"])


def build():
    check(set(names("doosan")) == set(methods), "DRFL coverage")
    source = [PROLOGUE]
    for key, m in methods.items():
        if m["kind"] == "c" and m["name"] != "_MultiJog":
            source.append(recorder(m))
    source.append("}")
    for j, (key, m) in enumerate(methods.items()):
        source.append(direct(key, m, j))
    out = BUILD / "drfl_calls.cpp"
    out.write_text("\n".join(source))
    subprocess.run(
        [
            os.environ["CXX"],
            "-std=c++17",
            "-fPIC",
            "-shared",
            "-Wno-deprecated-declarations",
            "-DDRCF_VERSION=3",
            "-I" + str(INCLUDE),
            str(HERE / "drfl_worker.cpp"),
            str(out),
            "-Wl,--no-undefined",
            "-o",
            str(BUILD / "drfl.so"),
        ],
        check=True,
    )


def release(worker, family, handle):
    key = {
        "tcp": "c/_DestroyRobotControl",
        "udp": "c/_destroy_robot_control_udp",
        "CDRFLEx": "cpp/CDRFLEx/destroy",
    }[family]
    worker.call(key, {"handle": handle})


def run():
    libpath = BUILD / "drfl.so"
    worker = sdk.Library(
        dict(profile=TAG, library=libpath, library_sha256=digest(libpath.read_bytes()), routes={})
    )
    lib = worker.lib
    lib.read_calls.restype = C.c_char_p
    api = worker.api
    handles = {}

    def open_devices():
        for name in ["c/_CreateRobotControl", "c/_create_robot_control_udp", "cpp/CDRFLEx/create"]:
            handles[worker.family(methods[name])] = worker.call(name, {})["result"]

    open_devices()
    results = {}
    for j, (key, m) in enumerate(methods.items()):
        route = api._routes[TAG + ":call:/drfl/" + key]
        req = sdk.zero(api, route["request"])
        for i, p in enumerate(m["params"]):
            if p["kind"] not in ("handle", "out") and ("/" not in p["wire"] or p["kind"] == "array"):
                req[p["wire_name"]] = sample(p, i)
        if "handle" in req:
            req["handle"] = handles[worker.family(m)]
        raw = api.encode(route["request"], api.native_request(key, **req))
        lib.clear_calls()
        getattr(lib, "direct_" + str(j))()
        expected = lib.read_calls()
        check(expected, (key, "no direct call"))
        lib.clear_calls()
        result = worker.call(key, api.decode(route["request"], raw))
        actual = lib.read_calls()
        check(expected == actual, (key, expected, actual))
        changed_inputs = {}
        for p in m["params"]:
            if p["kind"] != "array":
                continue
            other = api.decode(route["request"], raw)
            values = other[p["wire_name"]]
            if p["base"] == "uint8":
                values = list(values)
                values[-1] ^= 1
                other[p["wire_name"]] = values
            elif p["base"] == "float32":
                values[-1] += 0.5
            else:
                values[-1]["fBlendRad"] += 0.5
            updated = api.encode(route["request"], other)
            check(updated != raw, key)
            lib.clear_calls()
            worker.call(key, api.decode(route["request"], updated))
            trace = lib.read_calls()
            check(trace and trace != expected, (key, p["wire_name"], "array tail not observed"))
            changed_inputs[p["wire_name"]] = digest(trace)
        if m["return"]["kind"] == "create":
            release(worker, worker.family(m), result["result"])
            result["result"] = 1
        elif m["return"]["kind"] == "text":
            check(result["result"] == "offline", key)
        elif m["return"]["kind"] in ("record", "matrix"):
            check(not result["valid"], key)
        elif m["return"]["kind"] == "scalar":
            check(result["result"] == (min(domains.get(m["return_cpp"], {1}))), (key, result))
        response = api.encode(route["response"], result)
        check(api.encode(route["response"], api.decode(route["response"], response)) == response, key)
        if "handle" in req:
            req["handle"] = 1
        results[key] = dict(
            level="inline" if m["kind"] != "c" else "abi",
            source="DRFLEx.h:" + str(m.get("line", "")),
            changed_inputs=changed_inputs,
            array_elements=sum(math.prod(p["dims"]) for p in m["params"] if p["kind"] == "array"),
            target=actual.decode().split("|")[0].split(";")[0],
            observation=digest(expected),
            request=digest(api.encode(route["request"], req)),
            response=digest(response),
        )
        if m["kind"] == "destroy" or m["name"] in ("_DestroyRobotControl", "_destroy_robot_control_udp"):
            handles[worker.family(m)] = worker.call(
                {
                    "tcp": "c/_CreateRobotControl",
                    "udp": "c/_create_robot_control_udp",
                    "CDRFLEx": "cpp/CDRFLEx/create",
                }[worker.family(m)],
                {},
            )["result"]
    for family, handle in handles.items():
        release(worker, family, handle)
    check(not worker.handles, "unreleased DRFL test handles")
    output("doosan", results)


if __name__ == "__main__":
    guard()
    if "--reuse" not in sys.argv:
        build()
    run()
