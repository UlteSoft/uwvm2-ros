"""Use the real C-family, Ada, Pascal, Fortran, Swift, and WAT clients."""

import json
import os
import re
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import method_clients as harness
from evidence import ROOT, SDK, check, guard
from names_typed import batches, groups

native, wat = harness.native, harness.wat


def instrument(entry, t, src):
    original = native(entry, t, src)
    name = entry["platform"]
    i = entry["ident"]
    lines = []
    for j, (v, labels) in enumerate(batches(name)):
        literal = ",".join(map(json.dumps, labels))
        if t in ["c", "c++", "objc", "objcpp"]:
            if t in ["objc", "objcpp"]:
                path = src / t / "uwrosv2" / i / ("Robot.hh" if t == "objcpp" else "Robot.h")
                cls = re.search(r"@implementation (UWRMujoco\w+)", path.read_text())[1]
                fn = f"[{cls} hasNativeMethod:items[k]]"
            else:
                fn = (
                    f"uwrosv2::{i}::has_native_method(items[k])"
                    if t == "c++"
                    else f"uwrosv2_{i}_has_native_method(items[k])"
                )
            lines.append(
                f"{{static const char *const items[]={{{literal}}};for(unsigned k=0;k<sizeof(items)/sizeof(items[0]);++k)if({fn}!={int(v)})return 8;}}"
            )
        elif t == "ada":
            data = '" &\n"'.join(l + "|" for l in labels)
            lines.append(f'''declare
    data : constant String := "{data}";
    first : Integer := 1;
    use type Interfaces.C.int;
begin
    for idx in data'Range loop
        if data(idx) = '|' then
            if Wros_Robot.Has_Native_Method_N(data(first)'Address, Interfaces.C.size_t(idx-first)) /= {int(v)} then return 8; end if;
            first := idx+1;
        end if;
    end loop;
end;''')
        elif t == "fortran":
            for l in labels:
                lines.append(f"if (wros_plat_has_native_method_n('{l}',{len(l)}_c_size_t)/={int(v)}) return")
        elif t == "pascal":
            data = ",\n".join("'" + s + "'" for s in labels)
            original = original.replace(
                "var wr:QWord;",
                f"const keys{j}:array[0..{len(labels) - 1}] of ShortString=({data});\nvar wr:QWord;",
            )
            lines.append(
                f"for k:=0 to {len(labels) - 1} do if wros_plat_has_native_method_n(@keys{j}[k][1],length(keys{j}[k]))<>{int(v)} then halt(8);"
            )
        elif t == "swift":
            lines.append(
                f"let checkNames{j}:[StaticString]=[{literal}]\nfor k in checkNames{j} {{ if wrosHasNativeMethod(k) != {str(v).lower()} {{ return 8 }} }}"
            )
        else:
            raise ValueError(t)
    if t == "pascal":
        original = original.replace("var wr:QWord;", "var wr:QWord; k:Integer;")
    end = {
        "ada": "return 0; end Probe;",
        "swift": "return 0 }",
        "fortran": "rc=0\nend function",
        "pascal": "end.",
    }.get(t, "return 0;}")
    check(original.endswith(end), t)
    return original.removesuffix(end) + "\n" + "\n".join(lines) + "\n" + end


def cross_model():
    labels = groups["elephant"]
    pairs = [key.split("/", 1) for key in labels]
    return sorted(
        {
            c + "/" + m
            for c in {k for k, v in pairs}
            for m in {v for k, v in pairs}
            if c + "/" + m not in labels
        }
    )


def wats(entry, text):
    orig = wat(entry, text)
    data = b"".join(
        bytes([len(s), v]) + s.encode() for v, labels in batches(entry["platform"]) for s in labels
    )
    if entry["platform"] == "elephant":
        data += b"".join(bytes([len(s), 0]) + s.encode() for s in cross_model())
    packed = "".join(f"\\{b:02x}" for b in data)
    # A passive segment feeds one record at a time, leaving the guest page count intact.
    checks = f"""
  (data $query_input "{packed}")
  (func $check_catalog (local $idx i32) (local $n i32)
    (if (call $has_native_method (i64.const -1) (i64.const 2)) (then unreachable))
    (if (call $has_native_method (i64.const 0) (i64.const -1)) (then unreachable))
    (if (call $has_native_group (i64.const 65535) (i64.const 3)) (then unreachable))
    (loop $next
      (memory.init $query_input (i64.const 32000) (local.get $idx) (i32.const 2))
      (local.set $n (i32.load8_u (i64.const 32000)))
      (local.set $idx (i32.add (local.get $idx) (i32.const 2)))
      (memory.init $query_input (i64.const 32002) (local.get $idx) (local.get $n))
      (if (i32.ne (call $has_native_method (i64.const 32002) (i64.extend_i32_u (local.get $n)))
        (i32.load8_u (i64.const 32001))) (then unreachable))
      (local.set $idx (i32.add (local.get $idx) (local.get $n)))
      (br_if $next (i32.lt_u (local.get $idx) (i32.const {len(data)}))))
    (if (i32.ne (local.get $idx) (i32.const {len(data)})) (then unreachable)))
"""
    start = '(func (export "_start")'
    check(orig.count(start) == 1, "entry")
    return orig.replace(start, checks + start + " (call $check_catalog)")


def run():
    guard()
    entries = json.loads((SDK / "src/platform/platform_contracts.json").read_bytes())["platforms"]
    out = ROOT / "native-names"
    args = SimpleNamespace(
        output=out, sdk=SDK, runtime=Path(os.environ["Z"]) / "build/paired/x86_64/uwvm2-ros"
    )
    langs = sys.argv[1:] or harness.LANGS

    def one(task):
        name, t = task
        d = out / name / t
        if (d / "result.json").exists():
            return True
        if d.exists():
            d.rename(d.with_name(t + ".partial-" + str(time.time_ns())))
        try:
            row = harness.run_job(args, entries[name], t)
            row["names"] = len(groups[name])
            if t == "wat" and name == "elephant":
                row["cross_model"] = len(cross_model())
            (d / "result.json").write_text(json.dumps(row))
            return True
        except Exception:
            (d / "failure").write_text(traceback.format_exc())
            print("FAIL", name, t, flush=True)
            return False

    tasks = [(p, t) for p in sorted(entries, key=lambda p: -len(groups[p])) for t in langs]
    with (
        patch.object(harness, "native", instrument),
        patch.object(harness, "wat", wats),
        ThreadPoolExecutor(5) as pool,
    ):
        states = list(pool.map(one, tasks))
    check(all(states), "native client failures")


if __name__ == "__main__":
    run()
