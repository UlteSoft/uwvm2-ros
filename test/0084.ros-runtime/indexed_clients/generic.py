"""Check the generic scene ABI and its denial through each language binding."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import LANGUAGES
from relay import verify_output
from run_scene_vm import sha, verify_gate

BRIDGE = r"""
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
uint32_t transfer(void){
    puts("abi");
    fflush(stdout);
    unsigned value;
    if(scanf("%u",&value)!=1) abort();
    return value;
}
#define ALIAS(name) extern __typeof(transfer) name __attribute__((alias("transfer")))
ALIAS(uwrosv2_c_abi);
ALIAS(uwrosv2_rec_abi);
ALIAS(wr_abi);
ALIAS(wros_plat_u2r_abi);
ALIAS(u2r_pas_dom_abi);
ALIAS(uwrosv2_nim_abi);
ALIAS(abi);
uint32_t uwrosv2_nim_capability_open(uint32_t m,uint64_t a,uint64_t n,uint64_t p){abort();}
int Java_u2rosv2_Operations_abi(void *env,void *type){return transfer();}
int Java_u2rosv2_Scene_abi(void *env,void *type){return transfer();}
"""

# One allow followed by one denial. Each callback names its actual operation.
PROBES = {
    "lua": (
        "lua",
        "uwrosv2.lua",
        r"""
local sdk=dofile(os.getenv("BIND"))
sdk.set_carrier(function(op) print(op);io.flush();return tonumber(io.read()) end)
assert(sdk.call_record("abi",0)==2 and sdk.call_record("abi",0)==13)
""",
    ),
    "ruby": (
        "ruby",
        "uwrosv2.rb",
        r"""
require ENV.fetch("BIND")
$stdout.sync=true
UwRosV2.set_carrier{|op,*| puts op;Integer(STDIN.readline)}
raise unless [2,13].all?{|x| UwRosV2.call_record("abi")==x}
""",
    ),
    "perl": (
        "perl",
        "UwRosV2.pm",
        r"""
require $ENV{BIND}; $|=1;
UwRosV2::set_carrier(sub{print $_[0],"\n";return int(<STDIN>);});
for(2,13){die unless UwRosV2::call_record("abi",0,"")==$_;}
""",
    ),
    "php": (
        "php",
        "uwrosv2.php",
        r"""<?php
require getenv("BIND");
UwRosV2\Universal::setCarrier(function($op){echo $op,"\n";fflush(STDOUT);return [(int)fgets(STDIN),""];});
foreach([2,13] as $n)if(UwRosV2\Universal::callRecord("abi")[0]!==$n)exit(1);
""",
    ),
    "cl": (
        "sbcl",
        "uwrosv2.lisp",
        r"""
(load (sb-ext:posix-getenv "BIND"))
(uwrosv2-universal:set-carrier (lambda (op cap req) (declare (ignore cap req))
 (format t "~a~%" op) (finish-output) (parse-integer (read-line))))
(dolist (n '(2 13)) (assert (= (uwrosv2-universal:call-record "abi" 0) n)))
""",
    ),
    "r": (
        "Rscript",
        "uwrosv2.R",
        r"""
source(Sys.getenv("BIND"))
f<-file("stdin","r")
uwrosv2_set_carrier(function(op,cap,req) {cat(op,"\n",sep="");flush(stdout());as.integer(readLines(f,n=1))})
for(n in c(2,13)) stopifnot(uwrosv2_call_record("abi")==n)
close(f)
""",
    ),
    "tcl": (
        "tclsh",
        "uwrosv2.tcl",
        r"""
source $::env(BIND)
proc tx {op args} {puts $op;flush stdout;return [gets stdin]}
::uwrosv2::set_carrier tx
foreach n {2 13} {if {[::uwrosv2::call_record abi 0]!=$n} {error "abi"}}
""",
    ),
}
SCENE = """(module
 (import "uwvm_ros_v2" "abi" (func $abi (result i32)))
 (import "wasi_snapshot_preview1" "fd_write" (func $out (param i32 i32 i32 i32)(result i32)))
 (memory 1)
 (func (export "_start")
 (i32.store (i32.const 0)(i32.const 24))
 (i32.store (i32.const 4)(i32.const 4))
 (i32.store (i32.const 24)(call $abi))
 (if (call $out (i32.const 1)(i32.const 0)(i32.const 1)(i32.const 12)) (then unreachable))))"""
JS = r"""
import fs from 'node:fs';
globalThis.wros={raw:{abi() {
 fs.writeSync(1,"abi\n");
 const b=Buffer.alloc(1);let s="";
 while(fs.readSync(0,b,0,1,null)===1) {
  if(b[0]===10) return Number(s);
  s+=b.toString();
 }
 throw Error("EOF");
}}};
"""
SCRIPT_JS = 'import "./io.mjs";\nimport {wr_abi} from "./capability.mjs";\nif(wr_abi()!==2||wr_abi()!==13)throw Error("abi");'
WASI = "--wasip1-single-create main --wasip1-single-enable main --wasip1-single-noinherit-system-environment main --wasip1-single-interface main fd_write allow --wasip1-single-grant main stdout.write".split()


def build(lang, sdk, d, env, run):
    u = sdk / "include/u2rosv2/universal"
    src = u / lang

    def write(name, text):
        (d / name).write_text(text + "\n")
        return name

    if lang in PROBES:
        command, filename, body = PROBES[lang]
        env["BIND"] = str(src / filename)
        flags = {"cl": ["--noinform", "--disable-debugger", "--script"], "r": ["--vanilla"]}
        return [command, *flags.get(lang, []), write("test." + lang, body)]
    if lang == "py":
        env["PYTHONPATH"] = str(src)
        write(
            "_uwros_runtime.py",
            "def address(*args): raise ValueError()\ndef raw(op): print(op,flush=True);return int(input())",
        )
        return [
            sys.executable,
            write("test.py", "from uwrosv2.capability import wr_abi\nassert (wr_abi(),wr_abi())==(2,13)"),
        ]
    if lang in ("js", "typescript"):
        shutil.copyfile(u / "js/uwrosv2/capability.mjs", d / "capability.mjs")
        write("io.mjs", JS)
        if lang == "typescript":
            shutil.copyfile(src / "uwrosv2/capability.d.ts", d / "capability.d.mts")
            write("test.mts", SCRIPT_JS)
            run(
                "node",
                "-e",
                """const ts=require(process.argv[1]);
const p=ts.createProgram(["test.mts"],{lib:["lib.es2022.d.ts"],strict:true,module:ts.ModuleKind.NodeNext,target:ts.ScriptTarget.ES2022});
const err=ts.getPreEmitDiagnostics(p);
if(err.length){console.error(err.map(e=>e.messageText));process.exit(1);}
if(p.emit().emitSkipped)process.exit(2);""",
                sdk / "src/compilers/typescript/compiler/typescript.js",
            )
        else:
            write("test.mjs", SCRIPT_JS)
        return ["node", "test.mjs"]
    if lang in ("c", "c++", "objc", "objcpp", "go", "rust", "zig", "as", "wat"):
        return guest(lang, sdk, d, env, run, write)
    cc = env.get("CC", "clang-22")
    run(cc, "-fPIC", "-c", write("transfer.c", BRIDGE), "-o", "transfer.o")
    exe = ["./probe"]
    if lang in ("java", "kotlin"):
        run(cc, "-shared", "transfer.o", "-o", "libprobe.so")
        cp = ".:test.jar:" + env["TEAVM_JAR"]
        run("javac", "-encoding", "utf8", "-cp", cp, "-d", ".", *(u / "java/src").rglob("*.java"))
        if lang == "java":
            write(
                "Test.java",
                """import u2rosv2.Operations;
public class Test {public static void main(String[] a) {
 System.load(a[0]); if(Operations.abi()!=2 || Operations.abi()!=13) throw new AssertionError();}}""",
            )
            run("javac", "-cp", cp, "Test.java")
        else:
            write(
                "Test.kt",
                """import u2rosv2.KotlinUniversal
fun main(a:Array<String>){System.load(a[0]);check(KotlinUniversal.abi()==2 && KotlinUniversal.abi()==13)}""",
            )
            run("kotlinc", "-cp", cp, *src.rglob("*.kt"), "Test.kt", "-include-runtime", "-d", "test.jar")
        return ["java", "-cp", cp, "Test" if lang == "java" else "TestKt", str(d / "libprobe.so")]
    if lang in ("csharp", "visual-basic", "fsharp"):
        ext, body = {
            "csharp": (
                "cs",
                "class Check {static int Main(){return UwRosV2.Scene.Abi()==2 && UwRosV2.Scene.Abi()==13 ? 0:1;}}",
            ),
            "fsharp": (
                "fs",
                'module Check\nif UwRosV2.Scene.abi()<>2u || UwRosV2.Scene.abi()<>13u then failwith "abi"',
            ),
            "visual-basic": (
                "vb",
                "Module Check\nFunction Main() As Integer\nIf UwRosV2.Scene.Abi()<>2UI OrElse UwRosV2.Scene.Abi()<>13UI Then Return 1\nReturn 0\nEnd Function\nEnd Module",
            ),
        }[lang]
        run(cc, "-shared", "transfer.o", "-o", "libuwvm_ros_v2.so")
        env["LD_LIBRARY_PATH"] = str(d) + ":" + env["LD_LIBRARY_PATH"]
        dn = Path(env["DOTNET_ROOT"]) / "dotnet"
        pack = next(dn.parent.glob("sdk/*/FSharp/library-packs"))
        write("Program." + ext, body)
        files = "".join(f'<Compile Include="{f}"/>' for f in [src / ("UwRosV2." + ext), "Program." + ext])
        project = write(
            "Test." + ext + "proj",
            f"""<Project Sdk="Microsoft.NET.Sdk">
<PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework><AllowUnsafeBlocks>true</AllowUnsafeBlocks><EnableDefaultCompileItems>false</EnableDefaultCompileItems><RootNamespace></RootNamespace><NuGetAudit>false</NuGetAudit></PropertyGroup>
<ItemGroup>{files}</ItemGroup></Project>""",
        )
        run(
            dn,
            "build",
            project,
            "--disable-build-servers",
            "-p:UseSharedCompilation=false",
            "-p:RestoreSources=" + str(pack),
            "-o",
            "bin",
        )
        return [dn, "bin/Test.dll"]
    if lang == "ada" and env.get("GNAT1"):
        # Use the same standalone GNAT frontend as the indexed probes. This
        # imported, pure package needs neither elaboration nor a GNAT runtime.
        write(
            "probe.adb",
            """with Uwrosv2; with Interfaces; with Interfaces.C;
function Probe return Interfaces.C.int is
 use type Interfaces.Unsigned_32;
begin
 if Uwrosv2.Wr_Abi /= 2 or else Uwrosv2.Wr_Abi /= 13 then return 1; end if;
 return 0;
end Probe;""",
        )
        write("main.c", "extern int _ada_probe(void); int main(void){return _ada_probe();}\n")
        run(
            env["GNAT1"], "-I" + env["ADA_INCLUDE"], "-I" + str(src),
            "-gnat2022", "-gnatp", "-quiet", "probe.adb", "-o", "probe.s",
        )
        run("clang-22", "main.c", "probe.s", "transfer.o", "-o", "probe")
        return [str(d / "probe")]
    if lang == "ada":
        write(
            "probe.adb",
            """with Uwrosv2;with Interfaces;
procedure Probe is
 use type Interfaces.Unsigned_32;
begin
 if Uwrosv2.Wr_Abi /= 2 or else Uwrosv2.Wr_Abi /= 13 then raise Program_Error;end if;
end Probe;""",
        )
        base = Path(env["ADA_INCLUDE"]).parent
        env.update(
            GCC_EXEC_PREFIX=str(base.parents[1]) + "/",
            ADA_INCLUDE_PATH=str(base / "adainclude"),
            ADA_OBJECTS_PATH=str(base / "adalib"),
        )
        run(
            "gnatmake-15",
            "-I" + str(src),
            "probe.adb",
            "-o",
            "probe",
            "-largs",
            "transfer.o",
            "-B/usr/lib/gcc/x86_64-linux-gnu/15/",
        )
    elif lang == "fortran":
        sys.path.insert(0, str(sdk / "src/compilers/fortran"))
        from wrf import scene_bindings

        scene_bindings(d, json.loads((sdk / "src/abi/contract.json").read_text()))
        write(
            "probe.f90",
            "program probe\nuse uwrosv2\nif(wr_abi()/=2) error stop 1\nif(wr_abi()/=13) error stop 2\nend program",
        )
        run(
            env["FC"],
            "-c",
            "-ffunction-sections",
            "-ffree-line-length-none",
            "wros_scene.f90",
            src / "uwrosv2.f90",
            "probe.f90",
        )
        run(
            "gcc-15",
            "-Wl,--gc-sections",
            "wros_scene.o",
            "uwrosv2.o",
            "probe.o",
            "transfer.o",
            "-l:libgfortran.so.5",
            "-o",
            "probe",
        )
    elif lang == "pascal":
        write(
            "probe.pas",
            "program probe;\n{$I uwrosv2_domains.inc}\nbegin\nif u2r_pas_dom_abi<>2 then halt(1);\nif u2r_pas_dom_abi<>13 then halt(2);\nend.",
        )
        run(
            env["PPCX64"],
            "-n",
            "-Fu" + env["PASCAL_RTL"],
            "-Fi" + str(src),
            "-FU.",
            "-k--gc-sections",
            "-ktransfer.o",
            "-k-lc",
            "-k-dynamic-linker",
            "-k/lib64/ld-linux-x86-64.so.2",
            "-oprobe",
            "probe.pas",
        )
    elif lang == "d":
        write("probe.d", "import uwrosv2.capability;int main(){return abi()==2 && abi()==13 ? 0:1;}")
        run("ldc2", "-I=" + str(src), "probe.d", "transfer.o", "-of=probe")
    elif lang == "nim":
        write(
            "test.nim",
            "import uwrosv2/capability\ndoAssert capability.open([1'u8],1'u32).status==22'u32\ndoAssert abi()==2'u32 and abi()==13'u32",
        )
        run(
            "nim",
            "c",
            "--nimcache:" + str(d / "cache"),
            "--path:" + str(src),
            "--passL:transfer.o",
            "--out:probe",
            "test.nim",
        )
    elif lang == "swift":
        write("main.swift", "import Bindings\nprecondition(wr_abi()==2 && wr_abi()==13)")
        swift = Path(env["SWIFT_FRONTEND"])
        libs = swift.parent.parent / "lib/swift/linux"
        options = ["-O", "-enable-experimental-feature", "Extern", "-module-cache-path", str(d / "cache")]
        run(
            swift,
            "-emit-module",
            *options,
            "-module-name",
            "Bindings",
            src / "UwRosV2.swift",
            "-o",
            "Bindings.swiftmodule",
        )
        run(swift, "-c", *options, "-module-name", "Test", "-I.", "main.swift", "-o", "test.o")
        run(
            cc,
            "-Wl,--gc-sections",
            "test.o",
            "transfer.o",
            "-L" + str(libs),
            "-lswiftCore",
            "-lswiftSwiftOnoneSupport",
            "-Wl,-rpath," + str(libs),
            "-o",
            "probe",
        )
    elif lang == "moonbit":
        mb = Path(env["MOON_HOME"])
        core = Path(env["MB_NATIVE"])
        write("main.mbt", 'fn main { if wr_abi() != 2U || wr_abi() != 13U { abort("abi") } }')
        run(
            mb / "bin/moonc",
            "build-package",
            "-target",
            "native",
            "-std-path",
            core,
            "-pkg",
            "test",
            "-is-main",
            "-o",
            "test.core",
            src / "uwrosv2.mbt",
            "main.mbt",
        )
        run(
            mb / "bin/moonc",
            "link-core",
            "-target",
            "native",
            "-main",
            "test",
            *core.rglob("*.core"),
            "test.core",
            "-o",
            "test.c",
        )
        run(
            cc,
            "-O2",
            "-ffunction-sections",
            "-Wl,--gc-sections",
            "-I" + str(mb / "include"),
            "test.c",
            "transfer.o",
            *[mb / "lib/runtime" / f for f in ("runtime.c", "env.c", "backtrace.c", "utf.c")],
            mb / "lib/libbacktrace.a",
            "-lm",
            "-o",
            "probe",
        )
    elif lang == "odin":
        write(
            "test.odin",
            'package main\nimport ros "sdk:odin"\nmain :: proc(){assert(ros.abi()==2 && ros.abi()==13)}',
        )
        run(
            Path(env["ODIN_ROOT"]) / "bin/odin",
            "build",
            "test.odin",
            "-file",
            "-collection:sdk=" + str(u),
            "-thread-count:1",
            "-build-mode:obj",
            "-out:probe.o",
        )
        run(cc, "-no-pie", "transfer.o", *d.glob("probe*.o"), "-lm", "-o", "probe")
    else:
        raise ValueError(lang)
    return exe


def guest(lang, sdk, d, env, run, write):
    u = sdk / "include/u2rosv2/universal"
    ex = sdk / "src/examples"
    wasm = d / "abi.wasm"
    if lang in ("c", "c++", "objc", "objcpp"):
        extra = []
        if lang in ("objc", "objcpp"):
            ext = "m" if lang == "objc" else "mm"
            prefix = 'extern "C" ' if ext == "mm" else ""
            source = write(
                "test." + ext,
                "#include <uwrosv2/objc/Capability.h>\n"
                + prefix
                + "void _start(void){if([UWRCapability abi]!=2)__builtin_trap();}",
            )
            lib = sdk / "lib/wasm32-wasip1/core3.0-noeh-nomte"
            extra = [
                "-Wno-error=ignored-attributes",
                "-fobjc-runtime=gnustep-2.0",
                "-fno-objc-exceptions",
                "-Xclang",
                "-fobjc-dispatch-method=legacy",
                "-I",
                u / "objc",
                "-isystem",
                sdk / "include/sysroot",
                lib / "libuwrosobjc.a",
                lib / "libobjc.a",
                lib / "libc++.a",
                lib / "libc++abi.a",
                lib / "libc.a",
                lib / "libclang_rt.builtins.a",
            ]
        else:
            x = "cpp" if lang == "c++" else "c"
            source = ex / x / ("main." + x)
        if lang in ("c++", "objcpp"):
            extra.extend(["-fno-exceptions", "-fno-rtti"])
        run(
            env["GUEST_CC"],
            "wasm32",
            "-I",
            u / "c",
            "-I",
            u / "c++",
            "-isystem",
            sdk / "include/sysroot/c",
            "-isystem",
            sdk / "include/sysroot/c/config/nomte",
            "-Wl,--export=_start",
            d / source,
            *extra,
            "-o",
            wasm,
        )
    elif lang == "wat":
        run("wat2wasm", ex / "wat/main.wat", "-o", wasm)
    elif lang == "as":
        src = sdk / "src/compilers/as"
        shutil.copytree(u / "as/uwrosv2", d / "uwrosv2")
        shutil.copyfile(src / "compile.mjs", d / "compile.mjs")
        (d / "node_modules").symlink_to(src / "compiler", target_is_directory=True)
        write(
            "input.ts",
            'import {wr_abi} from "./uwrosv2/capability"; export function _start():void{if(wr_abi()!=2) unreachable();}',
        )
        run("node", "--preserve-symlinks", "compile.mjs", "--address-bits", 32)
        (d / "result.wasm").rename(wasm)
    elif lang == "go":
        write("go.mod", "module github.com/UlteSoft/uwvm2-ros-sdk-v2\n\ngo 1.25")
        shutil.copyfile(ex / "go/main.go", d / "main.go")
        shutil.copytree(u / "go", d / "u2rosv2", ignore=shutil.ignore_patterns("go.mod"))
        env.update(
            GOOS="wasip1",
            GOARCH="wasm",
            GOTOOLCHAIN="local",
            GOTELEMETRY="off",
            GOMAXPROCS="2",
            GOPATH=str(d / "gopath"),
            GOCACHE=str(d / "cache"),
            GOTMPDIR=env["TMPDIR"],
        )
        run("go", "build", "-trimpath", "-o", wasm, ".")
    elif lang == "zig":
        shutil.copyfile(u / "zig/domains/capability.zig", d / "capability.zig")
        write(
            "test.zig",
            'const cap=@import("capability.zig");export fn _start() void{if(cap.abi()!=2) @trap();}',
        )
        env.update(ZIG_LOCAL_CACHE_DIR=str(d / "cache"), ZIG_GLOBAL_CACHE_DIR=str(d / "global"))
        run(
            env["ZIG"],
            "build-exe",
            "test.zig",
            "-target",
            "wasm32-freestanding",
            "-O",
            "ReleaseSmall",
            "-fno-entry",
            "-rdynamic",
            "-femit-bin=" + str(wasm),
        )
    elif lang == "rust":
        run(
            env["GENERIC_WRRS"],
            "--platform",
            "generic",
            "--target",
            "wasm32",
            "--no-eh",
            "--no-mte",
            "--reactor",
            ex / "rust/main.rs",
            "-o",
            wasm,
        )
    else:
        raise ValueError(lang)
    return None


def check(lang, args):
    verify_gate()
    d = args.output / lang
    d.mkdir()
    env = dict(os.environ)
    (d / "tmp").mkdir()
    env.update(TMPDIR=str(d / "tmp"), TEMP=str(d / "tmp"), TMP=str(d / "tmp"))
    row = dict(language=lang, runs={})
    with (d / "log").open("w") as log:

        def run(*command):
            print(*command, file=log, flush=True)
            subprocess.run(
                list(map(str, command)),
                cwd=d,
                env=env,
                check=True,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=150,
            )

        try:
            client = build(lang, args.sdk, d, env, run)
            wasm = args.output / "relay.wasm" if client else d / "abi.wasm"
            row.update(guest=sha(wasm), route="carrier" if client else "wasm")
            for engine in ("int", "aot"):
                responses = []
                for access, expected in [("allow", 2), ("deny", 13)]:
                    argv = [
                        "--runtime-" + engine,
                        "--runtime-compile-threads",
                        "1",
                        "--runtime-llvm-jit-cache-path",
                        "disable",
                        "--wasm-set-main-module-name",
                        "main",
                        "--ros-scene-create",
                        "robot",
                        "--ros-scene-bind",
                        "robot",
                        "main",
                    ]
                    if lang in ("objc", "objcpp"):
                        for symbol in ("capability.open", "capability.close", "capability.revoke"):
                            argv.extend(["--ros-scene-interface", "robot", symbol, "deny"])
                        argv.extend(
                            "--wasip1-single-create main --wasip1-single-enable main --wasip1-single-noinherit-system-environment main --wasip1-single-interface main clock_time_get deny".split()
                        )
                    if lang == "go":
                        from direct import go_flags

                        go = go_flags(args.sdk, wasm, engine)
                        argv.extend(go[go.index("--wasip1-single-create") : -2])
                    argv.extend(["--ros-scene-interface", "robot", "abi", access])
                    if client:
                        argv.extend(WASI)
                    proc = subprocess.run(
                        [args.runtime, *argv, "--run", wasm], cwd=d, env=env, capture_output=True, timeout=args.runtime_timeout
                    )
                    if client:
                        if proc.returncode or proc.stdout != expected.to_bytes(4, "little"):
                            raise ValueError(proc.stderr[-420:])
                        responses.append(int.from_bytes(proc.stdout, "little"))
                    elif access == "allow":
                        if proc.returncode:
                            raise ValueError(proc.stderr[-550:])
                        responses.append("success")
                    else:
                        (d / (engine + "-denied.log")).write_bytes(proc.stderr)
                        expected_error = (
                            b"panic: uwvm_ros_v2 ABI query failed" if lang == "go" else b"catch unreachable"
                        )
                        if proc.returncode == 0 or expected_error not in proc.stderr:
                            raise ValueError(
                                ("unexpected denial outcome", proc.returncode, proc.stderr[:240])
                            )
                        responses.append("guest rejected")
                if client:
                    proc = subprocess.run(
                        client,
                        cwd=d,
                        env=env,
                        input="".join(str(n) + "\n" for n in responses),
                        text=True,
                        capture_output=True,
                        timeout=60,
                    )
                    if proc.returncode or proc.stdout.splitlines() != ["abi", "abi"]:
                        raise ValueError(proc.returncode, proc.stdout[:300], proc.stderr[:600])
                row["runs"][engine] = responses
        except Exception:
            traceback.print_exc(file=log)
    print("PASS" if len(row["runs"]) == 2 else "FAIL", lang, flush=True)
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("runtime", "sdk", "output"):
        p.add_argument("--" + key, required=True, type=lambda v: Path(v).resolve())
    p.add_argument("--languages", nargs="+", choices=LANGUAGES, default=LANGUAGES)
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--runtime-timeout", type=int, default=180, help="seconds per permission and engine")
    args = p.parse_args()
    if args.runtime_timeout <= 0:
        p.error("--runtime-timeout must be positive")
    verify_gate()
    verify_output(args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    subprocess.run(["wat2wasm", "-", "-o", args.output / "relay.wasm"], input=SCENE, text=True, check=True)
    vm = sha(args.runtime)
    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(lambda lang: check(lang, args), args.languages))
    if sha(args.runtime) != vm:
        raise RuntimeError("VM changed")
    (args.output / "results.json").write_text(json.dumps(dict(vm=vm, rows=rows), indent=2) + "\n")
    return any(len(r["runs"]) != 2 for r in rows)


if __name__ == "__main__":
    sys.exit(main())
