"""Compile each classic Kinova adapter and use the exact header declarations as ABI recorders."""

import importlib.util
import json
import os
import subprocess
import sys
import sysconfig
from concurrent.futures import ThreadPoolExecutor

import pybind11
from evidence import ROOT, SITE, SOURCE, check, digest, guard, output

HERE = SITE / "kinova"
TAG = "jaco-v1.2.1@1.2.1"
HEADERS = SOURCE / TAG / "kinova_driver/include/kinova"
BUILD = ROOT / "cpp"
BUILD.mkdir(exist_ok=True)
sys.path.insert(0, str(HERE))
import classic
import classic_build

layers = json.loads((HERE / "classic_api.json").read_bytes())["v1.2.1"]
ASSET = BUILD / "empty-fixture.bin"


def fixture(s, a, i=0):
    if a.get("asset"):
        return bytes.fromhex(digest(ASSET.read_bytes()))

    def one(seed):
        if a.get("enum"):
            return a["values"][0]
        if a["cpp"] in s["structs"]:
            return {n: fixture(s, f, seed + j) for j, (n, f) in enumerate(s["structs"][a["cpp"]])}
        if a["wire"] == "bool":
            return True
        if a["wire"].startswith("float"):
            return seed + 0.125
        return (seed % 7) + 1

    if a.get("array") or a.get("vector"):
        return [one(i + j) for j in range(a.get("array", 6))]
    return one(i)


def module_name(s):
    return "kinova_classic_" + s["source_sha256"][:8] + "_" + s["inputs_sha256"][:8]


def validate_argument(s, a, expr, seed, failure):
    """Reconstruct expected scalar values at the far side of the C++ ABI."""
    if a.get("asset"):
        return f'if(!{expr} || std::strncmp({expr},"/proc/self/fd/",14)) return {failure};'
    checks = ""
    if a.get("vector"):
        checks += f"if({expr}.size()!=6) return {failure};"
    if a.get("array") or a.get("vector"):
        checks += f"for(int element=0;element<{a.get('array', 6)};++element)"
        expr += "[element]"
        seed += "+element"
    elif a.get("pointer"):
        checks += f"if(!{expr}) return {failure};"
        expr = "(*" + expr + ")"
    if a.get("enum"):
        test = f"static_cast<int>({expr})=={a['values'][0]}"
    elif a["cpp"] in s["structs"]:
        test = f"validate_record({expr},{seed})"
    elif a["wire"] == "bool":
        test = expr
    elif a["wire"].startswith("float"):
        test = f"{expr}==({seed})+0.125"
    else:
        test = f"static_cast<long long>({expr})==({seed})%7+1"
    return checks + f"if(!({test}))return {failure};"


def validators(s):
    declarations = []
    functions = []
    for name, fields in s["structs"].items():
        head = f"static bool validate_record(const {name}& record,int seed)"
        declarations.append(head + ";")
        functions.append(head + "{")
        for j, (field, spec) in enumerate(fields):
            functions.append(validate_argument(s, spec, "record." + field, f"seed+{j}", "false"))
        functions.append("return true;}")
    return declarations + functions


def build(layer):
    s = layers[layer]
    src = HEADERS / s["header"]
    lines = src.read_text(encoding="latin-1").splitlines()
    adapter = BUILD / (layer + ".cpp")
    adapter.write_text(classic_build.emit(s, module_name(s), src))
    code = ['#include "' + s["header"] + '"', "#include <cstring>", *validators(s)]
    for i, (name, f) in enumerate(s["functions"].items()):
        line = lines[f["line"] - 1].split(";")[0]
        check(name + "(" in line.replace(" ", ""), name)
        result = str(1100 + i) if f["result"]["cpp"] == "int" else "Packet{}"
        # Two headers omit the parameter name on single int and int& arguments.
        if len(f["arguments"]) == 1 and f["arguments"][0]["name"] == "value0":
            check(line.rstrip().endswith(("(int)", "(int&)")), line)
            line = line.rstrip()[:-1] + " value0)"
        check_inputs = "".join(
            validate_argument(s, a, a["name"], str(j), "{}") for j, a in enumerate(f["arguments"])
        )
        line += "{" + check_inputs
        if result == "Packet{}":
            code.append(line + "Packet p{};p.IdPacket=" + str(1100 + i) + ";return p;}")
        else:
            code.append(line + "return " + result + ";}")
    stub = BUILD / (layer + "-recorder.cpp")
    stub.write_text("\n".join(code))
    for f in (stub, adapter):
        subprocess.run(
            [
                os.environ["CXX"],
                "-std=c++17",
                "-fPIC",
                "-shared",
                "-I" + str(HERE),
                "-I" + str(HEADERS),
                "-I" + sysconfig.get_path("include"),
                "-I" + pybind11.get_include(),
                str(f),
                "-ldl",
                "-o",
                str(f.with_suffix(".so")),
            ],
            check=True,
        )


class Local:
    def __init__(self, layer, s):
        module = importlib.util.spec_from_file_location(module_name(s), BUILD / (layer + ".so"))
        self.module = importlib.util.module_from_spec(module)
        module.loader.exec_module(self.module)
        self.layer = layer
        with (BUILD / (layer + "-recorder.so")).open("rb") as f:
            self.library = self.module.Library(f.fileno())

    def open_classic(self, key, signature, layer, header):
        check(
            layer == self.layer
            and key == self.key
            and signature == self.sha
            and header == self.module.header_sha256,
            key,
        )
        return self

    def open_verified_asset(self, sha):
        check(sha.hex() == digest(ASSET.read_bytes()), "asset mismatch")
        return ASSET.open("rb")

    def authorize(self, key, args, deadline):
        return key == self.key and args == self.expected

    def close(self):
        pass


def run():
    ASSET.write_bytes(b"No firmware. ABI test only.")
    results = {}
    routes = classic.catalog(HERE / "routes.json")
    for layer, s in layers.items():
        site = Local(layer, s)
        for idx, (name, f) in enumerate(s["functions"].items()):
            op = layer + "." + name
            key = site.key = TAG + ":call:/classic/" + layer + "/" + name
            route = routes[key]
            site.sha = route["sha256"]
            end = classic.Endpoint(key, site)
            check(end.name == name and site.library.has_symbol(name), op)
            request = {a["name"]: fixture(s, a, i) for i, a in enumerate(f["arguments"])}
            raw = b"\0" + end.api.encode(route["request"], request)
            site.expected = end.api._unframe(route["request"], raw)
            check(end.api.encode(route["request"], site.expected) == raw[1:], op)
            reply = end.transact(raw, 2**63 - 1)
            check(reply[:1] == b"\0", op)
            result = end.api._unframe(route["response"], reply)
            check(end.api.encode(route["response"], result) == reply[1:], op)
            code = result.pop("return_value")
            if isinstance(code, dict):
                code = code["IdPacket"]
            check(code == 1100 + idx, (op, code))
            expected = {
                a["name"]: site.expected[a["name"]]
                for a in f["arguments"]
                if any(a.get(k) for k in ("array", "pointer", "reference"))
                and not a.get("const")
                and not a.get("asset")
            }
            check(result == expected, (op, "mutable argument mismatch"))
            tail_test = name.endswith(("GetAPIVersion", "OpenRS485_Read"))
            if tail_test:
                changed = end.api._unframe(route["request"], raw)
                if name.endswith("GetAPIVersion"):
                    changed["Response"][-1] += 1
                else:
                    changed["PackagesIn"][-1]["Command"] += 1
                changed_raw = b"\0" + end.api.encode(route["request"], changed)
                site.expected = changed
                rejected = end.transact(changed_raw, 2**63 - 1)
                check(
                    rejected[:1] == b"\0"
                    and end.api._unframe(route["response"], rejected)["return_value"] == 0,
                    op,
                )
            end.close()
            results[op] = dict(
                level="abi",
                source=s["header"] + ":" + str(f["line"]),
                request=digest(raw),
                response=digest(reply),
                target=name,
                checked_arguments=len(f["arguments"]),
                tail_control=tail_test,
                observation=digest(str(code).encode()),
            )
    output("kinova", results)


if __name__ == "__main__":
    guard()
    if "--reuse" not in sys.argv:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(build, layers))
    run()
