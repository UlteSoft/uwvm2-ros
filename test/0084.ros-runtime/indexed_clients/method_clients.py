"""Call public subsystem wrappers with a local, byte-checking receiver.

These are SDK transport tests. Only the two submit imports are intercepted in
the WAT module. No vendor service or device is contacted.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import verify_output
from run_scene_vm import verify_gate, sha
from run_ros_sdk_matrix import flags

LANGS = ("wat", "pascal", "ada", "fortran", "swift", "objc", "objcpp", "c", "c++")
KEY = 0x123456789
STATUS = 91


def methods(entry):
    api = entry["domain_sdk"]
    records = {r["name"]: r for r in api["records"]}
    for sub in api["subsystems"]:
        rec = records[sub["record_name"]]
        fields = rec["fields"]
        data = struct.pack("<6i", rec["magic"], *(f["sample"] for f in fields))
        yield sub, fields, data


def wat(entry, text):
    # Compile the real module after substituting the import boundary only.
    definitions = []

    def eq(a, b, typ="i64"):
        return f"(if ({typ}.ne {a} ({typ}.const {b})) (then unreachable))"

    for i, route in enumerate(("command", "feedback")):
        name = f"$ext_{route}_submit"
        decl = f'  (import "{entry["extension_module"]}" "{route}.submit" (func {name} (param i64 i32 i64 i64 i64 i64 i64) (result i32)))'
        if text.count(decl) != 1:
            raise ValueError(decl)
        text = text.replace(decl, "")
        definitions.extend(
            [
                f"(func {name} (param i64 i32 i64 i64 i64 i64 i64) (result i32)",
                *(
                    eq(f"(local.get {n})", v, "i32" if n == 1 else "i64")
                    for n, v in enumerate((KEY, 0, 8192, 32, 8704, 32, 8800))
                ),
                eq("(global.get $route)", i, "i32"),
                "(global.set $calls (i32.add (global.get $calls) (i32.const 1)))",
                "(i64.store (local.get 6) (i64.const 3))",
                "(i32.store8 (local.get 4) (i32.const 79))",
                f"(i32.const {STATUS}))",
            ]
        )
    tests = []
    data = []
    for index, (s, fields, b) in enumerate(methods(entry)):
        seq = (1 << 48) + index
        method = f"domain_{s['snake']}_{s['method_snake']}"

        def call(mem=0, src=8192, n=24, req=8192, dst=8704, cap=32, wr=8800):
            return (
                f"(call \u0024{method} (i64.const {KEY}) (i32.const {mem}) (i64.const {seq}) "
                + " ".join(f"(i64.const {x})" for x in (src, n, req, dst, cap, wr))
                + ")"
            )

        raw = "".join(f"\\{v:02x}" for v in b)
        data.append(f'(data (i64.const {4096 + index * 24}) "{raw}")')
        tests.extend(
            [
                f"(global.set $route (i32.const {int(s['route_kind'] == 'feedback')}))",
                f"(memory.copy (i64.const 8192) (i64.const {4096 + index * 24}) (i64.const 24))",
                "(i64.store (i64.const 8216) (i64.const 0))",
                "(i64.store (i64.const 8800) (i64.const 0))",
                "(i32.store (i64.const 8704) (i32.const 0))",
            ]
        )
        # A rejected dispatch must neither reach either import nor corrupt the record.
        for expr in [
            call(mem=1),
            call(mem=-1),
            call(n=23),
            call(n=25),
            call(src=-1),
            call(src=65513),
            call(req=65505),
            call(dst=-5),
            call(cap=-8),
            call(wr=65529),
        ]:
            tests.append(eq(expr, 22, "i32"))
        for i, f in enumerate(fields):
            addr = 8196 + i * 4
            tests.extend(
                [
                    f"(i32.store (i64.const {addr}) (i32.const {f['invalid']}))",
                    eq(call(), 22, "i32"),
                    f"(i32.store (i64.const {addr}) (i32.const {f['sample']}))",
                ]
            )
        tests.extend(
            [
                eq("(global.get $calls)", index, "i32"),
                eq("(i64.load (i64.const 8216))", 0),
                eq(call(), STATUS, "i32"),
                eq("(global.get $calls)", index + 1, "i32"),
                eq("(i64.load (i64.const 8800))", 3),
                eq("(i32.load (i64.const 8704))", 79, "i32"),
            ]
        )
        for offset, v in enumerate((seq, *struct.unpack("<3Q", b))):
            tests.append(eq(f"(i64.load (i64.const {8192 + 8 * offset}))", v))
    return "\n".join(
        [
            text.rstrip()[:-1],
            *data,
            "(global $calls (mut i32) (i32.const 0))",
            "(global $route (mut i32) (i32.const 0))",
            *definitions,
            '(func (export "_start")',
            *tests,
            "))",
        ]
    )


def receiver(entry, lang):
    impl = [
        "#include <stdint.h>",
        "#include <stdlib.h>",
        "#include <string.h>",
        "static unsigned calls;",
        "static uint32_t check(int route,uint64_t key,uint32_t mem,uint64_t src,uint64_t n,uint64_t dst,uint64_t cap,uint64_t wr){",
        f"if(key!={KEY}ULL||mem||!src||!dst||!wr||cap!=32||n!=32)abort();",
        "switch(calls++){",
    ]
    for i, (s, fields, payload) in enumerate(methods(entry)):
        seq = (1 << 48) + i if lang in ("ada", "pascal", "fortran") else 1
        expected = "".join(f"\\x{v:02x}" for v in struct.pack("<Q", seq) + payload)
        impl.append(
            f'case {i}: if(route!={int(s["route_kind"] == "feedback")}||memcmp((void*)src,"{expected}",32))abort();break;'
        )
    impl += [
        "default:abort();}",
        "*(uint64_t*)wr=3; *(unsigned char*)dst=79;",
        f"return {STATUS};}}",
        "static void __attribute__((destructor)) complete(void){if(calls!=4)abort();}",
    ]
    for i, op in enumerate(
        (
            "command_submit",
            "feedback_submit",
            "version",
            "profile",
            "encode",
            "decode",
            "feedback_take",
            "command_result",
        )
    ):
        sym = f"u2ros_{entry['ident']}_{op}"
        args = (
            "void"
            if i in (2, 3)
            else "uint64_t a,uint32_t b,uint64_t c,uint64_t d,uint64_t e,uint64_t f,uint64_t g"
        )
        body = f"return check({i},a,b,c,d,e,f,g);" if i < 2 else "abort();"
        impl.append(f"uint32_t {sym}({args}){{{body}}}")
    if lang in ("ada", "swift", "fortran"):
        impl += ["extern int probe(void);int main(void){return probe()||calls!=4;}"]
    return "\n".join(impl)


def native(entry, lang, src):
    ident = entry["ident"]
    cpp = lang in ("c++", "objcpp")
    if lang == "pascal":
        pre = [
            "program test;",
            "{$mode objfpc}",
            "{$I wros_platform.inc}",
            "var wr:QWord; dst:array[0..31] of Byte;",
        ]
        body = ["begin"]
        end = "end."
    elif lang == "fortran":
        pre = [
            "function probe() bind(c) result(rc)",
            "use wros_platform_robot",
            "integer(c_int) :: rc",
            "integer(c_int64_t) :: wr",
            "integer(c_int32_t) :: f(5)",
            "integer(c_int8_t) :: dst(32)",
            "rc=1",
        ]
        body = []
        end = "rc=0\nend function"
    elif lang == "ada":
        pre = [
            "with Interfaces.C; with Wros_Robot; function Probe return Interfaces.C.int is",
            "use type Interfaces.Unsigned_32; use type Interfaces.Unsigned_64; use type Interfaces.Integer_32;",
            "v : array (1..5) of Interfaces.Integer_32; dst : array(1..32) of Character;",
            "wr : Interfaces.Unsigned_64; begin",
        ]
        body = []
        end = "return 0; end Probe;"
    elif lang == "swift":
        pre = [
            "import RobotBindings",
            '@_cdecl("probe") public func probe() -> Int32 {',
            "var b = [UInt8](repeating: 0, count: 32)",
        ]
        body = []
        end = "return 0 }"
    elif lang in ("objc", "objcpp"):
        pre = [
            f"#include <uwrosv2/{ident}/Robot.{'hh' if cpp else 'h'}>",
            "@implementation UWRObject\n+ (instancetype)create { return class_createInstance(self,0); }\n- (void)dispose { object_dispose(self); }\n@end",
            "int main(void) {",
        ]
        body = []
        end = "return 0;}"
    else:
        pre = [
            f"#include <uwrosv2/{ident}/robot.{'hpp' if cpp else 'h'}>",
            "int main(void) { uint8_t dst[32];uint64_t wr;",
        ]
        body = []
        end = "return 0;}"
    for i, (s, fields, _) in enumerate(methods(entry)):
        seq = (1 << 48) + i
        symbol = f"wros_plat_{s['snake']}_{s['method_snake']}"
        values = ",".join(str(f["sample"]) for f in fields)
        if lang == "pascal":
            pre.append(f"f{i}:{s['record_name']};")
            method = f"{s['class_name']}_{s['method_pascal']}"
            call = f"{method}({KEY},{seq},f{i},@dst,32,wr)"
            body += [
                f"if SizeOf(f{i})<>20 then halt(1);",
                f"f{i}.{fields[0]['pascal']}:={fields[0]['invalid']};",
                f"if {call}<>22 then halt(2);",
            ]
            body += [f"f{i}.{f['pascal']}:={f['sample']};" for f in fields]
            body += [
                "wr:=0;dst[0]:=0;",
                f"if {call}<>{STATUS} then halt(3);",
                "if (wr<>3) or (dst[0]<>79) then halt(4);",
            ]
        elif lang == "fortran":
            code = (src / lang / "wros_platform_robot.f90").read_text()
            m = re.search(
                r"function (\w+)\(cap, seq, f5, dst, dcap, wr\) &\s+result\(st\) bind\(c, name=\""
                + symbol
                + r"\"\)",
                code,
            )
            call = f"{m[1]}({KEY}_c_int64_t,{seq}_c_int64_t,f,dst,32_c_size_t,wr)"
            bad_values = ",".join(str(fields[0]["invalid"] if idx == 0 else f["sample"]) for idx, f in enumerate(fields))
            body.extend(
                [
                    f"f=[{bad_values}]",
                    "wr=9",
                    f"if ({call} /= 22 .or. wr /= 0) return",
                    f"f=[{values}]",
                    f"if ({call} /= {STATUS}) return",
                    "if(wr/=3.or.dst(1)/=79) return",
                ]
            )
        elif lang == "ada":
            method = f"{s['ada']}_{s['method_ada']}"
            call = f"Wros_Robot.{method}({KEY},{seq},v'Address,dst'Address,32,wr'Address)"
            bad_values = ",".join(str(fields[0]["invalid"] if idx == 0 else f["sample"]) for idx, f in enumerate(fields))
            body += [
                f"v:=({bad_values});wr:=9;dst(1):=' ';",
                f"if {call}/=22 or else wr/=0 then return 1; end if;",
                f"v:=({values});wr:=0;dst(1):=' ';",
                f"if {call}/={STATUS} or else wr/=3 or else dst(1)/='O' then return 1; end if;",
            ]
        elif lang == "swift":
            body.extend(
                [
                    f"var c{i} = {s['class_name']}(capability:{KEY})",
                    f"var bad{i} = {s['record_name']}.sample(); bad{i}.{fields[0]['camel']} = {fields[0]['invalid']}",
                    f"var wr{i}: UInt64 = 9",
                    f"if b.withUnsafeMutableBufferPointer({{ c{i}.{s['method_camel']}(bad{i},dst:$0,written:&wr{i}) }}) != 22 || wr{i} != 0 || c{i}.lastWritten != 0 || c{i}.nextSeq != 1 {{return 1}}",
                    f"b[0] = 0",
                    f"if b.withUnsafeMutableBufferPointer({{ c{i}.{s['method_camel']}(.sample(),dst:$0,written:&wr{i}) }}) != {STATUS} || wr{i} != 3 || c{i}.lastWritten != 3 || c{i}.nextSeq != 2 || b[0] != 79 {{return 1}}",
                ]
            )
        elif lang in ("objc", "objcpp"):
            bad_values = ",".join(str(fields[0]["invalid"] if idx == 0 else f["sample"]) for idx, f in enumerate(fields))
            cls = f"UWR{s['class_name']}{'Cpp' if cpp else ''}"
            body.extend(
                [
                    f"{{int32_t bad[5]={{{bad_values}}},ok[5]={{{values}}};uint8_t dst[32]={{0}};uint64_t wr=9;",
                    f"if([{cls} {s['method_camel']}:{KEY}ULL seq:1ULL fields:bad dst:dst cap:32 written:&wr]!=22||wr!=0)return 1;",
                    f"if([{cls} {s['method_camel']}:{KEY}ULL seq:1ULL fields:ok dst:dst cap:32 written:&wr]!={STATUS}||wr!=3||dst[0]!=79)return 1;}}",
                ]
            )
        else:
            if cpp:
                body.extend(
                    [
                        f"{{using namespace uwrosv2::{ident};RobotClient c(0,{KEY}ULL);",
                        f"{s['class_name']} sub(c); {s['record_name']} r={s['record_name']}::sample();",
                        f"r.{fields[0]['snake']}={fields[0]['invalid']};wr=9;",
                        f"if(sub.{s['method_snake']}(r,dst,32,&wr)!=22||wr!=0||sub.next_sequence()!=1)return 1;",
                        f"r.{fields[0]['snake']}={fields[0]['sample']};",
                    ]
                )
                call = f"sub.{s['method_snake']}(r,dst,32,&wr)"
            else:
                prefix = f"uwrosv2_{ident}_"
                recog = prefix + s["record_snake"]
                face = prefix + s["snake"]
                body.extend(
                    [
                        f"{{{prefix}client_t c={prefix}client_init(0,{KEY}ULL);",
                        f"{face}_t sub={face}_init(&c);{recog}_t r={recog}_sample();",
                        f"r.{fields[0]['snake']}={fields[0]['invalid']};wr=9;",
                        f"if({face}_{s['method_snake']}(&sub,&r,dst,32,&wr)!=22||wr!=0||sub.next_seq!=1)return 1;",
                        f"r.{fields[0]['snake']}={fields[0]['sample']};",
                    ]
                )
                call = f"{face}_{s['method_snake']}(&sub,&r,dst,32,&wr)"
            body += ["wr=0;dst[0]=0;", f"if({call}!={STATUS}||wr!=3||dst[0]!=79)return 1;}}"]
    return "\n".join([*pre, *body, end])


def run_job(args, entry, lang):
    verify_gate()
    name = entry["platform"]
    src = args.sdk / "include/u2rosv2/platform" / name
    d = args.output / name / lang
    temp = d / "tmp"
    temp.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ, TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
    cc = "clang-22"

    def write(filename, text):
        (d / filename).write_text(text + "\n")
        return filename

    def run(*cmd):
        with (d / "log").open("a") as log:
            print(*cmd, file=log, flush=True)
            subprocess.run(
                cmd, cwd=d, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, check=True, timeout=150
            )

    files = [p for p in (src / lang).rglob("*") if p.is_file()]
    if lang not in ("wat", "c"):
        files.extend(p for p in (src / "c").rglob("*") if p.is_file())
    if lang == "objcpp":
        files.extend(p for p in (src / "c++").rglob("*") if p.is_file())
    row = dict(
        platform=name,
        language=lang,
        bindings={str(p.relative_to(src)): sha(p) for p in sorted(files)},
        methods=[s["class_name"] + "." + s["method_snake"] for s, _, _ in methods(entry)],
    )
    if lang == "wat":
        run(
            "wat2wasm",
            "--enable-memory64",
            write("test.wat", wat(entry, (src / lang / "robot.wat").read_text())),
            "-o",
            "guest.wasm",
        )
        for engine in ("int", "aot"):
            run(args.runtime, *flags(entry["extension_module"], d / "guest.wasm", engine))
        row.update(engines=["int", "aot"], guest=sha(d / "guest.wasm"))
    else:
        probe = native(entry, lang, src)
        run(cc, "-O2", "-c", write("receiver.c", receiver(entry, lang)))
        links = ["receiver.o", "-Wl,--gc-sections", "-lm", "-o", "check"]
        if lang in ("pascal", "swift", "ada", "fortran"):
            run(
                cc,
                "-O2",
                "-ffunction-sections",
                "-fdata-sections",
                "-I" + str(src / "c"),
                "-c",
                src / lang / "wros_platform_c.c",
                "-o",
                "imports.o",
            )
            links.append("imports.o")
        if lang == "pascal":
            run(
                env["PPCX64"],
                "-Fu" + env["PASCAL_RTL"],
                "-Fi" + str(src / lang),
                "-kreceiver.o",
                "-kimports.o",
                "-k--gc-sections",
                "-k-lc",
                "-k--dynamic-linker=/lib64/ld-linux-x86-64.so.2",
                "-ocheck",
                write("probe.pas", probe),
            )
        elif lang == "ada":
            run(
                env["GNAT1"],
                "-I" + env["ADA_INCLUDE"],
                "-I" + str(src / lang),
                "-gnat2022",
                "-gnatp",
                "-quiet",
                write("probe.adb", probe),
                "-o",
                "probe.s",
            )
            run(cc, "probe.s", "-Wl,--defsym,probe=_ada_probe", *links)
        elif lang == "fortran":
            run(
                env["FC"],
                "-ffree-line-length-none",
                "-fno-range-check",
                "-O1",
                "-c",
                src / lang / "wros_platform_obs.f90",
                src / lang / "wros_platform_robot.f90",
                write("probe.f90", probe),
            )
            run(
                "gcc-15",
                "probe.o",
                "wros_platform_obs.o",
                "wros_platform_robot.o",
                *links,
                "-l:libgfortran.so.5",
            )
        elif lang == "swift":
            run(
                env["SWIFT_FRONTEND"],
                "-O",
                "-enable-experimental-feature",
                "Extern",
                "-module-cache-path",
                env["SWIFT_MODULECACHE_PATH"],
                "-c",
                "-parse-as-library",
                "-module-name",
                "Probe",
                src / lang / "Observation.swift",
                src / lang / "Robot.swift",
                write("Probe.swift", probe.removeprefix("import RobotBindings\n")),
                "-o",
                "swift.o",
            )
            libs = Path(env["SWIFT_FRONTEND"]).resolve().parents[1] / "lib/swift/linux"
            run(cc, "swift.o", *links, "-L" + str(libs), "-Wl,-rpath," + str(libs), "-lswiftCore")
        else:
            suffix = {"objc": "m", "objcpp": "mm", "c": "c", "c++": "cpp"}[lang]
            inc = [src / lang, src / "c", src / "c++"]
            if lang.startswith("objc"):
                inc.append(args.sdk / "include/u2rosv2/universal/objc")
                links.extend(
                    [
                        "-idirafter",
                        subprocess.check_output(["gcc", "-print-file-name=include"], text=True).strip(),
                        "-l:libobjc.so.4",
                    ]
                )
            run(
                cc,
                "-O2",
                "-ffunction-sections",
                *["-I" + str(p) for p in inc],
                write("probe." + suffix, probe),
                *links,
            )
        run(d / "check")
        row["binary"] = sha(d / "check")
    print("PASS", name, lang, len(row["methods"]), flush=True)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ["sdk", "runtime", "output"]:
        parser.add_argument("--" + k, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--platform", nargs="+")
    parser.add_argument("--language", choices=LANGS, nargs="+")
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    path = args.sdk / "src/platform/platform_contracts.json"
    entries = json.loads(path.read_text())["platforms"]
    tasks = [(entries[p], l) for p in (args.platform or entries) for l in (args.language or LANGS)]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(lambda t: run_job(args, *t), tasks))
    (args.output / "clients.json").write_text(
        json.dumps(dict(contracts=sha(path), vm=sha(args.runtime), rows=rows), indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
