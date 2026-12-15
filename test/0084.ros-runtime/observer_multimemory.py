"""Build test-only mixed-memory transport fixtures from the 32 wasm32 Guest examples.

Retain each client's actual lifecycle and WASI memory 0. Route the five record
calls through distinct additional linear memories in the same caller. These
are laboratory inputs to be signed separately, never rewrites of signed code.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from run_ros_memory_types import Memory, NS, read_uleb, uleb
from verify_guest_sessions import ALL_CLIENTS, client_module
from verify_industrial_deployment import HOSTS, require
from storage_readback import compare

OPS = (("uwvm_ros_v2", "capability.open"), ("uwvm_ros_v2", "driver.connect"),
       (NS, "feedback.submit"), (NS, "feedback.take"), ("uwvm_ros_v2", "driver.disconnect"))
MEM = (Memory(32, custom=True), Memory(64), Memory(64, 16), Memory(64, 16, True, True, True),
       Memory(32, 7, True, True))
IMPORT = re.compile(r'^  \(import "([^"]+)" "([^"]+)" \(func \(;(\d+);\) \(type \d+\)(?: \(param [i3462 ]+\) \(result i32\))?\)\)$')
CALL = re.compile(r'^(\s*(?:return_)?call )(\d+)(?=\s|\))')


def wrapper(number, index, target, kind, sources):
    opening = number == 0
    begin = "(param $key i64)" if not opening else ""
    tail = "(param $dst i64) (param $cap i64)" if not opening else ""
    args = (f"{begin} (param $sel i32) (param $src i64) (param $size i64) "
            f"{tail} (param $written i64) (result i32)")
    mem = f"i{kind.width}"
    length = "(i32.const 8)"
    shared = ".atomic" if kind.shared else ""
    def addr(offset):
        return f"({mem}.const {offset})"
    def convert(value):
        return f"(i32.wrap_i64 {value})" if kind.width == 32 else value
    def guard(test):
        return f"(if {test} (then unreachable))"
    def source_check(ptr, count):
        return guard(f"(i64.gt_u (local.get {ptr}) (i64.sub (i64.const 4294967296) {count}))")
    def transfer(pointer, place, size, output):
        body = []
        for m in range(sources):
            local = f"(i32.wrap_i64 (local.get {pointer}))"
            dest, src = (m, target) if output else (target, m)
            a, b = (local, place) if output else (place, local)
            op = f"(memory.copy {dest} {src} {a} {b} {size})"
            body.append(f"(if (i32.eq (local.get $sel) (i32.const {m})) (then {op}))")
        return "\n".join(body)
    pre = [guard(f"(i32.ge_u (local.get $sel) (i32.const {sources}))"),
           guard("(i64.gt_u (local.get $size) (i64.const 65472))"),
           source_check("$src","(local.get $size)"),source_check("$written","(i64.const 8)")]
    if not opening:
        pre.extend([guard("(i64.gt_u (local.get $cap) (i64.sub (i64.const 65472) (local.get $size)))"),
                    source_check("$dst","(local.get $cap)")])
    if kind.shared:
        pre.append(f"(drop (i32.atomic.rmw.add {target} {addr(8)} (i32.const 1)))")
    pre.append(transfer("$src", addr(64), "(i32.wrap_i64 (local.get $size))", False))
    base = kind.metadata
    params = f"(i32.const {target}) (i64.const {base+64}) (local.get $size)"
    if not opening:
        params = f"(local.get $key) {params} (i64.add (i64.const {base+64}) (local.get $size)) (local.get $cap)"
    pre.append(f"(local.set $rc (call {index} {params} (i64.const {base})))")
    used = transfer("$written", addr(0), length, True)
    if opening:
        pre.append(f"(if (i32.eqz (local.get $rc)) (then {used}))")
    else:
        pre.append(f"(if (i32.eq (local.get $rc) (i32.const 90)) (then {used}))")
        length_read = f"(local.set $count (i64{shared}.load {target} {addr(0)}))"
        ensure = guard("(i64.gt_u (local.get $count) (local.get $cap))")
        data = transfer("$dst",convert("(i64.add (i64.const 64) (local.get $size))"),
                        "(i32.wrap_i64 (local.get $count))",True)
        pre.append(f"(if (i32.eqz (local.get $rc)) (then {length_read} {ensure} {used} {data}))")
    return f"(func $slot{number} {args} (local $rc i32) (local $count i64)\n"+'\n'.join(pre)+"\n(local.get $rc))\n"


def extended(binary, extra, sources):
    out, pos, count = bytearray(binary[:8]), 8, 0
    while pos < len(binary):
        tag = binary[pos]
        n, pos = read_uleb(binary, pos+1)
        body = binary[pos:pos+n]
        pos += n
        if tag == 5:
            count += 1
            orig = b"".join(m.binary(True) for m in extra)
            require(body.endswith(orig) and read_uleb(body,0)[0]==sources+len(extra), "bad memory order")
            body = body[:-len(orig)]+b"".join(m.binary() for m in extra)
        out += bytes([tag])+uleb(len(body))+body
    require(count==1 and pos==len(binary),"malformed source")
    return bytes(out)


def build(path, out, shift=0, *, wasm_tools=False):
    require(not out.exists() and 0 <= shift < len(MEM), "invalid output or permutation")
    inp = compare(path, out.with_suffix(".source-inconsistent"))["sha256"]
    extra = MEM[shift:]+MEM[:shift]
    with TemporaryDirectory(dir=out.parent) as root:
        src, dest, stage = (Path(root)/n for n in ("input.wat","output.wat","checked.wasm"))
        if wasm_tools:
            # Older WABT cannot decode try_table in exception-enabled runtimes.
            clean = Path(root) / "stripped.wasm"
            subprocess.run(["wasm-tools", "strip", "--all", path, "-o", clean], check=True)
            subprocess.run(["wasm-tools", "print", clean, "-o", src], check=True)
        else:
            subprocess.run(["wasm2wat","--enable-all","--no-debug-names",path,"-o",src], check=True)
        calls, changed, sources = {}, set(), 0
        with src.open() as lines,dest.open("w") as w:
            last = ""
            for line in lines:
                if line.startswith("  (memory (;"):
                    sources += 1
                item = IMPORT.match(line)
                if item and item.groups()[:2] in OPS:
                    calls[int(item[3])] = OPS.index(item.groups()[:2])
                match = CALL.match(line)
                if match and int(match[2]) in calls:
                    number = calls[int(match[2])]
                    changed.add(number)
                    line = line[:match.start(2)]+f"$slot{number}"+line[match.end(2):]
                w.write(last)
                last = line
            require(last.rstrip().endswith(")") and sources in (1,2) and len(calls)==5 and
                    set(calls.values())==changed==set(range(5)), f"indirect or missing calls in {path}: {changed}")
            w.write(last.rstrip()[:-1]+"\n")
            for m in extra:
                w.write(m.wat(0)+"\n")
            for index,number in calls.items():
                w.write(wrapper(number,index,sources+number,extra[number],sources))
            w.write(")\n")
        assembler = ["wasm-tools", "parse"] if wasm_tools else ["wat2wasm", "--enable-all"]
        subprocess.run([*assembler, dest, "-o", stage], check=True)
        result = extended(stage.read_bytes(),extra,sources)
    require(inp==hashlib.sha256(path.read_bytes()).hexdigest(),"changed build input")
    out.write_bytes(result)
    seal = compare(out,out.with_suffix(".inconsistent"))["sha256"]
    require(seal==hashlib.sha256(result).hexdigest(),"changed client")
    return dict(input=inp,output=seal,original_memories=sources,layout={
        name:dict(index=sources+n,**vars(extra[n])) for n,(_,name) in enumerate(OPS)})


if __name__ == "__main__":
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("lab",type=Path)
    a.add_argument("out",type=Path)
    a.add_argument("--shift",type=int,default=0)
    a.add_argument("--only",choices=(*ALL_CLIENTS,"c"))
    a.add_argument("--wasm-tools", action="store_true")
    args=a.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    for lang in ((args.only,) if args.only else (*ALL_CLIENTS,"c")):
        inputs = {lang:client_module(args.lab,lang)} if lang!="c" else {
            "c-"+h:args.lab/"work/compiled"/h/"wasm32/TESLA_OPTIMUS_SITE_FULL.wasm" for h in HOSTS}
        for key,path in inputs.items():
            record=build(path,args.out/(key+".wasm"),args.shift,wasm_tools=args.wasm_tools)
            (args.out/(key+".json")).write_text(json.dumps(record,indent=2)+"\n")
            print(key,record["original_memories"],record["output"],flush=True)
