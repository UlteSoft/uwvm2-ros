"""Compile all generated named ROS calls. Check call selection, argument and result separately from the codec."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from as_toolchain import stage_compiler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from field_matrix import TSC
from relay import verify_output
from run import LANGUAGES
from run_scene_vm import sha, verify_gate

# file, dispatch implementation, test prologue, assertion, epilogue
C = (
    "probe.c",
    "static int wros_dispatch(int k,int slot){return slot-k;}",
    "int main(void){",
    "if(F(K)!=0 || F(S)!=E)return 1;",
    "return 0;}",
)
FORM = {
    "py": (
        "probe.py",
        "def wros_dispatch(k,s):return s-k",
        "",
        "if F(K)!=0 or F(S)!=E: raise ValueError(K)",
        "",
    ),
    "js": (
        "probe.mjs",
        "function wros_dispatch(k,s){return s-k;}",
        "",
        "if(F(K)!==0||F(S)!==E)throw Error(K);",
        "",
    ),
    "typescript": (
        "probe.mts",
        "function wros_dispatch(k:number,s:number):number{return s-k;}",
        "",
        "if(F(K)!==0||F(S)!==E)throw Error(String(K));",
        "",
    ),
    "php": (
        "probe.php",
        "<?php\nfunction wros_dispatch($k,$s){return $s-$k;}",
        "",
        "if(F(K)!==0||F(S)!==E)exit(1);",
        "",
    ),
    "lua": ("probe.lua", "function wros_dispatch(k,s) return s-k end", "", "assert(F(K)==0 and F(S)==E)", ""),
    "perl": (
        "probe.pl",
        "use strict; use warnings;sub wros_dispatch{return $_[1]-$_[0];}",
        "",
        "die K if F(K)!=0 || F(S)!=E;",
        "",
    ),
    "ruby": ("probe.rb", "def wros_dispatch(k,s); s-k; end", "", "raise unless F(K)==0 && F(S)==E", ""),
    "tcl": (
        "probe.tcl",
        "proc wros_dispatch {k s} {expr {$s-$k}}",
        "",
        "if {[F K]!=0 || [F S]!=E} {error K}",
        "",
    ),
    "cl": (
        "probe.lisp",
        "(defun wros_dispatch (k s) (- s k))",
        "",
        "(assert (and (zerop (F K)) (= (F S) E)))",
        "",
    ),
    "r": ("probe.R", "wros_dispatch <- function(k,s) s-k", "", "stopifnot(F(KL)==0L,F(SL)==EL)", ""),
    "c": C,
    "c++": ("probe.cpp", *C[1:]),
    "objc": ("probe.m", *C[1:]),
    "objcpp": ("probe.mm", *C[1:]),
    "go": (
        "probe.go",
        "package main\nfunc wros_dispatch(k,s int32) int32 {return s-k}",
        "func main(){",
        "if F(K)!=0 || F(S)!=E {panic(K)}",
        "}",
    ),
    "rust": (
        "probe.rs",
        "fn wros_dispatch(k:i32,s:i32)->i32{s-k}",
        "fn main(){",
        "if F(K)!=0 || F(S)!=E{panic!()}",
        "}",
    ),
    "nim": (
        "probe.nim",
        "proc wros_dispatch(k,s:int32):int32 = s-k",
        "",
        "doAssert F(K) == 0 and F(S) == E",
        "",
    ),
    "d": ("probe.d", "int wros_dispatch(int k,int s){return s-k;}", "int main(){", C[3], C[4]),
    "swift": (
        "Probe.swift",
        "func wros_dispatch(_ k:Int32,_ s:Int32)->Int32{s &- k}",
        '@_cdecl("probe") public func probe()->Int32 {',
        "if F(K) != 0 || F(S) != E {return 1}",
        "return 0}",
    ),
    "java": (
        "Probe.java",
        "public class Probe {static int wros_dispatch(int k,int s){return s-k;}",
        "public static void main(String[] args){",
        "if(F(K)!=0||F(S)!=E)throw new Error();",
        "}}",
    ),
    "kotlin": (
        "Probe.kt",
        "fun wros_dispatch(k:Int,s:Int):Int=s-k",
        "fun main(){",
        "check(F(K)==0 && F(S)==E)",
        "}",
    ),
    "zig": (
        "probe.zig",
        "fn wros_dispatch(k:i32,s:i32) i32 {return s-k;}",
        "export fn probe() i32 {",
        "if(F(K)!=0 or F(S)!=E) return 1;",
        "return 0;}",
    ),
    "moonbit": (
        "probe.mbt",
        "fn wros_dispatch(k : Int, s : Int) -> Int { s - k }",
        "fn main {",
        'if F(K) != 0 || F(S) != E {abort("rpc")}',
        "}",
    ),
    "odin": (
        "probe.odin",
        "package main\nwros_dispatch :: proc(k,s:i32) -> i32 {return s-k}",
        "main :: proc(){",
        'if F(K)!=0 || F(S)!=E {panic("rpc")}',
        "}",
    ),
    "pascal": (
        "probe.pas",
        "program Probe;\nfunction wros_dispatch(k,s: LongInt): LongInt; begin wros_dispatch:=s-k; end;",
        "begin",
        "if (F(K)<>0) or (F(S)<>E) then halt(1);",
        "end.",
    ),
    "fortran": (
        "probe.f90",
        "module service_methods\ncontains\ninteger function wros_dispatch(k,s)\ninteger k,s\nwros_dispatch=s-k\nend function",
        "end module\nprogram probe\nuse service_methods",
        "if (F(K)/=0 .or. F(S)/=E) stop 1",
        "end program",
    ),
    "ada": (
        "probe.adb",
        "function Probe return Integer is\nfunction Wros_Dispatch (K,S: Integer) return Integer is (S-K);",
        "begin",
        "if F(K)/=0 or else F(S)/=E then return 1; end if;",
        "return 0; end Probe;",
    ),
    "csharp": (
        "Probe.cs",
        "public class Probe {static int wros_dispatch(int k,int s){return s-k;}",
        "public static int Main(){",
        C[3],
        "return 0;}}",
    ),
    "fsharp": (
        "Probe.fs",
        "module Probe\nlet wros_dispatch(k:int,s:int) = s-k",
        "[<EntryPoint>]\nlet main _ =",
        '    if F(K) <> 0 || F(S) <> E then failwith "rpc"',
        "    0",
    ),
    "visual-basic": (
        "Probe.vb",
        "Module Probe\nFunction wros_dispatch(k As Integer,s As Integer) As Integer\nReturn s-k\nEnd Function",
        "Function Main() As Integer",
        "If F(K)<>0 OrElse F(S)<>E Then Return 1",
        "Return 0\nEnd Function\nEnd Module",
    ),
    "wat": (
        "probe.wat",
        "(module (func $wros_dispatch (param i32 i32) (result i32) local.get 1 local.get 0 i32.sub)",
        '(func (export "probe") (result i32)',
        "(if (i32.or (call $F (i32.const K)) (i32.ne (call $F (i32.const S)) (i32.const E))) (then unreachable))",
        "i32.const 0))",
    ),
    "as": (
        "input.ts",
        "function wros_dispatch(k:i32,s:i32):i32{return s-k;}",
        "export function probe():i32 {",
        C[3],
        C[4],
    ),
}


def render(lang, entries, bindings):
    """Build the exact source audited after compilation, including all call sites."""
    _, pre, start, template, end = FORM[lang]
    tests = []
    for i, (k, r) in enumerate(entries.items(), 1):
        name = r["symbol"].capitalize() if lang == "go" else r["symbol"]
        if lang == "r":
            check = f"stopifnot({name}({k}L)==0L,{name}({i}L)=={i - k}L)"
        else:
            check = (
                template.replace("F(", name + "(")
                .replace("(F ", "(" + name + " ")
                .replace("[F ", "[" + name + " ")
                .replace("$F ", "$" + name + " ")
            )
            check = re.sub(r"\b[KSE]\b", lambda m: str({"K": k, "S": i, "E": i - k}[m[0]]), check)
        tests.append(check)
    if lang in ("java", "kotlin", "csharp", "fsharp", "visual-basic"):
        chunks = [tests[idx : idx + 250] for idx in range(0, len(tests), 250)]
        helpers = []
        calls = []
        for idx, group in enumerate(chunks):
            body = "\n".join(group)
            if lang == "java":
                helpers.append(f"static void step{idx}(){{\n{body}\n}}")
                calls.append(f"step{idx}();")
            elif lang == "kotlin":
                helpers.append(f"fun step{idx}(){{\n{body}\n}}")
                calls.append(f"step{idx}()")
            elif lang == "csharp":
                helpers.append(f"static int Step{idx}(){{\n{body}\nreturn 0;}}")
                calls.append(f"if(Step{idx}()!=0)return 1;")
            elif lang == "fsharp":
                helpers.append(f"let step{idx} () =\n{body}")
                calls.append(f"    step{idx} ()")
            elif lang == "visual-basic":
                helpers.append(f"Function Step{idx}() As Integer\n{body}\nReturn 0\nEnd Function")
                calls.append(f"If Step{idx}()<>0 Then Return 1")
        return "\n".join((pre, bindings, *helpers, start, *calls, end)) + "\n"
    else:
        return "\n".join((pre, bindings, start, *tests, end)) + "\n"


def build(args, lang, entries):
    from service_bindings import emit

    base = args.output / lang
    base.mkdir(parents=True, exist_ok=False)
    tmp = base / "scratch"
    tmp.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))
    env.update(GOMAXPROCS="2", GOTOOLCHAIN="local", GOTELEMETRY="off", GOCACHE=str(args.output / "gocache"))

    def run(*cmd):
        with (base / "log").open("a") as f:
            print(*cmd, file=f, flush=True)
            subprocess.run(cmd, cwd=base, env=env, stdout=f, stderr=f, check=True, timeout=600)

    try:
        file = FORM[lang][0]
        bindings = emit(lang, entries)
        (base / "bindings").write_text(bindings)
        (base / file).write_text(render(lang, entries, bindings))
        cmd = ["./probe"]
        cc = "clang-22"
        if lang in ("c", "c++", "objc", "objcpp"):
            run(cc, file, "-o", "probe")
        elif lang in ("py", "lua", "php", "perl", "ruby", "cl", "tcl", "r", "js"):
            exe = dict(py=sys.executable, js="node", cl="sbcl", r="Rscript", tcl="tclsh").get(lang, lang)
            cmd = [exe, *(["--noinform", "--disable-debugger", "--script"] if lang == "cl" else []), file]
        elif lang == "typescript":
            run(
                "node",
                "-e",
                TSC,
                args.sdk / "src/compilers/typescript/compiler/typescript.js",
                file,
            )
            cmd = ["node", "probe.mjs"]
        elif lang == "go":
            run("go", "build", "-trimpath", "-o", "probe", file)
        elif lang == "rust":
            run("rustc", "--edition=2021", file, "-o", "probe")
        elif lang == "d":
            run("ldc2", "-of=probe", file)
        elif lang == "nim":
            run("nim", "c", "--nimcache:cache", "-o:probe", file)
        elif lang == "java":
            run("javac", file)
            cmd = ["java", "-cp", ".", "Probe"]
        elif lang == "kotlin":
            run("kotlinc", file, "-include-runtime", "-d", "probe.jar")
            cmd = ["java", "-jar", "probe.jar"]
        elif lang in ("fsharp", "visual-basic", "csharp"):
            dotnet = Path(env["DOTNET_ROOT"]) / "dotnet"
            pack = next(dotnet.parent.glob("sdk/*/FSharp/library-packs"), base)
            (base / "NuGet.Config").write_text(
                f'<configuration><packageSources><clear/><add key="packs" value="{pack}"/></packageSources></configuration>'
            )
            proj = file + "proj"
            (base / proj).write_text(
                f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework><EnableDefaultCompileItems>false</EnableDefaultCompileItems><NuGetAudit>false</NuGetAudit></PropertyGroup><ItemGroup><Compile Include="{file}"/></ItemGroup></Project>'
            )
            run(
                dotnet, "build", proj, "--disable-build-servers", "-p:UseSharedCompilation=false", "-o", "bin"
            )
            cmd = [dotnet, "bin/Probe.dll"]
        elif lang == "fortran":
            run(env["FC"], "-ffree-line-length-none", "-c", file)
            run("gcc-15", "probe.o", "-o", "probe", "-l:libgfortran.so.5")
        elif lang == "pascal":
            run(env["PPCX64"], "-Fu" + env["PASCAL_RTL"], "-oprobe", file)
        elif lang in ("ada", "swift"):
            (base / "main.c").write_text("extern int probe(void); int main(){return probe();}")
            if lang == "ada":
                run(
                    env["GNAT1"],
                    "-I" + env["ADA_INCLUDE"],
                    "-gnat2022",
                    "-gnatp",
                    "-quiet",
                    file,
                    "-o",
                    "probe.s",
                )
                run(cc, "probe.s", "-Wl,--defsym,probe=_ada_probe", "main.c", "-o", "probe")
            else:
                run(
                    env["SWIFT_FRONTEND"],
                    "-O",
                    "-module-cache-path",
                    env["SWIFT_MODULECACHE_PATH"],
                    "-c",
                    "-parse-as-library",
                    "-module-name",
                    "Services",
                    file,
                    "-o",
                    "probe.o",
                )
                run(cc, "main.c", "probe.o", "-o", "probe")
        elif lang == "odin":
            run(
                Path(env["ODIN_ROOT"]) / "bin/odin",
                "build",
                file,
                "-file",
                "-thread-count:1",
                "-build-mode:obj",
                "-out:probe.o",
            )
            run(cc, "-no-pie", *base.glob("probe-*.o"), "-lm", "-o", "probe")
        elif lang == "moonbit":
            mb = Path(env["MOON_HOME"])
            core = Path(env["MB_NATIVE"])
            compiler = mb / "bin/moonc"
            run(
                compiler,
                "build-package",
                "-target",
                "native",
                "-std-path",
                core,
                "-pkg",
                "client",
                "-is-main",
                "-o",
                "client.core",
                file,
            )
            run(
                compiler,
                "link-core",
                "-target",
                "native",
                "-main",
                "client",
                *core.rglob("*.core"),
                "client.core",
                "-o",
                "probe.c",
            )
            run(
                cc,
                "-O0",
                "-I" + str(mb / "include"),
                "-ffunction-sections",
                "probe.c",
                *[mb / "lib/runtime" / x for x in ("runtime.c", "env.c", "backtrace.c", "utf.c")],
                mb / "lib/libbacktrace.a",
                "-Wl,--gc-sections",
                "-lm",
                "-o",
                "probe",
            )
        elif lang in ("zig", "wat", "as"):
            if lang == "zig":
                env.update(ZIG_LOCAL_CACHE_DIR=str(tmp / "cache"), ZIG_GLOBAL_CACHE_DIR=str(tmp / "global"))
                run(
                    env["ZIG"],
                    "build-exe",
                    file,
                    "-target",
                    "wasm32-freestanding",
                    "-O",
                    "ReleaseSmall",
                    "-fno-entry",
                    "-rdynamic",
                    "-femit-bin=result.wasm",
                )
            elif lang == "wat":
                run("wat2wasm", file, "-o", "result.wasm")
            else:
                src = args.sdk / "src/compilers/as"
                stage_compiler(src, base)
                (base / "uwrosv2").mkdir()
                run(
                    "node",
                    "--preserve-symlinks",
                    "compile.mjs",
                    "--address-bits",
                    "32",
                    "--defer-optimization",
                )
            cmd = [
                "node",
                "-e",
                """const m=new WebAssembly.Instance(new WebAssembly.Module(require('fs').readFileSync('result.wasm')),{}); if(m.exports.probe()!==0)process.exit(1);""",
            ]
        else:
            raise ValueError(lang)
        run(*cmd)
        print("PASS", lang, len(entries), flush=True)
        item = dict(
            language=lang,
            bindings=sha(base / "bindings"),
            source=sha(base / file),
            methods=len(entries),
            strict_methods=len(entries) - sum("compatibility_layout" in v for v in entries.values()),
            harness=sha(Path(__file__)),
            selected=sha(args.output / "selected.json"),
            platforms=len({v["base_platform"] for v in entries.values()}),
            status="PASS",
        )
        (base / "receipt.json").write_text(json.dumps(item, sort_keys=True) + "\n")
        return item
    except Exception:
        (base / "failure").write_text(traceback.format_exc())
        print("FAIL", lang, flush=True)
        return dict(language=lang, status="FAIL")


def main():
    verify_gate()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", required=True, type=Path)
    p.add_argument("--output", required=True, type=lambda s: Path(s).resolve())
    p.add_argument("--jobs", type=int, default=3)
    p.add_argument("--languages", nargs="+", choices=LANGUAGES, default=LANGUAGES)
    args = p.parse_args()
    args.sdk = args.sdk.resolve()
    verify_output(args.output)
    sys.path.insert(0, str(args.sdk / "include/u2rosv2/platform/shared"))
    from service_bindings import _TEMPLATES, Services, describe, describe_all

    if set(LANGUAGES) != set(FORM) or set(LANGUAGES) != set(_TEMPLATES):
        raise ValueError("language set")
    ros_entries = describe(Services())
    if len(ros_entries) != 1054:
        raise ValueError("incomplete ROS service catalog")
    strict = describe_all()
    entries = describe_all(allow_leju_compat=True)
    if len(strict) != 1708 or any(entries.get(k) != v for k, v in strict.items()):
        raise ValueError("strict selector mismatch")
    registry = set(json.loads((args.sdk / "src/platform/platform_contracts.json").read_bytes())["platforms"])
    covered = {v["base_platform"] for v in entries.values()}
    if len(entries) != 1710 or covered != registry:
        raise ValueError(("incomplete 36-platform catalog", len(entries), registry ^ covered))
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "selected.json").write_text(json.dumps(entries, sort_keys=True) + "\n")
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(lambda lang: build(args, lang, entries), args.languages))
    (args.output / "results.json").write_text(json.dumps(rows, sort_keys=True) + "\n")
    if any(r["status"] != "PASS" for r in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
