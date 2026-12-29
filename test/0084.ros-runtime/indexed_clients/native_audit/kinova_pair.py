"""Real JACO ELF exports vs the commissioned Kinova Endpoint, without any device."""

import ctypes as C
import importlib.util
import json
import os
import subprocess
import sys
import sysconfig
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import kinova_run as k
import pybind11
from evidence import ROOT, check, digest, guard
from sandbox_pairs import task
from vendor_packages import VENDOR


class Net(C.Structure):
    _fields_ = [
        ("localIpAddress", C.c_ulong),
        ("subnetMask", C.c_ulong),
        ("robotIpAddress", C.c_ulong),
        ("localCmdport", C.c_ushort),
        ("localBcastPort", C.c_ushort),
        ("robotPort", C.c_ushort),
        ("rxTimeOutInMs", C.c_ulong),
    ]


SKIP = set(json.loads((Path(__file__).with_name("usb_requires_device.json")).read_bytes()))


def initialize(layer, name):
    # No route outside the network namespace. The local ports are assigned
    # independently by the kernel in each child. No controller is started.
    if (
        layer not in ("ethcomm", "ethcommand")
        or "InitEthernetAPI" in name
        or "InitCommunicationEthernet" in name
        or name.endswith("InitAPI")
    ):
        return None
    lib = C.CDLL(str(VENDOR / (layer + ".so")))
    cfg = Net(16777343, 255, 16777343, 0, 0, 55000, 10)
    fn = (
        lib.Ethernet_InitEthernetAPI
        if layer == "ethcommand"
        else lib.Ethernet_Communication_InitCommunicationEthernet
    )
    status = fn(C.byref(cfg))
    check(status == 1, ("offline ethernet setup", status))
    return status


HEADER = r"""
#include <cstring>
#include <vector>
#include <cstdint>
#include <type_traits>
static std::vector<unsigned char> bytes;
template<class T> static void put(const T &v){
    if constexpr(std::is_enum_v<T>){put(static_cast<int32_t>(v));}
    else {
        static_assert(std::is_arithmetic_v<T>);
        auto p=reinterpret_cast<const unsigned char*>(&v);
        bytes.insert(bytes.end(),p,p+sizeof(T));
    }
}
"""


def fields(s, a, expr, index):
    before, after = [], []
    if a.get("vector") or a.get("array"):
        if a.get("vector"):
            before.append(f"{expr}.resize(6);")
            after.append(f"put(static_cast<uint32_t>({expr}.size()));")
        before.append(f"for(size_t i=0;i<std::size({expr});++i){{")
        after.append(f"for(size_t i=0;i<std::size({expr});++i){{")
        expr += "[i]"
        index += "+i"
    t = a["cpp"]
    if t in s["structs"]:
        before.append(f"setup({expr},{index});")
        after.append(f"emit({expr});")
    else:
        if a.get("enum"):
            value = str(a["values"][0])
        elif a["wire"] == "bool":
            value = "true"
        elif a["wire"].startswith("float"):
            value = f"({index})+0.125"
        else:
            value = f"({index})%7+1"
        before.append(f"{expr}=static_cast<{t}>({value});")
        after.append(f"put({expr});")
    if a.get("vector") or a.get("array"):
        before.append("}")
        after.append("}")
    return before, after


def build_record(s):
    declarations, bodies = [], []
    for rec, members in s["structs"].items():
        h1 = f"static void setup({rec}& x,int off)"
        h2 = f"static void emit(const {rec}& x)"
        declarations.extend([h1 + ";", h2 + ";"])
        before, after = [], []
        for i, (name, a) in enumerate(members):
            setval, getval = fields(s, a, "x." + name, "off+" + str(i))
            before.extend(setval)
            after.extend(getval)
        bodies.extend([h1 + "{", *before, "}", h2 + "{", *after, "}"])
    return declarations + bodies


def one(s, j, name, fn):
    before, after, args = [], [], []
    for index, a in enumerate(fn["arguments"]):
        v = "x" + str(index)
        t = a["cpp"]
        if a.get("vector"):
            t = "std::vector<" + t + ">"
        before.append(t + " " + v + (f"[{a['array']}]" if a.get("array") else "") + "{};")
        setval, getval = fields(s, a, v, str(index))
        before.extend(setval)
        if (a.get("array") or a.get("pointer") or a.get("reference")) and not a.get("const"):
            after.extend(getval)
        if a.get("pointer") and a.get("vector"):
            v += ".data()"
        elif a.get("pointer") and not a.get("array"):
            v = "&" + v
        args.append(v)
    result = "emit" if fn["result"]["cpp"] in s["structs"] else "put"
    return [
        f'extern "C" size_t call_{j}(void *out,size_t cap){{',
        "bytes.clear();",
        *before,
        f"{result}(::{name}(" + ",".join(args) + "));",
        *after,
        "if(bytes.size()<=cap)std::memcpy(out,bytes.data(),bytes.size());return bytes.size();}",
    ]


def build(layer):
    s = k.layers[layer]
    src = k.HEADERS / s["header"]
    bridge = ROOT / "cpp" / (layer + ".cpp")
    bridge.write_text(k.classic_build.emit(s, k.module_name(s), src))
    # Do not load plugins while building in parallel. Restrict the reference
    # to symbols defined by the exact layer in the vendor archive.
    lib = VENDOR / (layer + ".so")
    public = {
        r.split()[-1]
        for r in subprocess.check_output(["nm", "-D", "--defined-only", lib], text=True).splitlines()
        if r.strip()
    }
    code = ['#include "' + s["header"] + '"', HEADER, *build_record(s)]
    for j, (name, fn) in enumerate(s["functions"].items()):
        if name in public and not any(a.get("asset") for a in fn["arguments"]):
            code.extend(one(s, j, name, fn))
    control = ROOT / "cpp" / ("direct-" + layer + ".cpp")
    control.write_text("\n".join(code))
    for f in (control, bridge):
        cmd = [
            os.environ["CXX"],
            "-std=c++17",
            "-fPIC",
            "-shared",
            "-I" + str(k.HERE),
            "-I" + str(k.HEADERS),
            "-I" + sysconfig.get_path("include"),
            "-I" + pybind11.get_include(),
            str(f),
            "-ldl",
            "-o",
            str(f.with_suffix(".so")),
        ]
        if f == control:
            cmd.extend(["-Wl,--no-undefined", str(lib)])
        subprocess.run(cmd, check=True)


class Site(k.Local):
    def __init__(self, layer, s):
        module = importlib.util.spec_from_file_location(k.module_name(s), ROOT / "cpp" / (layer + ".so"))
        self.module = importlib.util.module_from_spec(module)
        module.loader.exec_module(self.module)
        self.layer = layer
        with (VENDOR / (layer + ".so")).open("rb") as f:
            self.library = self.module.Library(f.fileno())

    def header_adapter(self, *args):
        return None


def run(selection):
    k.ASSET.write_bytes(b"No firmware. ABI test only.")
    records = {}
    routes = k.classic.catalog(k.HERE / "routes.json")
    for layer, s in k.layers.items():
        site = Site(layer, s)
        native = C.CDLL(str(ROOT / "cpp" / ("direct-" + layer + ".so")))
        ids = {name: j for j, name in enumerate(s["functions"])}
        cases = []
        for name, fn in s["functions"].items():
            key = layer + "." + name
            if selection and key not in selection:
                continue
            if any(a.get("asset") for a in fn["arguments"]):
                records[key] = dict(excluded="firmware")
            elif key in SKIP:
                records[key] = dict(excluded="requires device")
            elif not site.library.has_symbol(name):
                records[key] = dict(excluded="missing")
            else:
                check(hasattr(native, "call_" + str(ids[name])), name)
                cases.append(name)

        def perform(name, side):
            route_key = site.key = k.TAG + ":call:/classic/" + layer + "/" + name
            route = routes[route_key]
            site.sha = route["sha256"]
            fn = s["functions"][name]
            setup = initialize(layer, name)
            if side == "native":
                func = getattr(native, "call_" + str(ids[name]))
                buf = C.create_string_buffer(1 << 20)
                func.argtypes = [C.c_void_p, C.c_size_t]
                func.restype = C.c_size_t
                n = func(buf, len(buf))
                check(0 < n <= len(buf), n)
                data = buf.raw[:n]
            else:
                ep = k.classic.Endpoint(route_key, site)
                request = {a["name"]: k.fixture(s, a, i) for i, a in enumerate(fn["arguments"])}
                raw = b"\0" + ep.api.encode(route["request"], request)
                site.expected = ep.api._unframe(route["request"], raw)
                reply = ep.transact(raw, 2**63 - 1)
                result = ep.api._unframe(route["response"], reply)
                data = reply[1:]
                check(ep.api.encode(route["response"], result) == data, name)
                ep.close()
            rec = dict(setup=setup, size=len(data), sha=digest(data))
            if fn["result"]["cpp"] == "int":
                rec["code"] = int.from_bytes(data[:4], "little", signed=True)
            if side != "native":
                rec.update(request=digest(raw), response=digest(reply))
            return rec

        results = task(layer, cases, perform, 8)
        for name, pair in results.items():
            records[layer + "." + name] = pair
        print(
            layer,
            len(results),
            Counter(
                (r["native"].get("error", "ok"), r["wrapped"].get("error", "ok")) for r in results.values()
            ),
            flush=True,
        )
    (ROOT / ("sample-kinova.json" if selection else "kinova.json")).write_text(
        json.dumps(records, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    guard()
    if "--reuse" not in sys.argv:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(build, k.layers))
    run([k for k in sys.argv if "." in k and not k.endswith(".py")])
