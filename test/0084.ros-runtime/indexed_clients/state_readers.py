"""Generate native SDK reader checks from the actual output of state_corpus.py."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import LANGUAGES
from relay import verify_output
from run_scene_vm import verify_gate

# Each template contains a complete client. Expand the middle fragment once
# per VM output. Check a field selected by the wire format, and a foreign ID.
TEMPLATES = {
    "ada": (
        "verify.adb",
        """with Wros_State; use Wros_State;
with Interfaces.C;
procedure Verify is
    use type Interfaces.C.double;
begin
@
declare
  B : constant Bytes := (#DATA);
  V : constant Interfaces.C.double := Read (B, #BAD, Kind);
begin
  if Read (B, #PID, Kind) /= #K.0 or else Read (B, #PID, #FIELD) /= #VALUE.0 or else V = V
    then raise Program_Error; end if;
end;
@
end Verify;""",
    ),
    "fortran": (
        "test.f90",
        """program verify
 use wros_state
 use ieee_arithmetic
 implicit none
@
 block
 integer(c_int8_t) :: b(#SIZE)
 b = [#SIGNED]
 if (read_state(b,#PID_c_int64_t,field_kind)/=#K) error stop 1
 if (read_state(b,#PID_c_int64_t,field_#FIELD)/=#VALUE) error stop 2
 if (.not.ieee_is_nan(read_state(b,#BAD_c_int64_t,field_kind))) error stop 3
 end block
@
end program""",
    ),
    "d": (
        "test.d",
        """import wros_state;
import std.math : isNaN;
void main(){
@
{
 ubyte[] b = [#DATA];
 assert(readState(b,#PIDu,Field.kind)==#K);
 assert(readState(b,#PIDu,Field.#FIELD)==#VALUE);
 assert(isNaN(readState(b,#BADu,Field.kind)));
}
@
}""",
    ),
    "pascal": (
        "verify.pas",
        """program verify;
uses wros_state;
@
procedure test#ID;
const b:array[1..#SIZE] of byte=(#DATA);
var v:double; bits:qword;
begin
 if ReadState(b,#PID,FieldKind) <> #K then halt(1);
 if ReadState(b,#PID,Field#CAMEL) <> #VALUE then halt(2);
 v:=ReadState(b,#BAD,FieldKind);
 Move(v,bits,8);
 if ((bits and $7ff0000000000000)<>$7ff0000000000000) or ((bits and $000fffffffffffff)=0) then halt(3);
end;
@
begin
#PROCEDURES
end.""",
    ),
    "odin": (
        "main.odin",
        """package robot_state
main :: proc() {
@
{
 b := [?]u8{#DATA}
 assert(read_state(b[:],#PID,.Kind)==#K)
 assert(read_state(b[:],#PID,.#CAMEL)==#VALUE)
 v := read_state(b[:],#BAD,.Kind)
 assert(v!=v)
}
@
}""",
    ),
    "go": (
        "main.go",
        """package main
import st "wros/robot_state"
func main() {
@
{
 b:=[]byte{#DATA}
 if k,ok:=st.ReadState(b,#PID,st.Kind,0,0);!ok||k!=#K {panic("kind")}
 if v,ok:=st.ReadState(b,#PID,st.#CAMEL,0,0);!ok||v!=#VALUE {panic("field")}
 if _,ok:=st.ReadState(b,#BAD,st.Kind,0,0);ok {panic("profile")}
}
@
}""",
    ),
    "swift": (
        "main.swift",
        """func verify(_ hex:String, _ p:UInt32, _ field:StateField, _ k:Double, _ n:Double) {
 let b=Array(hex.utf8)
 let data = stride(from:0,to:b.count,by:2).map { i -> UInt8 in
   UInt8(String(decoding:b[i...(i+1)],as:UTF8.self),radix:16)!
 }
 precondition(readState(data,profile:p,field:.kind)==k)
 precondition(readState(data,profile:p,field:field)==n)
 precondition(readState(data,profile:p ^ 1,field:.kind).isNaN)
}
@
verify("#HEX", #PID, .#FIELD, #K, #VALUE)
@
""",
    ),
    "nim": (
        "verify.nim",
        """import wros_state
@
block:
  let b=[#NIM]
  doAssert readState(b,#PID'u32,sfKind)==#K.0
  doAssert readState(b,#PID'u32,sf#CAMEL)==#VALUE.0
  let v=readState(b,#BAD'u32,sfKind)
  doAssert v != v
@
""",
    ),
    "zig": (
        "verify.zig",
        """const st=@@import("root.zig");
pub fn main() void {
@
{
 const b=[_]u8{#DATA};
 if (st.readState(&b,#PID,.kind,0,0).? != #K) @@trap();
 if (st.readState(&b,#PID,.#FIELD,0,0).? != #VALUE) @@trap();
 if (st.readState(&b,#BAD,.kind,0,0)!=null) @@trap();
}
@
}""",
    ),
    "moonbit": (
        "main.mbt",
        """fn check_input(b : Bytes, p : UInt, k : Double, f : UInt, n : Double, bad : UInt) -> Unit {
 guard read_state(b, p, field_kind, 0U, 0U) == Some(k) else { abort("kind") }
 guard read_state(b, p, f, 0U, 0U) == Some(n) else { abort("field") }
 guard read_state(b, bad, field_kind, 0U, 0U) == None else { abort("profile") }
}
fn main {
@
 check_input(b"#ESC", #PIDU, #K.0, field_#FIELD, #VALUE.0, #BADU)
@
}""",
    ),
    "java": (
        "Main.java",
        """import wros.robot_state.Observation;
import java.nio.file.*;
class Main { public static void main(String[] args) throws Exception {
@
{
 byte[] b=Files.readAllBytes(Paths.get("#FILE"));
 if (Observation.readState(b,#PIDL,Observation.Field.KIND)!=#K ||
     Observation.readState(b,#PIDL,Observation.Field.#UPPER)!=#VALUE ||
     !Double.isNaN(Observation.readState(b,#BADL,Observation.Field.KIND))) throw new AssertionError();
}
@
} }""",
    ),
    "kotlin": (
        "Main.kt",
        """import wros.robot_state.Observation
import wros.robot_state.readState
fun main() {
@
run {
 val b=java.io.File("#FILE").readBytes()
 check(readState(b,#PIDL,Observation.Field.KIND) == #K.0)
 check(readState(b,#PIDL,Observation.Field.#UPPER) == #VALUE.0)
 check(readState(b,#BADL,Observation.Field.KIND) == null)
}
@
}""",
    ),
    "csharp": (
        "Program.cs",
        """using Wros;
@
{
 byte[] b=System.IO.File.ReadAllBytes("#FILE");
 if(Observation.ReadState(b,#PIDu,StateField.Kind)!=#K ||
    Observation.ReadState(b,#PIDu,StateField.#CAMEL)!=#VALUE ||
    !double.IsNaN(Observation.ReadState(b,#BADu,StateField.Kind))) return 1;
}
@
return 0;""",
    ),
    "visual-basic": (
        "Program.vb",
        """Imports Wros
Module Check
 Sub Main()
@
  If True Then
   Dim b As Byte() = System.IO.File.ReadAllBytes("#FILE")
   If ReadState(b,#PIDUI,StateField.Kind) <> #K OrElse
    ReadState(b,#PIDUI,StateField.#CAMEL) <> #VALUE OrElse
    Not Double.IsNaN(ReadState(b,#BADUI,StateField.Kind)) Then Throw New System.Exception()
  End If
@
 End Sub
End Module""",
    ),
    "fsharp": (
        "Program.fs",
        """open Wros.Observation
@
do
 let b=System.IO.File.ReadAllBytes("#FILE")
 if readState b #PIDu StateField.Kind 0u 0u <> #K.0 ||
    readState b #PIDu StateField.#CAMEL 0u 0u <> #VALUE.0 ||
    not (System.Double.IsNaN (readState b #BADu StateField.Kind 0u 0u)) then failwith "invalid"
@
""",
    ),
    "r": (
        "test.R",
        """dyn.load("./wrosstate.so")
source(file.path(Sys.getenv("LANGROOT"), "r/observation.R"))
@
b <- readBin("#FILE","raw",n=15380)
stopifnot(read_state(b,#PID,"kind")==#K,read_state(b,#PID,"#FIELD")==#VALUE,is.na(read_state(b,#BAD,"kind")))
@
""",
    ),
    "tcl": (
        "test.tcl",
        """load ./wrosstate.so Wrosstate
source "$env(LANGROOT)/tcl/observation.tcl"
@
set b [binary decode hex #HEX]
if {[::robot_state::read_state $b #PID kind] != #K} {error "kind"}
if {[::robot_state::read_state $b #PID #FIELD] != #VALUE} {error "field"}
if {![catch {::robot_state::read_state $b #BAD kind}]} {error "profile"}
@
""",
    ),
    "cl": (
        "test.lisp",
        """(sb-alien:load-shared-object "./libwros_state.so")
(load (concatenate 'string (sb-ext:posix-getenv "LANGROOT") "/cl/observation.lisp"))
@
(with-open-file (s "#FILE" :element-type '(unsigned-byte 8))
 (let ((b (make-array (file-length s) :element-type '(unsigned-byte 8))))
  (read-sequence b s)
  (assert (= #K (wros-state:read-state b #PID :kind)))
  (assert (= #VALUE (wros-state:read-state b #PID :#KEYWORD)))
  (assert (null (wros-state:read-state b #BAD :kind)))))
@
""",
    ),
    "typescript": (
        "main.mts",
        """import {decode_state, type RobotStateObservation} from "./typescript/observation.mjs";
function verify(b:Uint8Array,p:number,k:string,n:number):void {
 const v: RobotStateObservation|null=decode_state(b,p);
 if (!v || v.kind!==k || (v.kind==="WDO1"?v.battery_charge:v.name.length)!==n ||
     decode_state(b,(p^1)>>>0)!==null || decode_state(b.slice(1),p)!==null) throw new Error("observation");
}
@
verify(new Uint8Array([#DATA]),#PID,"#MAGIC",#VALUE);
@
""",
    ),
    "as": (
        "input.ts",
        """import {readState,Field} from "./uwrosv2/observation";
function verify(hex:string,p:u32,k:f64,field:Field,n:f64):void {
 let b = new Uint8Array(hex.length/2);
 for(let j=0;j<b.length;j++) {
    let a=hex.charCodeAt(j*2), c=hex.charCodeAt(j*2+1);
    b[j]=<u8>(((a>57?a-87:a-48)<<4) | (c>57?c-87:c-48));
 }
 if(readState(b,p,Field.Kind)!=k || readState(b,p,field)!=n || !isNaN(readState(b,p^1,Field.Kind))) unreachable();
}
export function _start():void {
@
verify("#HEX",#PID,#K,Field.#CAMEL,#VALUE);
@
}""",
    ),
}
OBJC = """#include "projection.h"
#include <math.h>
__attribute__((objc_root_class)) @interface Reader
+ (int)verify;
@end
@implementation Reader
+ (int)verify {
@
{
 static const uint8_t b[]={#DATA};
 if (wros_state_read(b,sizeof b,#PIDu,0,0,0)!=#K ||
     wros_state_read(b,sizeof b,#PIDu,#NUMBER,0,0)!=#VALUE ||
     !isnan(wros_state_read(b,sizeof b,#BADu,0,0,0))) return 1;
}
@
return 0;
}
@end
int main(void) { return [Reader verify]; }
"""
TEMPLATES.update(objc=("test.m", OBJC), objcpp=("test.mm", OBJC))


def expand(fragment, num, item, data, kind, value):
    field = "battery_charge" if kind == 3 else "count"
    signed = [str(x - 256 if x >= 128 else x) for x in data]
    fields = dict(
        ID=num,
        FILE="frames/" + Path(item["file"]).name,
        PID=item["profile"],
        BAD=item["profile"] ^ 1,
        KIND=kind,
        K=kind,
        VALUE=value,
        FIELD=field,
        CAMEL=field.title().replace("_", ""),
        NUMBER=15 if kind == 3 else 1,
        KEYWORD=field.replace("_", "-"),
        UPPER=field.upper(),
        MAGIC=data[:4].decode(),
        SIZE=len(data),
        HEX=data.hex(),
        DATA=",\n".join(",".join(map(str, data[n : n + 64])) for n in range(0, len(data), 64)),
        SIGNED=", &\n".join(",".join(signed[n : n + 24]) for n in range(0, len(data), 24)),
        ESC="".join(f"\\x{x:02x}" for x in data),
        NIM=",".join(str(x) + "'u8" for x in data),
    )
    for token in sorted(fields, key=len, reverse=True):
        fragment = fragment.replace("#" + token, str(fields[token]))
    return fragment


def wat(root, dest, rows):
    # The SDK's one-page WAT decoder uses the lower 16 KiB as its stack.
    src = (root / "wat/observation.wat").read_text().rstrip()
    assert src.endswith(")") and "(func $wros_state_read " in src
    at, data, checks = 16384, [], []
    for item, payload, kind, value in rows:
        n = len(payload)
        raw = "".join(f"\\{byte:02x}" for byte in payload)
        data.append(f'(data (i32.const {at}) "{raw}")')
        for pid, field, want in [
            (item["profile"], 0, kind),
            (item["profile"], 15 if kind == 3 else 1, value),
            (item["profile"] ^ 1, 0, None),
        ]:
            checks.append(
                f"i32.const {at} i32.const {n} i32.const {pid} i32.const {field} "
                "i32.const 0 i32.const 0 call $wros_state_read"
            )
            checks.append(
                ("local.tee $x local.get $x f64.eq" if want is None else f"f64.const {want} f64.ne")
                + " if unreachable end"
            )
        at += n
    if at > 65536:
        raise ValueError("split WAT corpus before increasing the memory limit")
    (dest / "test.wat").write_text(
        "\n".join([src[:-1], *data, '(func (export "_start") (local $x f64)', *checks, "))\n"])
    )


def generate(root, path, lang, rows, frames):
    path.mkdir(parents=True)
    (path / "frames").symlink_to(frames, target_is_directory=True)
    if lang == "wat":
        wat(root, path, rows)
        return
    filename, template = TEMPLATES[lang]
    prefix, body, suffix = template.replace("@@", "@").split("\n@\n")
    lines = [expand(body, n, *row) for n, row in enumerate(rows)]
    suffix = suffix.replace("#PROCEDURES", "\n".join(f"test{n};" for n in range(len(rows))))
    (path / filename).write_text("\n".join([prefix, *lines, suffix]) + "\n")
    if lang in ("csharp", "fsharp", "visual-basic"):
        ext = filename.split(".")[-1]
        shutil.copyfile(root / lang / ("Observation." + ext), path / ("Observation." + ext))
        (path / ("test." + ext + "proj")).write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
<PropertyGroup><RootNamespace></RootNamespace><OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework>
<EnableDefaultCompileItems>false</EnableDefaultCompileItems><NuGetAudit>false</NuGetAudit></PropertyGroup>
<ItemGroup><Compile Include="Observation.{ext}"/><Compile Include="{filename}"/></ItemGroup></Project>""")
    elif lang == "go":
        (path / "go.mod").write_text(
            "module check\n\ngo 1.20\nrequire wros/robot_state v0.0.0\n"
            "replace wros/robot_state => " + json.dumps(str(root / "go")) + "\n"
        )
    elif lang == "typescript":
        for d in ("typescript", "js"):
            shutil.copytree(root / d, path / d)
    elif lang == "as":
        shutil.copytree(root / lang, path / "uwrosv2")
    elif lang in ("odin", "zig"):
        file = "observation.odin" if lang == "odin" else "root.zig"
        shutil.copyfile(root / lang / file, path / file)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("corpus", "sdk", "output"):
        p.add_argument("--" + key, type=Path, required=True)
    args = p.parse_args()
    verify_gate()
    verify_output(args.output.resolve())
    sys.path.insert(0, str(args.sdk / "platform"))
    from robot_state import RobotState, ROUTES

    root = args.sdk.resolve() / "include/u2rosv2/platform/robot_state"
    corpus = args.corpus.resolve()
    receipts = json.loads((corpus / "receipts.json").read_text())
    index = {(row["language"], row["tag"], row["engine"]): row for row in receipts["runs"]}
    if len(index) != len(receipts["runs"]) or len(index) != len(ROUTES) * len(LANGUAGES) * 2:
        raise ValueError("incomplete corpus")
    for lang in LANGUAGES:
        for engine in ("int", "aot"):
            rows = []
            for tag in sorted(ROUTES):
                row = index[lang, tag, engine]
                api = RobotState(tag)
                path = corpus / lang / engine / (api.route["name"] + ".bin")
                raw = path.read_bytes()
                if (
                    api.route["id"] != row["profile"]
                    or path != corpus / row["file"]
                    or hashlib.sha256(raw).hexdigest() != row["sha256"]
                ):
                    raise ValueError((tag, lang, engine))
                obs = api.decode(raw)
                if api.encode(obs) != raw:
                    raise ValueError(tag)
                kind = {"WRS1": 1, "WRJ1": 2, "WDO1": 3}[raw[:4].decode()]
                value = obs.battery_charge if kind == 3 else len(obs.name if kind == 2 else obs.names)
                rows.append((row, raw, kind, value))
            if lang in TEMPLATES or lang == "wat":
                generate(root, args.output / lang / engine, lang, rows, corpus / lang / engine)
    print(len(index), "verified frames", len(TEMPLATES) + 1, "reader programs per engine")


if __name__ == "__main__":
    main()
