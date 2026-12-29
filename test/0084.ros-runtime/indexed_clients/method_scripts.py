"""Exercise script subsystem APIs at their transport boundary with no devices attached."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import verify_output
from run_scene_vm import verify_gate, sha
from field_matrix import TSC
from field_scripts import CLIENTS, PROBES
from method_clients import methods

HEADER = {
    "lua": """local m=dofile(os.getenv("PLATFORM"))
local c=m.new_client(1,151,function(op,cap,mem,data)
  print(op,cap,mem,table.concat(data," "))
  return 91,{79,75,33}
end)""",
    "ruby": """require ENV.fetch("PLATFORM")
M=UwRosV2PlatformRobot
c=M::RobotClient.new(1,151,lambda {|op,cap,mem,data|
 puts [op,cap,mem,*data].join(" ")
 [91, [79, 75, 33]]
})""",
    "perl": """use strict; use warnings; use lib ".";
require $ENV{PLATFORM};
my $c=UwRosV2::PlatformRobot->new_client(1,151,sub {
 my ($op,$cap,$mem,$data)=@_;
 print join(" ",$op,$cap,$mem,@$data),"\\n"; return [91,[79,75,33]];
});""",
    "php": r"""<?php
use UwRosV2\Platform as M;
require getenv("PLATFORM");
$c=new M\Robot(1,151,function($op,$cap,$mem,$data){
 echo "$op $cap $mem ",implode(" ",$data),"\n";return [91,[79,75,33]];
});""",
    "cl": """(load (sb-ext:posix-getenv "PLATFORM"))
(in-package :uwrosv2-robot)
(defparameter *capture* (make-robot-client :memory-index 1 :capability 151
 :transport (lambda (op cap mem data)
 (format t "~a ~d ~d ~{~d~^ ~}~%" op cap mem (coerce data 'list))
 (values 91 #(79 75 33)))))""",
    "r": r"""source(Sys.getenv("PLATFORM"))
client <- wros_robot_client(1L,151,function(op,cap,mem,data){
 cat(op,cap,mem,paste(as.integer(data),collapse=" "),"\n")
 list(status=91L,bytes=c(79L,75L,33L))
})""",
    "tcl": """source $::env(PLATFORM)
proc capture {op cap mem data} {
 puts "$op $cap $mem [join $data { }]"
 return [list 91 {79 75 33}]
}""",
}
LANGS = (*HEADER, "js", "typescript")


def script(entry, lang):
    lines = [HEADER[lang]]
    for s, fields, _ in methods(entry):
        rec = s["record_name"]
        cls = s["class_name"]
        m = s["method_snake"]
        mc = s["method_camel"]
        ls = s["lisp"]
        rs = s["record_snake"]
        ss = s["snake"]
        f0 = fields[0]
        rl = rs.replace("_", "-")
        lines.append(
            {
                "lua": f"local s=m.{cls}(c); do local bad=m.{rec}.sample(); bad.{f0['snake']}={f0['invalid']}; local st0,b0=s:{m}(bad); assert(st0==22 and #b0==0 and s.next_seq==1) end; for i=1,2 do local st,b=s:{m}(m.{rec}.sample()); assert(st==91 and #b==3 and b[1]==79) end",
                "ruby": f"s=M::{cls}.new(c); bad=M::{rec}.sample; bad.{f0['snake']}={f0['invalid']}; raise unless s.{m}(bad)==[22,[]]; 2.times {{ raise unless s.{m}(M::{rec}.sample)==[91,[79,75,33]] }}",
                "perl": f"{{my $s=UwRosV2::PlatformRobot->new_{ss}($c); my $bad=UwRosV2::PlatformRobot::{rec}(); $bad->{{{f0['snake']}}}={f0['invalid']}; my $r0=$s->{m}($bad); die unless $r0->[0]==22 && @{{$r0->[1]}}==0; for(1..2){{ my $r1=$s->{m}(UwRosV2::PlatformRobot::{rec}()); die unless $r1->[0]==91 && @{{$r1->[1]}}==3 && $r1->[1][0]==79; }} }}",
                "php": f"$s=new M\\{cls}($c); $bad=M\\{rec}::sample(); $bad->{f0['camel']}={f0['invalid']}; if ($s->{mc}($bad)!==[22,[]] || $s->nextSeq!==1) exit(1); for ($i=0;$i<2;++$i) if ($s->{mc}(M\\{rec}::sample())!==[91,[79,75,33]]) exit(1);",
                "cl": f"(let ((s (make-{ls} :client *capture*))) (multiple-value-bind (st0 b0) ({ls}-{s['method_lisp']} s (make-{rl} :{f0['lisp']} {f0['invalid']})) (assert (and (= st0 22) (zerop (length b0)) (= ({ls}-next-seq s) 1)))) (dotimes (i 2) (multiple-value-bind (st b) ({ls}-{s['method_lisp']} s (make-{rl})) (assert (and (= st 91) (= (length b) 3) (= (aref b 0) 79))))))",
                "r": f"s <- {cls}(client); bad <- {rec}$sample(); bad${f0['snake']} <- {f0['invalid']}L; r0 <- s${m}(bad); stopifnot(r0$status==22L, length(r0$bytes)==0L); for(i in 1:2) {{ r1 <- s${m}({rec}$sample()); stopifnot(r1$status==91L, length(r1$bytes)==3L, r1$bytes[1]==79L) }}",
                "tcl": f"if {{[uwrosv2_robot::{ss}_{m} [dict replace [::uwrosv2_robot::{rs}_sample] {f0['snake']} {f0['invalid']}] 151 1 capture] ne [list 22 {{}}]}} {{error invalid}}; for {{set i 0}} {{$i<2}} {{incr i}} {{set r1 [::uwrosv2_robot::{ss}_{m} [::uwrosv2_robot::{rs}_sample] 151 1 capture]; if {{[lindex $r1 0]!=91 || [lindex [lindex $r1 1] 0]!=79}} {{error result}}}}",
            }[lang]
        )
    return "\n".join(lines) + "\n"


def js(entry, typed):
    lines = ['import * as M from "./robot.mjs";', "const client=new M.RobotClient(1,151n);"]
    if typed:
        lines.insert(0, "declare const console:{log(s:string):void};")
    for op in ("command", "feedback"):
        lines += [
            f"client.{op}Submit = (req,dst) => {{",
            f' console.log(["{entry["ident"]}.{op}.submit",client.capability,client.memoryIndex,...req].join(" "));',
            " dst[0]=79; return {status:91,written:3}; };",
        ]
    for s, fields, _ in methods(entry):
        f0 = fields[0]
        lines.extend(
            [
                f"{{ const s=new M.{s['class_name']}(client);",
                f"const bad=M.{s['record_name']}.sample(); bad.{f0['camel']}={f0['invalid']};",
                f"const r0=s.{s['method_camel']}(bad,new Uint8Array(32));",
                "if(r0.status!==22||r0.written!==0||s.getNextSeq()!==1n)throw new Error('invalid');",
                "for(let i=1;i<=2;i++){",
                "const dst=new Uint8Array(32);",
                f"const ret=s.{s['method_camel']}(M.{s['record_name']}.sample(),dst);",
                "if(ret.status!==91||ret.written!==3||dst[0]!==79||s.getNextSeq()!==BigInt(i+1))throw new Error('reply');}}",
            ]
        )
    return "\n".join(lines) + "\n"


def prepare(args, entry):
    d = args.output / entry["platform"] / "js"
    d.mkdir(parents=True, exist_ok=False)
    src = args.sdk / "include/u2rosv2/platform" / entry["platform"]
    for mod in ("robot", "observation"):
        shutil.copyfile(src / "js" / (mod + ".mjs"), d / (mod + ".mjs"))
        shutil.copyfile(src / "typescript" / (mod + ".d.ts"), d / (mod + ".d.mts"))
    (d / "test.mjs").write_text(js(entry, False))
    path = d / "typed.mts"
    path.write_text(js(entry, True))
    return path


def evaluate(args, entry):
    verify_gate()
    name = entry["platform"]
    rows = []
    expected = []
    for sub, _, payload in methods(entry):
        for seq in [1, 2]:
            packet = struct.pack("<Q", seq) + payload
            expected.append([f"{entry['ident']}.{sub['route_kind']}.submit", "151", "1", *map(str, packet)])
    for lang in LANGS:
        src = args.sdk / "include/u2rosv2/platform" / name
        root = src / lang
        files = [p for p in root.rglob("*") if p.is_file()]
        d = args.output / name / lang
        env = os.environ.copy()
        if lang in ("js", "typescript"):
            d = args.output / name / "js"
            cmd = ["node", "typed.mjs" if lang == "typescript" else "test.mjs"]
            if lang == "typescript":
                files += list((src / "js").glob("*.mjs"))
        else:
            target = d / "uwrosv2/platform" / name
            target.parent.mkdir(parents=True, exist_ok=False)
            target.symlink_to(root, target_is_directory=True)
            env["PLATFORM"] = str(root / CLIENTS[lang][0])
            file = d / ("probe." + lang)
            file.write_text(script(entry, lang))
            flags = {"cl": ["--noinform", "--disable-debugger", "--script"], "r": ["--vanilla"]}
            cmd = [PROBES[lang][0], *flags.get(lang, []), file]
        with (d / (lang + ".log")).open("wb") as log:
            raw = subprocess.check_output(
                cmd, env=env, cwd=d, stderr=log, stdin=subprocess.DEVNULL, timeout=90
            )
        out = d / (lang + ".out")
        out.write_bytes(raw)
        actual = [line.split() for line in raw.decode().splitlines() if line.strip()]
        if actual != expected:
            raise ValueError((name, lang, out, actual[:1], expected[:1]))
        rows.append(
            dict(
                platform=name,
                language=lang,
                capture=sha(out),
                bindings={str(p.relative_to(src)): sha(p) for p in sorted(files)},
                methods=[s["class_name"] + "." + s["method_snake"] for s, _, _ in methods(entry)],
            )
        )
        print("PASS", name, lang, len(actual), flush=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ["sdk", "output"]:
        parser.add_argument("--" + k, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--platform", nargs="+")
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    path = args.sdk / "src/platform/platform_contracts.json"
    data = json.loads(path.read_text())["platforms"]
    entries = [data[p] for p in (args.platform or data)]
    (args.output / "shared").mkdir()
    shutil.copyfile(
        args.sdk / "include/u2rosv2/platform/shared/reader.mjs", args.output / "shared/reader.mjs"
    )
    typed = [prepare(args, t) for t in entries]
    subprocess.run(
        ["node", "-e", TSC, args.sdk / "src/compilers/typescript/compiler/typescript.js", *typed],
        cwd=args.output,
        check=True,
        timeout=300,
    )
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = [r for chunk in pool.map(lambda t: evaluate(args, t), entries) for r in chunk]
    (args.output / "scripts.json").write_text(
        json.dumps(dict(contracts=sha(path), rows=rows), indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
