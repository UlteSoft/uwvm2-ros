"""Exercise high-level record codecs and edits against independent frame bytes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path

from as_toolchain import stage_compiler
import shutil
import subprocess
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from observation_cases import edits
from direct import go_flags
from relay import verify_output
from run_scene_vm import verify_gate, sha
from run_ros_sdk_matrix import ENGINES, flags

WASM = ("as", "rust", "go", "zig")
JVM = ("java", "kotlin")
DOTNET = ("csharp", "visual-basic", "fsharp")
NATIVE = ("nim", "d", "odin")
LANGS = (*WASM, *JVM, *DOTNET, *NATIVE)

# Keep the comparison outside the wrapper. Use the compiled SDK classes from
# the indexed run, including the Kotlin client and F# option handling.
JAVA = """
import java.nio.file.*;
import java.util.*;
public class FieldCheck {
    public static void main(String[] args) throws Exception {
        var robot = Class.forName(args[0]+".Robot$ObservationRecord");
        boolean kt=args[1].equals("kotlin");
        var cls=kt ? Class.forName(args[0]+".KotlinRobotClient") : robot;
        var client=kt ? cls.getConstructor().newInstance() : null;
        var decode=cls.getMethod(kt ? "decodeObservation":"decode",byte[].class);
        var enc=kt ? cls.getMethod("encodeObservation",robot,byte[].class) : cls.getMethod("encode",byte[].class);
        for(String line : Files.readAllLines(Path.of("pairs"))) {
            String[] s=line.split(" ");
            byte[] raw=HexFormat.of().parseHex(s[0]), want=HexFormat.of().parseHex(s[1]);
            Object rec=decode.invoke(client,raw);
            Arrays.fill(raw, (byte)0);
            if(s.length==4) {
                var field=robot.getField(s[2]);
                int x=Integer.parseInt(s[3]);
                if(field.getType()==boolean.class) field.setBoolean(rec,x!=0);
                else field.set(rec,Byte.valueOf((byte)x));
            }
            byte[] out=new byte[want.length];
            int n=(Integer)(kt ? enc.invoke(client,rec,out):enc.invoke(rec,out));
            if(n!=want.length || !Arrays.equals(out,want)) throw new AssertionError(line);
        }
    }
}
"""
CS = """
using System;
using System.IO;
using System.Reflection;
var assembly=Assembly.LoadFrom(args[0]);
var (type,d,e)=args[1] switch {
    "fsharp"=>("UwRosV2.PlatformRobot","decodeObservation","encodeObservation"),
    "visual-basic"=>("UwRosV2VbRobot","DecodeObservation","EncodeObservation"),
    "csharp"=>("UwRosV2.Platform.ObservationRecord","Decode","Encode"),
    _=>throw new ArgumentException()
};
var robot=assembly.GetType(type,true);
foreach(var line in File.ReadLines("pairs")){
    var s=line.Split(' ');
    var raw=Convert.FromHexString(s[0]);
    var want=Convert.FromHexString(s[1]);
    var rec=robot.GetMethod(d).Invoke(null,new object[]{raw});
    if(args[1]=="fsharp")rec=rec.GetType().GetProperty("Value").GetValue(rec);
    Array.Clear(raw);
    if(s.Length==4) {
        var t=rec.GetType();
        if(args[1]=="fsharp"){
            var ctor=t.GetConstructors()[0];
            var a=Array.ConvertAll(ctor.GetParameters(),p => {
                var prop=t.GetProperty(p.Name,BindingFlags.IgnoreCase|BindingFlags.Public|BindingFlags.Instance);
                return String.Equals(s[2],p.Name,StringComparison.OrdinalIgnoreCase)
                    ? Convert.ChangeType(int.Parse(s[3]),p.ParameterType) : prop.GetValue(rec);
            });
            rec=ctor.Invoke(a);
        } else {
            var field=t.GetField(s[2]);
            if(field!=null)field.SetValue(rec,Convert.ChangeType(int.Parse(s[3]),field.FieldType));
            else {
                var prop=t.GetProperty(s[2]);
                prop.SetValue(rec,Convert.ChangeType(int.Parse(s[3]),prop.PropertyType));
            }
        }
    }
    var dst=new byte[want.Length];
    var enc=robot.GetMethod(e);
    int n=(int)(enc.IsStatic ? enc.Invoke(null,new object[]{rec,dst}) : enc.Invoke(rec,new object[]{dst}));
    if(n!=want.Length || !dst.AsSpan().SequenceEqual(want))throw new Exception(line);
}
"""

# Each program consumes every variant, not just the SDK's sample constructor.
TEMPLATES = {
    "nim": (
        "probe.nim",
        """import wros_platform_robot
@
""",
        """block:
  let src: array[N, byte] = [INPUT]
  let expected: array[M, byte] = [OUTPUT]
  var rec: ObservationRecord
  var dst: array[M, byte]
  if not decodeObservation(src,rec): quit(1)
  EDIT
  if encodeObservation(rec,dst)!=M or dst!=expected: quit(1)
""",
    ),
    "d": (
        "probe.d",
        """import uwrosv2.IDENT.robot;
int main(){
@
return 0;
}
""",
        """{
ubyte[N] src=[INPUT]; ubyte[M] want=[OUTPUT], dst;
ObservationRecord rec;
if (!ObservationRecord.decode(src,rec)) return 1;
EDIT
if (rec.encode(dst)!=M || dst!=want) return 1;
}
""",
    ),
    "odin": (
        "probe.odin",
        """package main
import robot "sdk:PLATFORM/odin"
main :: proc() {
@
}
""",
        """{
 src := [N]u8{INPUT}
 want := [M]u8{OUTPUT}
 dst: [M]u8
 rec,decoded := robot.observation_decode(src[:])
 EDIT
 n,ok := robot.observation_encode(rec,dst[:])
 if !decoded || !ok || n!=M || dst!=want { panic("projection") }
}
""",
    ),
    "zig": (
        "probe.zig",
        """const Obs = @import("robot.zig").ObservationRecord;
export fn _start() void {
@
}
""",
        """{
 const src = [_]u8{INPUT};
 const want = [_]u8{OUTPUT};
 var dst: [M]u8 = undefined;
 MUT rec = Obs.decode(&src) orelse @trap();
 EDIT
 if ((rec.encode(&dst) orelse @trap()) != M or !@import("std").mem.eql(u8,&dst,&want)) @trap();
}
""",
    ),
    "rust": (
        "probe.rs",
        """#![no_std]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! { wros_runtime::abort() }
#[unsafe(no_mangle)]
pub extern "C" fn _start(){
@
}
""",
        """{
 let MUT rec=wros_robot::ObservationRecord::decode(&[INPUT]).unwrap();
 EDIT
 let mut dst=[0;M];
 if rec.encode(&mut dst)!=Some(M) || dst!=[OUTPUT] { wros_runtime::abort() }
}
""",
    ),
    "go": (
        "probe.go",
        """package main
import robot "github.com/UlteSoft/uwvm2-ros-sdk-v2/PLATFORM/robot"
func main(){
@
}
""",
        """{
 rec,decoded := robot.DecodeObservation([]byte{INPUT})
 EDIT
 var dst [M]byte
 n,ok := rec.Encode(dst[:])
 if !decoded || !ok || n!=M || dst!=([M]byte{OUTPUT}) { panic("projection") }
}
""",
    ),
    "as": (
        "input.ts",
        """import { ObservationRecord } from "./uwrosv2/robot";
function probe(src: u8[], want: u8[], edit: i32): void {
 const a=new Uint8Array(src.length);
 for(let i=0;i<src.length;i++)a[i]=src[i];
 const decoded=ObservationRecord.decode(a);
 const out=new Uint8Array(want.length);
 if (!decoded) unreachable();
 const rec=decoded!;
 EDITS
 if (rec.encode(out)!=want.length) unreachable();
 for(let i=0;i<want.length;i++) if(out[i]!=want[i])unreachable();
}
export function _start(): void {
@
}
""",
        """probe([INPUT],[OUTPUT],SLOT);
""",
    ),
}


def prepare(args, cs=CS, jvm=True):
    d = args.output
    if jvm and set(JVM).intersection(args.languages):
        (d / "FieldCheck.java").write_text(JAVA)
        subprocess.run(["javac", "FieldCheck.java"], cwd=d, check=True, timeout=60)
    if set(DOTNET).intersection(args.languages):
        (d / "Check.cs").write_text(cs)
        (d / "Check.csproj").write_text("""<Project Sdk="Microsoft.NET.Sdk">
<PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework>
<NuGetAudit>false</NuGetAudit></PropertyGroup></Project>""")
        (d / "NuGet.Config").write_text(
            "<configuration><packageSources><clear/></packageSources></configuration>"
        )
        subprocess.run(
            [
                Path(os.environ["DOTNET_ROOT"]) / "dotnet",
                "build",
                "--disable-build-servers",
                "-p:UseSharedCompilation=false",
                "Check.csproj",
                "-o",
                "bin",
            ],
            cwd=d,
            check=True,
            timeout=120,
        )


def compile_client(args, name, lang, d, tmp, platform, clients, env, filename, binary, run, receiver=None):
    if lang == "nim":
        run(
            "nim",
            "c",
            "--nimcache:cache",
            "--path:" + str(platform / "nim"),
            "--passL:" + str(receiver or clients / "bridge.o"),
            "-o:probe",
            filename,
        )
    elif lang == "d":
        run(
            "ldc2",
            "-i",
            "-L--gc-sections",
            "-I=" + str(platform / "d"),
            "-of=probe",
            filename,
            receiver or clients / "bridge.o",
        )
    elif lang == "odin":
        run(
            Path(env["ODIN_ROOT"]) / "bin/odin",
            "build",
            filename,
            "-file",
            "-collection:sdk=" + str(platform.parent),
            "-thread-count:1",
            "-build-mode:obj",
            "-out:probe.o",
        )
        run(
            "clang-22",
            "-no-pie",
            *d.glob("probe-*.o"),
            *([receiver] if receiver else []),
            "-lm",
            "-o",
            "probe",
        )
    elif lang == "zig":
        shutil.copyfile(platform / "zig/robot.zig", d / "robot.zig")
        env.update(ZIG_LOCAL_CACHE_DIR=str(d / "cache"), ZIG_GLOBAL_CACHE_DIR=str(args.output / "zig-cache"))
        run(
            env["ZIG"],
            "build-exe",
            filename,
            "-target",
            "wasm32-freestanding",
            "-O",
            "ReleaseSmall",
            "-fno-entry",
            "-rdynamic",
            "-femit-bin=" + str(binary),
        )
    elif lang == "as":
        src = args.sdk / "src/compilers/as"
        stage_compiler(src, d)
        shutil.copytree(platform / "as", d / "uwrosv2")
        run("node", "--preserve-symlinks", "compile.mjs", "--address-bits", "32")
        (d / "result.wasm").rename(binary)
    elif lang == "go":
        shutil.copyfile(clients / "go.mod", d / "go.mod")
        for part in ("robot", "observation"):
            shutil.copytree(platform / "go" / part, d / name / part)
        env.update(
            GOOS="wasip1",
            GOARCH="wasm",
            GOTOOLCHAIN="local",
            GOTELEMETRY="off",
            GOMAXPROCS="2",
            GOPATH=str(d / "gopath"),
            GOCACHE=str(args.output / "go-cache"),
            GOTMPDIR=str(tmp),
            GOPROXY="off",
        )
        run("go", "build", "-trimpath", "-o", binary, ".")
    elif lang == "rust":
        run(
            args.prefixes / name / "bin/wrrs",
            "--platform",
            name,
            "--no-eh",
            "--target",
            "wasm32",
            "--no-mte",
            "--reactor",
            d / filename,
            "-o",
            binary,
        )


def execute(args, entry, pairs, lang):
    verify_gate()
    name = entry["platform"]
    d = args.output / name / lang
    tmp = d / "tmp"
    tmp.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ, TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))
    clients = args.clients / name / "clients" / lang
    platform = args.sdk / "include/u2rosv2/platform" / name
    module = entry["extension_module"]
    changes = list(edits(entry["observation"], pairs[-1][0]))
    info = dict(
        platform=name, language=lang, cases=len(pairs), edits=len(changes), lossless=True, passed=False
    )
    trials = [(a, b, None) for a, b in pairs] + [(pairs[-1][0], e.expected, e) for e in changes]
    from contracts_loader import pascal_case, safe_field_name

    def field(e):
        if lang == "go":
            return "".join(x.capitalize() for x in e.name.split("_"))
        if lang in DOTNET:
            return pascal_case(e.name)
        return safe_field_name("java" if lang in JVM else lang, e.name)

    def assignment(e):
        if not e or lang == "as":
            return ""
        t = entry["observation"]["readings"][e.index]["field_type"]
        value = str(e.value)
        if t == "bool":
            value = "true" if e.value else "false"
        elif t.startswith("f") and lang in ("rust", "nim"):
            value += ".0"
        return f"rec.{field(e)} = {value}" + (";" if lang in ("d", "zig", "rust") else "")

    def run(*cmd):
        with (d / "log").open("a") as f:
            print(*cmd, file=f, flush=True)
            subprocess.run(
                cmd,
                cwd=d,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=subprocess.STDOUT,
                check=True,
                timeout=args.runtime_timeout if cmd[0] == args.runtime else 120,
            )

    try:
        if lang in (*JVM, *DOTNET):
            (d / "pairs").write_text(
                "".join(
                    f"{a.hex()} {b.hex()}" + (f" {field(e)} {e.value}" if e else "") + "\n"
                    for a, b, e in trials
                )
            )
            if lang in JVM:
                cp = os.pathsep.join(
                    [str(args.output), str(clients), str(clients / "probe.jar"), env["TEAVM_JAR"]]
                )
                run("java", "-cp", cp, "FieldCheck", "u2rosv2.platform." + entry["ident"], lang)
            else:
                run(
                    Path(env["DOTNET_ROOT"]) / "dotnet",
                    args.output / "bin/Check.dll",
                    clients / "bin/Probe.dll",
                    lang,
                )
        else:
            filename, template, check = TEMPLATES[lang]

            def literal(buf):
                return ",".join(str(b) + ("'u8" if lang == "nim" else "") for b in buf)

            if lang == "as":
                assignments = []
                for e in changes:
                    t = entry["observation"]["readings"][e.index]["field_type"]
                    value = ("true" if e.value else "false") if t == "bool" else str(e.value)
                    assignments.append(f"if (edit == {e.index}) rec.{field(e)} = {value};")
                template = template.replace("EDITS", "\n ".join(assignments))
            code = "".join(
                check.replace("INPUT", literal(a))
                .replace("OUTPUT", literal(b))
                .replace("[N]", f"[{len(a)}]")
                .replace("[N,", f"[{len(a)},")
                .replace("MUT", ("var" if e else "const") if lang == "zig" else ("mut" if e else ""))
                .replace("M", str(len(b)))
                .replace("EDIT", assignment(e))
                .replace("SLOT", str(e.index if e else -1))
                for a, b, e in trials
            )
            (d / filename).write_text(
                template.replace("IDENT", entry["ident"])
                .replace("PLATFORM", name)
                .replace("\n@\n", "\n" + code + "\n")
            )
            binary = d / "probe.wasm"
            compile_client(args, name, lang, d, tmp, platform, clients, env, filename, binary, run)
            if lang in WASM:
                info.update(guest=sha(binary), engines=[])
                for e in ENGINES:
                    argv = go_flags(args.sdk, binary, e, module) if lang == "go" else flags(module, binary, e)
                    run(args.runtime, *argv)
                    info["engines"].append(e)
            else:
                run(d / "probe")
        info["passed"] = True
    except Exception:
        (d / "failure").write_text(traceback.format_exc())
    print("PASS" if info["passed"] else "FAIL", name, lang, flush=True)
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("sdk", "runtime", "output", "clients", "reference", "prefixes"):
        parser.add_argument("--" + key, type=lambda v: Path(v).resolve(), required=True)
    parser.add_argument("--languages", nargs="+", choices=LANGS, default=LANGS)
    parser.add_argument("--platforms", nargs="+")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--runtime-timeout", type=int, default=120,
                        help="VM deadline per engine, in seconds. Build deadlines are unchanged.")
    args = parser.parse_args()
    if args.runtime_timeout <= 0:
        parser.error("--runtime-timeout must be positive")
    verify_gate()
    verify_output(args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    vm = sha(args.runtime)
    prepare(args)
    ref = args.reference / "report.json"
    report = json.loads(ref.read_text())
    contracts = args.sdk / "src/platform/platform_contracts.json"
    if report["failed"] or report["contracts"] != sha(contracts):
        raise ValueError(ref)
    data = json.loads(contracts.read_text())["platforms"]
    sys.path.insert(0, str(args.sdk / "src/platform"))
    work = []
    for row in report["rows"]:
        p = row["platform"]
        if args.platforms and p not in args.platforms:
            continue
        raw = [bytes.fromhex(s) for s in json.loads((args.reference / (p + ".vectors.json")).read_text())]
        inputs = [row["sample"], *[x["input"] for x in row["fields"]]]
        if [hashlib.sha256(buf).hexdigest() for buf in raw] != inputs:
            raise ValueError((p, "fixture hash"))
        raw += [bytes.fromhex(x) for x in row["extra_frames"]]
        pairs = [(buf, buf) for buf in raw]
        work.extend((args, data[p], pairs, l) for l in args.languages)
    if not work or (args.platforms and set(args.platforms) - data.keys()):
        parser.error("empty or unknown selection")
    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(lambda job: execute(*job), work))
    if vm != sha(args.runtime):
        raise RuntimeError("VM changed")
    (args.output / "results.json").write_text(
        json.dumps(dict(vm=vm, reference=sha(ref), runtime_timeout=args.runtime_timeout, rows=rows), indent=2) + "\n"
    )
    return any(not r["passed"] for r in rows)


if __name__ == "__main__":
    sys.exit(main())
