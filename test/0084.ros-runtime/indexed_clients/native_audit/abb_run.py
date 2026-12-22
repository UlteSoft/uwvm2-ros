"""Resolve real C++ public declarations independently from the legacy name extractor."""

import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import clang.cindex as cx
from evidence import ROOT, SDK, check, digest, guard, names, output

cx.Config.set_library_file("/usr/lib/llvm-19/lib/libclang-19.so.1")
K = cx.CursorKind
base = SDK / "src/platform/abb/upstream"
roots = [base / k / "include" for k in ["abb_libegm", "abb_librws", "abb_egm_rws_managers"]]
index = cx.Index.create()


def inspect():
    guard()
    libheaders = sorted(p for r in roots for p in r.rglob("*.h"))
    probe = ROOT / "cpp/abb/headers.cpp"
    probe.write_text("".join('#include "' + str(h) + '"\n' for h in libheaders))
    args = [
        "-std=c++17",
        "-resource-dir="
        + subprocess.check_output([os.environ["CXX"], "-print-resource-dir"], text=True).strip(),
        "-I" + str(ROOT / "tools/usr/include"),
        "-I" + str(probe.parent),
        *["-I" + str(r) for r in roots],
    ]
    tu = index.parse(str(probe), args=args, options=cx.TranslationUnit.PARSE_SKIP_FUNCTION_BODIES)
    errors = [str(d) for d in tu.diagnostics if d.severity >= 3]
    check(not errors, errors[:5])
    found = defaultdict(list)
    nonpublic = defaultdict(list)
    nested = defaultdict(set)
    constructors = set()
    fields = defaultdict(set)
    bases = defaultdict(set)

    def walk(node, context):
        for child in node.get_children():
            f = child.location.file
            if f is None or not f.name.startswith(str(base)):
                continue
            if child.kind in (K.CLASS_DECL, K.STRUCT_DECL, K.NAMESPACE, K.CLASS_TEMPLATE):
                walk(child, context + [child.spelling])
            elif child.kind in (K.FIELD_DECL, K.CXX_BASE_SPECIFIER):
                is_field = child.kind == K.FIELD_DECL
                token = child.spelling if is_field else child.type.get_declaration().spelling
                group = fields if is_field else bases
                for owner in context:
                    group[owner + "::" + token].add("::".join(context + [token]))
            elif child.kind == K.CONSTRUCTOR and len(context) >= 2:
                constructors.add("::".join(context[-2:]))
            elif child.kind in (K.CXX_METHOD, K.FUNCTION_TEMPLATE) and context:
                key = context[-1] + "::" + child.spelling
                table = found if child.access_specifier == cx.AccessSpecifier.PUBLIC else nonpublic
                for part in context[:-1]:
                    nested[part + "::" + child.spelling].add("::".join(context + [child.spelling]))
                table[key].append(
                    (
                        str(Path(f.name).relative_to(base)),
                        child.location.line,
                        "::".join(context),
                        child.spelling,
                        child.type.spelling,
                    )
                )

    walk(tu.cursor, [])
    driver = next((base / "abb_robot_driver").rglob("egm_state_controller.h"))
    lines = driver.read_text().splitlines()
    for n in names("abb"):
        if not n.startswith("EGMStateController::"):
            continue
        func = n.split("::")[1]
        idx = next(i for i, line in enumerate(lines) if " " + func + "(" in line)
        check(lines.index("public:") < idx < lines.index("private:"), n)
        found[n].append(
            [str(driver.relative_to(base)), idx + 1, "EGMStateController", func, lines[idx].strip()]
        )
    info = {}
    for name in names("abb"):
        if name in found:
            kind = "header" if name.startswith("EGMStateController::") else "public_member"
            info[name] = dict(kind=kind, declarations=found[name])
        elif name in nonpublic:
            info[name] = dict(kind="not_public", declarations=nonpublic[name])
        elif name in fields:
            info[name] = dict(kind="field", candidates=sorted(fields[name]))
        elif name in bases:
            info[name] = dict(kind="base_initializer", candidates=sorted(bases[name]))
        elif name in nested:
            info[name] = dict(kind="nested_owner", candidates=sorted(nested[name]))
        else:
            info[name] = dict(kind="nested_constructor" if name in constructors else "unresolved")
    headers = {
        str(h.relative_to(base)): digest(h.read_bytes())
        for h in sorted(base.rglob("*"))
        if h.suffix in (".h", ".proto")
    }
    extra = {name: decl for name, decl in found.items() if name not in info}
    (ROOT / "cpp/abb/index.json").write_text(
        json.dumps(
            dict(headers=headers, labels=info, additional_declarations=extra), sort_keys=True, indent=1
        )
        + "\n"
    )
    print(Counter(r["kind"] for r in info.values()))
    check(not any(v["kind"] == "unresolved" for v in info.values()), "unresolved ABB name")
    if "--index-only" not in sys.argv:
        check(
            (base.parent / "declarations.json").read_bytes() == (ROOT / "cpp/abb/index.json").read_bytes(),
            "ABB index changed",
        )
    (ROOT / "cpp/abb/ast.json").write_text(json.dumps(found, sort_keys=True))
    return info


def report():
    index = json.loads((ROOT / "cpp/abb/index.json").read_bytes())
    calls = json.loads((ROOT / "cpp/abb/calls.json").read_bytes())
    result = {}
    for label, detail in index["labels"].items():
        kind = detail["kind"]
        source = detail.get("declarations", [])
        row = result[label] = dict(level="declaration" if source else "legacy", kind=kind)
        if source:
            row.update(
                source=source[0][0] + ":" + str(source[0][1]), target=source[0][2] + "::" + source[0][3]
            )
        else:
            row.update(reason=kind, candidates=detail.get("candidates", []))
        if label in calls:
            check(kind == "public_member", label)
            row.update(calls[label])
    check(set(calls) <= set(result), "ABB route")
    output("abb", result)


if __name__ == "__main__":
    inspect()
