"""High-level SDK calls using actual language clients and isolated capture receivers."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import verify_output
from run_scene_vm import verify_gate, sha
from method_clients import methods, receiver
from field_clients import DOTNET, JVM, WASM, NATIVE, TEMPLATES, compile_client, prepare

LANGS = (*WASM, *NATIVE, *DOTNET, *JVM, "moonbit")

# TeaVM normally supplies Address.ofData as an intrinsic. Preserve real array
# identity in a small JVM shim and pass it across the actual JNI boundary.
ADDRESS = """package org.teavm.interop;
public final class Address {
    public final Object buffer;
    private Address(Object src){buffer=src;}
    public static Address ofData(byte[] a){return new Address(a);}
    public static Address ofData(long[] a){return new Address(a);}
}
"""
JAVA = """import java.nio.file.*;
import java.util.*;
public class Check {
    public static void main(String[] args)throws Exception{
        System.load(args[0]);
        String root="u2rosv2.platform."+args[1]+".";
        String prefix=root+"Robot$";
        Class<?> robot=Class.forName(prefix+"RobotClient");
        Object client=robot.getConstructor(int.class,long.class).newInstance(0,0x123456789L);
        boolean kt=args[2].equals("kotlin");
        for(String line:Files.readAllLines(Path.of("calls"))){
            String[] s=line.split(" ");
            Class<?> rec=Class.forName(prefix+s[0]);
            Class<?> cls=Class.forName((kt ? root+"Kotlin" : prefix)+s[1]);
            Object c=cls.getConstructor(robot).newInstance(client);
            byte[] dst=new byte[32];
            var m=cls.getMethod(s[2]+"Io",rec,byte[].class);
            Object bad=rec.getMethod("sample").invoke(null);
            rec.getField(s[3]).setInt(bad,Integer.parseInt(s[4]));
            Object r0=m.invoke(c,bad,dst);
            long seq0=kt?(Long)cls.getMethod("getNextSeq").invoke(c):cls.getField("nextSeq").getLong(c);
            if(r0.getClass().getField("status").getInt(r0)!=22||r0.getClass().getField("written").getInt(r0)!=0||seq0!=1L)
                throw new AssertionError("invalid "+line);
            Object value=rec.getMethod("sample").invoke(null);
            Object r1=m.invoke(c,value,dst);
            long seq1=kt?(Long)cls.getMethod("getNextSeq").invoke(c):cls.getField("nextSeq").getLong(c);
            int status=r1.getClass().getField("status").getInt(r1);
            int written=r1.getClass().getField("written").getInt(r1);
            if(status!=91||written!=3||dst[0]!=79||seq1!=2L)throw new AssertionError(line+" "+status+" "+written);
        }
    }
}
"""
JNI = r"""
#include <jni.h>
static int index_;
static unsigned char src[32], dst[32];
static uint64_t wr;
static jobject out, wout;
JNIEXPORT jlong JNICALL PREFIX_addrOf(JNIEnv *env,jclass cls,jobject addr){
    jclass t=(*env)->GetObjectClass(env,addr);
    jobject a=(*env)->GetObjectField(env,addr,(*env)->GetFieldID(env,t,"buffer","Ljava/lang/Object;"));
    int i=index_++%3;
    if((*env)->GetArrayLength(env,a)!=(i==2?1:32))abort();
    if(i==0){(*env)->GetByteArrayRegion(env,a,0,32,(jbyte*)src);return (jlong)src;}
    if(i==1){out=(*env)->NewGlobalRef(env,a);return (jlong)dst;}
    wout=(*env)->NewGlobalRef(env,a);
    return (jlong)&wr;
}
#define SUBMIT(fn,r) \
 JNIEXPORT jint JNICALL fn(JNIEnv *env,jclass cls,jlong a,jint b,jlong c,jlong d,jlong e,jlong f,jlong g){ \
    jint st=check(r,a,b,c,d,e,f,g); \
    (*env)->SetByteArrayRegion(env,out,0,32,(jbyte*)dst); \
    (*env)->SetLongArrayRegion(env,wout,0,1,(jlong*)&wr); \
    (*env)->DeleteGlobalRef(env,out); \
    (*env)->DeleteGlobalRef(env,wout); \
    return st; }
SUBMIT(PREFIX_rawCommandSubmit,0)
SUBMIT(PREFIX_rawFeedbackSubmit,1)
"""
CS = r"""
using System;
using System.IO;
using System.Reflection;
using System.Linq;
using System.Runtime.InteropServices;
var asm=Assembly.LoadFrom(args[0]);
var library=NativeLibrary.Load(Path.GetFullPath("receiver.so"));
NativeLibrary.SetDllImportResolver(asm,(name,cls,path)=>name=="wros_platform" ? library : IntPtr.Zero);
Type Find(string n)=>asm.GetTypes().Single(t=>t.Name==n);
var client=Activator.CreateInstance(Find(args[1]=="visual-basic"?"VbRobotClient":"RobotClient"),0u,0x123456789UL);
foreach(string line in File.ReadLines("calls")){
    var s=line.Split(' ');
    var recType=Find(s[0]);
    var sample=recType.GetMethod("Sample").Invoke(null,null);
    object bad;
    if(args[1]=="fsharp"){
        var ctor=recType.GetConstructors()[0];
        var a=Array.ConvertAll(ctor.GetParameters(),p=>{
            var prop=recType.GetProperty(p.Name,BindingFlags.IgnoreCase|BindingFlags.Public|BindingFlags.Instance);
            return String.Equals(s[3],p.Name,StringComparison.OrdinalIgnoreCase)?int.Parse(s[4]):prop.GetValue(sample);
        });
        bad=ctor.Invoke(a);
    } else {
        bad=recType.GetMethod("Sample").Invoke(null,null);
        recType.GetField(s[3]).SetValue(bad,int.Parse(s[4]));
    }
    var cls=Find(s[1]);
    var sub=Activator.CreateInstance(cls,client);
    ulong Seq()=>args[1]=="fsharp"?(ulong)cls.GetProperty("NextSeq").GetValue(sub):(ulong)cls.GetField("NextSeq").GetValue(sub);
    byte[] dst=new byte[32];
    var badArgv=args[1]=="fsharp"?new object[]{bad,dst}:new object[]{bad,dst,0};
    var r0=cls.GetMethod(s[2]).Invoke(sub,badArgv);
    uint st0=args[1]=="fsharp"?(uint)r0.GetType().GetProperty("Item1").GetValue(r0):(uint)r0;
    int wr0=args[1]=="fsharp"?(int)r0.GetType().GetProperty("Item2").GetValue(r0):(int)badArgv[2];
    if(st0!=22u || wr0!=0 || Seq()!=1UL)throw new Exception("invalid "+line+" "+st0);
    var argv=args[1]=="fsharp"?new object[]{sample,dst}:new object[]{sample,dst,0};
    var result=cls.GetMethod(s[2]).Invoke(sub,argv);
    uint status=args[1]=="fsharp" ? (uint)result.GetType().GetProperty("Item1").GetValue(result):(uint)result;
    int written=args[1]=="fsharp" ? (int)result.GetType().GetProperty("Item2").GetValue(result):(int)argv[2];
    if(status!=91u || written!=3 || dst[0]!=79 || dst[1]!=75 || dst[2]!=33 || Seq()!=2UL)throw new Exception(line+" "+status);
}
"""
# Only WASI initialization and the two SDK submission imports are provided.
# Input bytes and the module identifier are checked before acknowledging.
NODE = r"""
const fs=require("node:fs"),{WASI}=require("node:wasi");
const wasi=new WASI({version:"preview1",args:[],env:{},preopens:{},returnOnExit:true});
const moduleId=process.argv[2],expected=JSON.parse(fs.readFileSync("expected.json"));
let count=0,vm;
function receiver(route){return (key,mem,p,n,d,cap,wr)=>{
    const bytes=new Uint8Array(vm.exports.memory.buffer);
    if(key!==0x123456789n||mem!==0||n!==32n||cap!==32n)throw new Error("ABI");
    const record=expected[count++];
    if(route!==record[0]||Buffer.from(bytes.slice(Number(p),Number(p+n))).toString("hex")!==record[1])throw new Error("request");
    bytes[Number(d)]=79;
    new DataView(bytes.buffer).setBigUint64(Number(wr),3n,true);
    return 91;
};}
const imports={wasi_snapshot_preview1:wasi.wasiImport,[moduleId]:{
    "command.submit":receiver("command"),"feedback.submit":receiver("feedback")
}};
const wasm=new WebAssembly.Module(fs.readFileSync("probe.wasm"));
for(const i of WebAssembly.Module.imports(wasm)){
    if(i.kind!=="function")throw new Error(i.name);
    const o=(imports[i.module]??={});
    if(!o[i.name])o[i.name]=()=>{throw new Error("unexpected import "+i.name);};
}
vm=new WebAssembly.Instance(wasm,imports);
if(process.argv[3]==="go"){
    if(wasi.start(vm)!==0)throw new Error("WASI");
}else vm.exports._start();
if(count!==4)throw new Error("calls "+count);
"""


def source(t, entry):
    begin, end = {
        "rust": (
            """#![no_std]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! { wros_runtime::abort() }
#[unsafe(no_mangle)]
pub extern "C" fn _start(){
let client=wros_robot::RobotClient::new(0,0x123456789);""",
            "}",
        ),
        "go": (
            'package main\nimport robot "github.com/UlteSoft/uwvm2-ros-sdk-v2/'
            + entry["platform"]
            + '/robot"\nfunc main(){\nc:=robot.NewClient(0,0x123456789)',
            "}",
        ),
        "zig": (
            'const r=@import("robot.zig");\nexport fn _start() void {\nconst c=r.RobotClient.init(0,0x123456789);',
            "}",
        ),
        "as": (
            'import * as r from "./uwrosv2/robot";\nexport function _start(): void {\nconst c=new r.RobotClient(0,0x123456789);',
            "}",
        ),
        "odin": (
            'package main\nimport r "sdk:'
            + entry["platform"]
            + '/odin"\nmain :: proc() {\nc:=r.client_init(0,0x123456789)',
            "}",
        ),
        "nim": ("import wros_platform_robot\nlet c=initRobotClient(0,0x123456789'u64)", ""),
        "d": (
            "import uwrosv2."
            + entry["ident"]
            + ".robot;\nint main(){RobotClient c; c.capability=0x123456789UL;",
            "return 0; }",
        ),
        "moonbit": ("fn main {", "}"),
    }[t]
    lines = [begin]
    for i, (s, fields, b) in enumerate(methods(entry)):
        r = s["record_name"]
        sub = s["class_name"]
        f = s["method_camel"]
        f0 = fields[0]
        seqbytes = list(struct.pack("<Q", 1) + b)
        lines.append(
            {
                "go": f"""{{
 var dst [32]byte
 sub:=robot.New{sub}(c)
 bad:=robot.Sample{r}(); bad.{f0["pascal"]}={f0["invalid"]}
 if n0,st0:=sub.{s["method_pascal"]}(bad,dst[:]); st0!=22 || n0!=0 || sub.NextSeq!=1 {{panic("invalid")}}
 n,status:=sub.{s["method_pascal"]}(robot.Sample{r}(),dst[:])
 if status!=91 || n!=3 || dst[0]!=79 || sub.NextSeq!=2 {{panic("method")}}
}}""",
                "as": f"{{const s=new r.{sub}(c); const dst=new Uint8Array(32); const bad=r.{r}.sample(); bad.{f0['camel']}={f0['invalid']}; const r0=s.{f}Io(bad,dst); if(r0.status!=22||r0.written!=0||s.nextSeq!=1)unreachable(); const res=s.{f}Io(r.{r}.sample(),dst); if(res.status!=91||res.written!=3||dst[0]!=79||s.nextSeq!=2)unreachable();}}",
                "zig": f"{{ var s=r.{sub}.init(c); var dst:[32]u8=undefined; const r0=s.{f}Io(r.{r}.invalidSample(),&dst); if(r0.status!=22 or r0.written!=0 or s.next_seq!=1) @trap(); const res=s.{f}Io(r.{r}.sample(),&dst); if (res.status!=91 or res.written!=3 or dst[0]!=79 or s.next_seq!=2) @trap(); }}",
                "rust": f"{{let mut s=wros_robot::{sub}::new(client);let mut dst=[0;32];let r0=s.{s['method_snake']}_io(&wros_robot::{r}::invalid_sample(),&mut dst);assert!(r0.status==22 && r0.written==0 && s.next_seq==1);let res=s.{s['method_snake']}_io(&wros_robot::{r}::sample(),&mut dst);assert!(res.status==91 && res.written==3 && dst[0]==79 && s.next_seq==2);}}",
                "d": f"{{auto s={sub}(c);auto bad={r}.sample(); bad.{f0['camel']}={f0['invalid']}; ubyte[32] dst; ulong n=9; if(s.{f}(bad,dst[],n)!=22||n!=0||s.nextSeq!=1)return 1; auto rec={r}.sample(); if(s.{f}(rec,dst[],n)!=91||n!=3||dst[0]!=79||s.nextSeq!=2)return 1;}}",
                "odin": f"""{{
 s:=r.{s["snake"]}_init(c)
 dst:[32]u8
 bad:=r.{s["record_snake"]}_sample(); bad.{f0["snake"]}={f0["invalid"]}
 n0,st0:=r.{s["snake"]}_{s["method_snake"]}(&s,bad,dst[:])
 if st0!=22 || n0!=0 || s.next_seq!=1 do panic("invalid")
 n,status:=r.{s["snake"]}_{s["method_snake"]}(&s,r.{s["record_snake"]}_sample(),dst[:])
 if status!=91 || n!=3 || dst[0]!=79 || s.next_seq!=2 do panic("method")
}}""",
                "nim": f"""block:
  var s=init{sub}(c)
  var dst:array[32,byte]
  var n:uint64=9
  var bad = sample{r}(); bad.{f0["camel"]} = {f0["invalid"]}'i32
  if s.{f}(bad,dst,n)!=22 or n!=0 or s.nextSeq!=1: quit(1)
  if s.{f}(sample{r}(),dst,n)!=91 or n!=3 or dst[0]!=79 or s.nextSeq!=2: quit(1)""",
                "moonbit": f"""let c{i} = {sub}::new()
let bad{i} = {{ ..{r}::sample(), {f0["snake"]}: {f0["invalid"]} }}
if c{i}.{s["method_snake"]}_submit(bad{i}, 0x123456789UL, 1U, fn(_o,_c,_m,_p) {{ abort("invalid") }}) != (22, []) {{ abort("reject") }}
if c{i}.{s["method_snake"]}({r}::sample()) != Some({seqbytes}) {{ abort("request") }}
let reply{i} = c{i}.{s["method_snake"]}_submit({r}::sample(), 0x123456789UL, 1U,
  fn(op,cap,mem,packet) {{
    if op != "{entry["ident"]}.{s["route_kind"]}.submit" || cap != 0x123456789UL || mem != 1U {{ abort("route") }}
    (91, [79, 75, 33, ..packet])
  }})
if reply{i} != (91, [79, 75, 33, ..{list(struct.pack("<Q", 2) + b)}]) {{ abort("transport") }}""",
            }[t]
        )
    return "\n".join([*lines, end, ""])


def compile_moonbit(d, platform, env, run):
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
        *(platform / "moonbit").glob("*.mbt"),
        "main.mbt",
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
        "clang-22",
        "-O2",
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
    run(d / "probe")


def run_job(args, entry, t):
    verify_gate()
    name = entry["platform"]
    ident = entry["ident"]
    platform = args.sdk / "include/u2rosv2/platform" / name
    clients = args.clients / name / "clients" / t
    d = args.output / name / t
    tmp = d / "tmp"
    tmp.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ, TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))

    def write(f, data):
        (d / f).write_text(data + "\n")
        return d / f

    def run(*cmd):
        with (d / "log").open("a") as log:
            print(*cmd, file=log, flush=True)
            subprocess.run(
                cmd, cwd=d, env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL, timeout=300, check=True
            )

    row = dict(
        platform=name,
        language=t,
        bindings={
            str(f.relative_to(platform)): sha(f) for f in sorted((platform / t).rglob("*")) if f.is_file()
        },
        methods=[s["class_name"] + "." + s["method_snake"] for s, _, _ in methods(entry)],
    )
    receiver_obj = None
    try:
        if t in (*NATIVE, *DOTNET, *JVM):
            c = receiver(entry, t)
            if t in JVM:
                jni = Path(shutil.which("javac")).resolve().parents[1] / "include"
                c += JNI.replace("PREFIX", "Java_u2rosv2_platform_" + ident.replace("_", "_1") + "_Robot")
                run(
                    "clang-22",
                    "-fPIC",
                    "-shared",
                    "-I" + str(jni),
                    "-I" + str(jni / "linux"),
                    write("capture.c", c),
                    "-o",
                    "receiver.so",
                )
            elif t in DOTNET:
                c = c.replace(f"u2ros_{ident}_", f"wros_plat_{ident}_")
                c = c.replace("*(unsigned char*)dst=79;", 'memcpy((void*)dst,"OK!",3);')
                run("clang-22", "-fPIC", "-shared", write("capture.c", c), "-o", "receiver.so")
            else:
                if t == "odin":
                    for route in ("command", "feedback"):
                        sym = f"u2ros_{ident}_{route}_submit"
                        c = (
                            f'uint32_t {sym}(uint64_t,uint32_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t) __asm__("{route}.submit");\n'
                            + c
                        )
                    c = "#include <stdint.h>\n" + c
                else:
                    c = c.replace(f"u2ros_{ident}_", f"uwrosv2_{t}_plat_{ident}_")
                receiver_obj = d / "capture.o"
                run("clang-22", "-O2", "-c", write("capture.c", c), "-o", receiver_obj)
        if t in (*JVM, *DOTNET):
            key = "method_camel" if t in JVM else "method_pascal"
            fkey = "camel" if t in JVM else "pascal"
            write(
                "calls",
                "\n".join(
                    f"{s['record_name']} {s['class_name']} {s[key]} {fields[0][fkey]} {fields[0]['invalid']}"
                    for s, fields, _ in methods(entry)
                ),
            )
            if t in JVM:
                cp = os.pathsep.join(
                    map(str, [args.output, clients, clients / "probe.jar", env["TEAVM_JAR"]])
                )
                run("java", "-cp", cp, "Check", d / "receiver.so", ident, t)
            else:
                run(
                    Path(env["DOTNET_ROOT"]) / "dotnet",
                    args.output / "bin/Check.dll",
                    clients / "bin/Probe.dll",
                    t,
                )
            row["binary"] = sha(d / "receiver.so")
        elif t == "moonbit":
            write("main.mbt", source(t, entry))
            compile_moonbit(d, platform, env, run)
            row["binary"] = sha(d / "probe")
        else:
            filename = TEMPLATES[t][0]
            binary = d / "probe.wasm"
            write(filename, source(t, entry))
            compile_client(args, name, t, d, tmp, platform, clients, env, filename, binary, run, receiver_obj)
            if t in WASM:
                write(
                    "expected.json",
                    json.dumps(
                        [[s["route_kind"], (struct.pack("<Q", 1) + b).hex()] for s, _, b in methods(entry)]
                    ),
                )
                run("node", args.output / "capture.cjs", entry["extension_module"], t)
                row["guest"] = sha(binary)
            else:
                run(d / "probe")
                row["binary"] = sha(d / "probe")
        print("PASS", name, t, flush=True)
        return row
    except Exception:
        (d / "failure").write_text(traceback.format_exc())
        print("FAIL", name, t, flush=True)
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ["sdk", "output", "prefixes", "clients"]:
        p.add_argument("--" + k, type=lambda v: Path(v).resolve(), required=True)
    p.add_argument("--platform", nargs="+")
    p.add_argument("--languages", choices=LANGS, nargs="+", default=LANGS)
    p.add_argument("--jobs", type=int, default=4)
    args = p.parse_args()
    verify_gate()
    verify_output(args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "capture.cjs").write_text(NODE)
    if set(JVM).intersection(args.languages):
        (args.output / "Check.java").write_text(JAVA)
        (args.output / "Address.java").write_text(ADDRESS)
        subprocess.run(
            ["javac", "-d", ".", "Check.java", "Address.java"], cwd=args.output, check=True, timeout=180
        )
    if set(DOTNET).intersection(args.languages):
        prepare(args, cs=CS, jvm=False)
    path = args.sdk / "src/platform/platform_contracts.json"
    data = json.loads(path.read_text())["platforms"]
    tasks = [(data[p], t) for p in (args.platform or data) for t in args.languages]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(lambda x: run_job(args, *x), tasks))
    if not all(rows):
        raise SystemExit("method failures")
    (args.output / "typed.json").write_text(json.dumps(dict(contracts=sha(path), rows=rows), indent=2) + "\n")


if __name__ == "__main__":
    main()
