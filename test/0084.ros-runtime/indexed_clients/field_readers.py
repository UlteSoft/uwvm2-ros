"""Exercise observation readers, Objective-C headers and SDK-supplied C bridges."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import traceback
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from upstream_matrix import sdk_binding
from observation_cases import edits, spans, TYPES
from relay import verify_output
from run_scene_vm import sha, verify_gate
from run_ros_sdk_matrix import ENGINES

BRIDGES = ("ada", "swift", "pascal")
READERS = ("wat", "fortran", "moonbit")
OBJC = ("objc", "objcpp")
LANGS = (*BRIDGES, *READERS, *OBJC)


def measurements(args, entry, row):
    name = entry["platform"]
    sdk = sdk_binding(args, entry)
    readings = entry["observation"]["readings"]
    frames = json.loads((args.reference / (name + ".vectors.json")).read_text())
    inputs = [row["sample"], *[c["input"] for c in row["fields"]]]
    outputs = [row["sample"], *[c["output"] for c in row["fields"]]]
    frames.extend(row["extra_frames"])
    for raw in row["extra_frames"]:
        h = hashlib.sha256(bytes.fromhex(raw)).hexdigest()
        inputs.append(h)
        outputs.append(h)
    for i, (frame, expected, projected) in enumerate(zip(frames, inputs, outputs, strict=True)):
        raw = bytes.fromhex(frame)
        record = sdk.ObservationRecord.decode(raw)
        back = record.encode()
        if (
            raw != back
            or hashlib.sha256(raw).hexdigest() != expected
            or hashlib.sha256(back).hexdigest() != projected
        ):
            raise ValueError(name)
        reads = []
        for r, (at, width, order) in zip(readings, spans(entry["observation"], raw), strict=True):
            value = getattr(record, r["name"])
            data = struct.pack("<" + TYPES[r["field_type"]], value)
            original = raw[at : at + width]
            if data != (original[::-1] if order == "big" else original):
                raise ValueError((name, r["name"]))
            index = r["example_index"] if r["indexed"] else None
            reads.append((r["name"], index, data, r["field_type"]))
        yield raw, raw, reads, list(edits(entry["observation"], raw)) if i == len(frames) - 1 else []


def wat(path, frames):
    source = path.read_text().rstrip()
    at = 64
    data = []
    body = []
    for raw, _, reads, changes in frames:
        buf = "".join(f"\\{x:02x}" for x in raw)
        data.append(f'(data (i32.const {at}) "{buf}")')
        for field, index, bits, _ in reads:
            idx = "" if index is None else f"(i32.const {index})"
            body.append("(i64.store (i32.const 0) (i64.const 0))")
            body.append(
                f"(if (i32.ne (call $read_{field} (i32.const {at}) (i32.const {len(raw)}) {idx} (i32.const 0)) (i32.const 1)) (then unreachable))"
            )
            body.append(
                f"(if (i64.ne (i64.load (i32.const 0)) (i64.const {int.from_bytes(bits, 'little')})) (then unreachable))"
            )
        n = len(raw)
        dst = 65536 - n

        def call(slot, bits=0, cap=n):
            return f"(call $recode_observation (i32.const {at}) (i32.const {n}) (i32.const {dst}) (i32.const {cap}) (i32.const {slot}) (i64.const {bits}))"

        body += [
            f"(if {call(-1, cap=n - 1)} (then unreachable))",
            f"(if {call(len(reads))} (then unreachable))",
            f"(if (i32.ne {call(-1)} (i32.const {n})) (then unreachable))",
            f"(call $equal (i32.const {at}) (i32.const {dst}) (i32.const {n}))",
        ]
        expected = at + n
        for e in changes:
            buf = "".join(f"\\{x:02x}" for x in e.expected)
            data.append(f'(data (i32.const {expected}) "{buf}")')
            body += [
                f"(if (i32.ne {call(e.index, e.bits)} (i32.const {n})) (then unreachable))",
                f"(call $equal (i32.const {expected}) (i32.const {dst}) (i32.const {n}))",
            ]
            expected += n
        at = expected
        if at > dst:
            raise ValueError(path)
    if not source.endswith(")"):
        raise ValueError(path)
    comparator = """
    (func $equal (param $a i32) (param $b i32) (param $n i32)
      (loop $cmp
        (local.set $n (i32.sub (local.get $n) (i32.const 1)))
        (if (i32.ne (i32.load8_u (i32.add (local.get $a) (local.get $n)))
                    (i32.load8_u (i32.add (local.get $b) (local.get $n)))) (then unreachable))
        (br_if $cmp (local.get $n))))"""
    return "\n".join([source[:-1], *data, comparator, '(func (export "_start")', *body, "))"])


def fortran(frames):
    def array(b):
        return "[" + ",".join(f"{v if v < 128 else v - 256}_c_int8_t" for v in b) + "]"

    lines = ["program test", "use wros_platform_obs", "implicit none"]
    for field, _, data, t in frames[0][2]:
        ty = {"f32": "real(c_float)", "f64": "real(c_double)"}.get(t, f"integer(c_int{len(data) * 8}_t)")
        lines.append(f"{ty} :: v_{field}")
    for raw, _, reads, changes in frames:
        lines.extend(
            [
                "block",
                f"integer(c_int8_t), parameter :: b({len(raw)})={array(raw)}",
                f"integer(c_int8_t) :: out({len(raw)})",
            ]
        )
        for field, index, data, _ in reads:
            idx = "" if index is None else f"{index}_c_size_t,"
            lines.append(f"if (wros_plat_read_{field}(b,{len(raw)}_c_size_t,{idx}v_{field})/=1) stop 1")
            lines.append(f"if (any(transfer(v_{field},[0_c_int8_t])/={array(data)})) stop 2")
        n = len(raw)
        lines += [
            f"if(wros_plat_recode_observation(b,{n}_c_size_t,out,{n - 1}_c_size_t,-1,0_c_int64_t)/=0) stop 3",
            f"if(wros_plat_recode_observation(b,{n}_c_size_t,out,{n}_c_size_t,{len(reads)},0_c_int64_t)/=0) stop 4",
            f"if(wros_plat_recode_observation(b,{n}_c_size_t,out,{n}_c_size_t,-1,0_c_int64_t)/={n}) stop 5",
            "if(any(out/=b)) stop 6",
        ]
        for e in changes:
            lines += [
                f"if(wros_plat_recode_observation(b,{n}_c_size_t,out,{n}_c_size_t,{e.index},{e.bits}_c_int64_t)/={n}) stop 7",
                f"if(any(out/={array(e.expected)})) stop 8",
            ]
        lines.append("end block")
    return "\n".join([*lines, "end program"])


def moonbit(frames):
    body = ["fn main {", 'if !verify_parity() { abort("registry") }']
    for i, (raw, _, reads, changes) in enumerate(frames):
        body.append(f"let data{i} : Array[Int] = {list(raw)}")
        body += [
            f'if recode_observation(data{i}, -1, 0UL) != Some(data{i}) {{ abort("roundtrip") }}',
            f'if recode_observation(data{i}, {len(reads)}, 0UL) != None {{ abort("range") }}',
        ]
        for e in changes:
            body.append(
                f'if recode_observation(data{i}, {e.index}, {e.bits}UL) != Some({list(e.expected)}) {{ abort("edit") }}'
            )
        for field, index, bits, _ in reads:
            idx = "" if index is None else f", {index}"
            body.append(
                f'if read_bits_{field}(data{i},{len(raw)}{idx}) != Some({int.from_bytes(bits, "little")}UL) {{ abort("{field}") }}'
            )
    return "\n".join([*body, "}"])


def bridge(frames):
    # Each real language client supplies its C-convention binding.
    out = ["#include <stdint.h>", "#include <stddef.h>", "#include <string.h>"]
    for field, index, data, t in frames[0][2]:
        typ = {"f32": "float", "f64": "double", "bool": "uint8_t"}.get(
            t, ("u" if t.startswith("u") else "") + f"int{8 * len(data)}_t"
        )
        idx = "" if index is None else "size_t,"
        out.append(f"extern int32_t wros_plat_read_{field}(const uint8_t*,size_t,{idx}{typ}*);")
        out.append(f"static {typ} v_{field};")
    out.append("int verify_fields(size_t (*recode)(const void*,size_t,void*,size_t,int32_t,uint64_t)) {")
    for raw, _, reads, changes in frames:
        out.append("{static const uint8_t b[]={" + ",".join(map(str, raw)) + "};")
        for field, index, bits, _ in reads:
            idx = "" if index is None else f"{index},"
            val = "".join(f"\\x{x:02x}" for x in bits)
            out.append(
                f'if(!wros_plat_read_{field}(b,sizeof b,{idx}&v_{field}) || memcmp(&v_{field},"{val}",sizeof v_{field})) return 0;'
            )
        out += [
            "uint8_t dst[sizeof b];",
            "if(recode(b,sizeof b,dst,sizeof b-1,-1,0)) return 0;",
            f"if(recode(b,sizeof b,dst,sizeof b,{len(reads)},0)) return 0;",
            "if(recode(b,sizeof b,dst,sizeof b,-1,0)!=sizeof b || memcmp(dst,b,sizeof b))return 0;",
        ]
        for e in changes:
            val = "".join(f"\\x{x:02x}" for x in e.expected)
            out.append(
                f'if(recode(b,sizeof b,dst,sizeof b,{e.index},{e.bits}ULL)!=sizeof b || memcmp(dst,"{val}",sizeof b))return 0;'
            )
        out.append("}")
    return "\n".join([*out, "return 1; }"])


ADA = """with System; with Interfaces.C; with Wros_Platform; with Wros_Robot;
function Probe return Interfaces.C.int is
  use type Interfaces.C.int;
  function Fields (Recode : System.Address) return Interfaces.C.int with Import, Convention => C, External_Name => "verify_fields";
begin
  if Wros_Platform.Verify_Sample(0)/=1 or else Wros_Platform.Verify_Sample(1)/=1
     or else Wros_Robot.Verify_Parity/=1 or else Fields(Wros_Robot.Recode_Observation\x27Address)/=1 then return 1; end if;
  return 0;
end Probe;"""
SWIFT = """import RobotBindings
@_extern(c, "verify_fields") func checkFields(_ recode: @convention(c) (UnsafeRawPointer, UInt, UnsafeMutableRawPointer, UInt, Int32, UInt64) -> UInt) -> Int32
@_cdecl("probe") public func probe() -> Int32 {
    if wrosVerifyPlatformSample(0) != 1 || wrosVerifyPlatformSample(1) != 1 { return 1 }
    if wrosVerifyParity() != 1 || checkFields(wrosRecodeObservation) != 1 { return 1 }
    return 0
}"""
PASCAL = """program probe;
{$mode objfpc}
{$I wros_platform.inc}
function wros_pas_verify_sample(truncate_one: Integer): Integer; external;
function wros_plat_verify_parity: Integer; external;
function verify_fields(recode: Pointer): Integer; external;
begin
if (wros_pas_verify_sample(0)<>1) or (wros_pas_verify_sample(1)<>1) then halt(1);
if (wros_plat_verify_parity<>1) or (verify_fields(@wros_plat_recode_observation)<>1) then halt(1);
end."""


def objc(ident, cpp, frames):
    cls = "UWRRobot" + "".join(x.capitalize() for x in ident.split("_")) + ("Cpp" if cpp else "")
    src = [
        f"#include <uwrosv2/{ident}/Robot.{'hh' if cpp else 'h'}>",
        "@implementation UWRObject\n+ (instancetype)create { return class_createInstance(self,0); }\n- (void)dispose { object_dispose(self); }\n@end",
        "int main(void) {",
        f"if(![{cls} verifyAgpPaging])return 1;",
    ]
    if not cpp:
        src.append(f"if(![{cls} verifyObservationRoundTrip] || ![{cls} verifyDriverEnvelope])return 2;")
    for raw, back, _, changes in frames:
        src.append(
            "{const uint8_t raw[]={"
            + ",".join(map(str, raw))
            + "}, expected[]={"
            + ",".join(map(str, back))
            + "};"
        )
        src.append("uint8_t out[sizeof expected];")
        if cpp:
            src.append(f"using R = uwrosv2::{ident}::ObservationRecord; R r;")
            src.append("if(!R::decode(raw,sizeof raw,r) || r.encode(out,sizeof out)!=sizeof out)return 3;")
        else:
            stem = f"uwrosv2_{ident}_observation"
            src.append(
                f"{stem}_t r; if(!{stem}_decode(raw,sizeof raw,&r) || {stem}_encode(&r,out,sizeof out)!=sizeof out)return 3;"
            )
        src.append("if(memcmp(out,expected,sizeof out))return 4;")
        for e in changes:
            val = "".join(f"\\x{x:02x}" for x in e.expected)
            if cpp:
                src.append(
                    f"if(!R::decode(raw,sizeof raw,r))return 5; r.raw.{e.name}={e.value}; if(r.encode(out,sizeof out)!=sizeof out)return 6;"
                )
            else:
                src.append(
                    f"if(!{stem}_decode(raw,sizeof raw,&r))return 5; r.{e.name}={e.value}; if({stem}_encode(&r,out,sizeof out)!=sizeof out)return 6;"
                )
            src.append(f'if(memcmp(out,"{val}",sizeof out))return 7;')
        src.append("}")
    return "\n".join([*src, "return 0; }"])


def check(args, entry, frames, lang):
    verify_gate()
    name = entry["platform"]
    src = args.sdk / "include/u2rosv2/platform" / name
    clients = args.clients / name / "clients" / lang
    d = args.output / name / lang
    tmp = d / "tmp"
    tmp.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ, TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp))
    result = dict(
        platform=name,
        language=lang,
        cases=len(frames),
        edits=sum(len(f[3]) for f in frames),
        lossless=True,
        passed=False,
    )

    def write(fname, code):
        (d / fname).write_text(code + "\n")
        return fname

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
                timeout=90,
                check=True,
            )

    cc = "clang-22"
    link = [clients / "imports.o", clients / "bridge.o", "-Wl,--gc-sections", "-lm", "-o", "check"]
    try:
        if lang == "wat":
            run("wat2wasm", write("test.wat", wat(src / "wat/observation.wat", frames)), "-o", "test.wasm")
            result.update(guest=sha(d / "test.wasm"), engines=[])
            for e in ENGINES:
                run(
                    args.runtime,
                    "--runtime-" + e,
                    "--runtime-compile-threads",
                    "1",
                    "--runtime-llvm-jit-cache-path",
                    "disable",
                    "--run",
                    d / "test.wasm",
                )
                result["engines"].append(e)
        elif lang == "fortran":
            run(
                env["FC"],
                "-ffree-line-length-none",
                "-fno-range-check",
                "-O1",
                "-c",
                src / lang / "wros_platform_obs.f90",
                write("test.f90", fortran(frames)),
            )
            run(
                "gcc-15",
                "test.o",
                "wros_platform_obs.o",
                clients / "imports.o",
                "-Wl,--gc-sections",
                "-l:libgfortran.so.5",
                "-o",
                "check",
            )
        elif lang == "moonbit":
            mb = Path(env["MOON_HOME"])
            core = Path(env["MB_NATIVE"])
            moonc = mb / "bin/moonc"
            run(
                moonc,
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
                *(src / lang).glob("*.mbt"),
                write("main.mbt", moonbit(frames)),
            )
            run(
                moonc,
                "link-core",
                "-target",
                "native",
                "-main",
                "client",
                *core.rglob("*.core"),
                "client.core",
                "-o",
                "test.c",
            )
            run(
                cc,
                "-O2",
                "-I" + str(mb / "include"),
                "-ffunction-sections",
                "test.c",
                *[mb / "lib/runtime" / x for x in ("runtime.c", "env.c", "backtrace.c", "utf.c")],
                mb / "lib/libbacktrace.a",
                *link,
            )
        elif lang in OBJC:
            cpp = lang == "objcpp"
            filename = write("check.mm" if cpp else "check.m", objc(entry["ident"], cpp, frames))
            inc = [src / lang, src / "c", src / "c++", args.sdk / "include/u2rosv2/universal/objc"]
            gcc = subprocess.check_output(["gcc", "-print-file-name=include"], text=True).strip()
            run(
                cc,
                "-O2",
                "-ffunction-sections",
                "-Wl,--gc-sections",
                *["-I" + str(p) for p in inc],
                "-idirafter",
                gcc,
                filename,
                clients / "bridge.o",
                "-l:libobjc.so.4",
                "-lm",
                "-o",
                "check",
            )
        else:
            run(cc, "-O2", "-c", write("fields.c", bridge(frames)))
            if lang == "ada":
                run(
                    env["GNAT1"],
                    "-I" + env["ADA_INCLUDE"],
                    "-I" + str(src / lang),
                    "-gnat2022",
                    "-gnatp",
                    "-quiet",
                    write("probe.adb", ADA),
                    "-o",
                    "probe.s",
                )
                run(cc, "probe.s", "-Wl,--defsym,probe=_ada_probe", "fields.o", *link)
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
                    "-I",
                    clients,
                    write("Probe.swift", SWIFT),
                    "-o",
                    "swift.o",
                )
                run(cc, "swift.o", "fields.o", *link)
            elif lang == "pascal":
                run(
                    env["PPCX64"],
                    "-Fu" + env["PASCAL_RTL"],
                    "-Fi" + str(src / lang),
                    "-kfields.o",
                    "-k" + str(clients / "imports.o"),
                    "-k--gc-sections",
                    "-k-lc",
                    "-k--dynamic-linker=/lib64/ld-linux-x86-64.so.2",
                    "-ocheck",
                    write("probe.pas", PASCAL),
                )
        if lang != "wat":
            run(d / "check")
        result["passed"] = True
    except Exception:
        (d / "failure").write_text(traceback.format_exc())
    print("PASS" if result["passed"] else "FAIL", name, lang, flush=True)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("sdk", "runtime", "clients", "reference", "output"):
        p.add_argument("--" + name, type=lambda v: Path(v).resolve(), required=True)
    p.add_argument("--languages", nargs="+", choices=LANGS, default=LANGS)
    p.add_argument("--platforms", nargs="+")
    p.add_argument("--jobs", type=int, default=4)
    args = p.parse_args()
    verify_gate()
    verify_output(args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    vm = sha(args.runtime)

    def unexpected(*a):
        raise RuntimeError("offline SDK reader attempted a host call")

    sys.modules["_uwros_runtime"] = SimpleNamespace(raw=unexpected, address=unexpected)
    sys.path.insert(0, str(args.sdk / "include/u2rosv2/universal/py"))
    ref = args.reference / "report.json"
    report = json.loads(ref.read_text())
    contracts = args.sdk / "src/platform/platform_contracts.json"
    if report["failed"] or report["contracts"] != sha(contracts):
        raise ValueError(ref)
    data = json.loads(contracts.read_text())["platforms"]
    work = []
    for row in report["rows"]:
        name = row["platform"]
        if args.platforms and name not in args.platforms:
            continue
        frames = list(measurements(args, data[name], row))
        work.extend((args, data[name], frames, l) for l in args.languages)
    if not work or (args.platforms and set(args.platforms) - data.keys()):
        p.error("empty or unknown selection")
    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(lambda job: check(*job), work))
    if vm != sha(args.runtime):
        raise RuntimeError("VM changed")
    (args.output / "results.json").write_text(
        json.dumps(dict(vm=vm, reference=sha(ref), rows=rows), indent=2) + "\n"
    )
    return any(not r["passed"] for r in rows)


if __name__ == "__main__":
    sys.exit(main())
