"""Real, synchronous carriers. No canned success codes are returned by the callback."""

import os
import shutil
import subprocess
import sys

from relay import EXPECTED, operation, platform_cases
from script_platform import stage

PROBES = {
    "lua": (
        "lua",
        "uwrosv2.lua",
        r"""
local sdk = dofile(os.getenv("SDK_BINDING"))
sdk.set_indexed_carrier(function(...)
  io.write(table.concat({...}," "),"\n")
  io.flush()
  return tonumber(io.read())
end)
for line in io.lines("cases") do
  local t={}
  for name in line:gmatch("%S+") do t[#t+1]=name end
  local want=tonumber(table.remove(t,1))
  assert(sdk.call_raw_at(table.unpack(t))==want)
end
""",
    ),
    "ruby": (
        "ruby",
        "uwrosv2.rb",
        r"""
require ENV.fetch("SDK_BINDING")
$stdout.sync=true
UwRosV2.set_indexed_carrier do |*a|
  puts a.join(" ")
  Integer(STDIN.readline)
end
File.foreach("cases") do |line|
  want,op,*a=line.split
  raise unless UwRosV2.call_raw_at(op,*a.map(&:to_i))==want.to_i
end
""",
    ),
    "perl": (
        "perl",
        "UwRosV2.pm",
        r"""
use strict;
use warnings;
require $ENV{SDK_BINDING};
$|=1;
UwRosV2::set_indexed_carrier(sub {print join(" ",@_),"\n";return int(<STDIN>);});
open my $f,'<','cases' or die;
while (<$f>) {my ($want,@a)=split;die unless UwRosV2::call_raw_at(@a)==$want;}
""",
    ),
    "php": (
        "php",
        "uwrosv2.php",
        r"""<?php
use UwRosV2\Universal;
require getenv("SDK_BINDING");
Universal::setIndexedCarrier(function (...$a) {
    fwrite(STDOUT,join(" ",$a)."\n");
    fflush(STDOUT);
    return (int)fgets(STDIN);
});
foreach (file("cases", FILE_IGNORE_NEW_LINES) as $line) {
    $args=explode(" ",$line);
    $want=array_shift($args);
    if (Universal::callRawAt(...$args)!==(int)$want) throw new Exception($line);
}
""",
    ),
    "r": (
        "Rscript",
        "uwrosv2.R",
        r"""
source(Sys.getenv("SDK_BINDING"))
reply <- file("stdin","r")
uwrosv2_set_indexed_carrier(function(...) {
  cat(paste(...,collapse=" "),"\n",sep="")
  flush(stdout())
  as.integer(readLines(reply,n=1))
})
for (s in readLines("cases")) {
  row <- strsplit(s," ",fixed=TRUE)[[1]]
  stopifnot(do.call(uwrosv2_call_raw_at,as.list(row[-1]))==as.integer(row[1]))
}
close(reply)
""",
    ),
    "tcl": (
        "tclsh",
        "uwrosv2.tcl",
        r"""
source $::env(SDK_BINDING)
proc invoke {args} {puts [join $args " "];flush stdout;return [gets stdin]}
::uwrosv2::set_indexed_carrier invoke
set f [open cases r]
while {[gets $f line]>=0} {
 if {[::uwrosv2::call_raw_at {*}[lrange $line 1 end]] != [lindex $line 0]} {error $line}
}
close $f
""",
    ),
    "cl": (
        "sbcl",
        "uwrosv2.lisp",
        r"""
(load (sb-ext:posix-getenv "SDK_BINDING"))
(uwrosv2-universal:set-indexed-carrier
 (lambda (&rest args)
  (format t "~{~a~^ ~}~%" args)
  (finish-output)
  (parse-integer (read-line))))
(with-open-file (stream "cases")
 (loop for line = (read-line stream nil nil) while line do
  (let* ((first (position #\Space line))
         (start (1+ first))
         (end (position #\Space line :start start))
         (code (parse-integer line :end first))
         (op (subseq line start end))
         (args (with-input-from-string (s line :start end)
                (loop for n = (read s nil nil) while n collect n))))
   (assert (= code (apply #'uwrosv2-universal:call-raw-at op args))))))
""",
    ),
}
READER = r"""
import * as fs from 'node:fs';
function receive(...args) {
  fs.writeSync(1,"abb.wire.encode "+args.join(" ")+"\n");
  const b=Buffer.alloc(1);let s="";
  while (fs.readSync(0,b,0,1,null)==1) {
    if (b[0]===10) return Number(s);
    s+=b.toString();
  }
  throw Error("EOF");
}
globalThis.wros={raw:{"abb.wire.encode":receive}};
"""


def build(lang, folder, sdk, env, entry=None):
    root = sdk / "include/u2rosv2"
    platform = root / "platform" / (entry["platform"] if entry else "abb")
    op = operation(entry)
    cases = platform_cases(entry)
    ident = entry["ident"] if entry else "abb"
    (folder / "cases").write_text(
        "".join(f"{rc} {op} " + " ".join(map(str, words)) + "\n" for rc, words in zip(EXPECTED, cases))
    )
    if lang in PROBES:
        exe, name, src = PROBES[lang]
        flags = {"cl": ["--noinform", "--disable-debugger", "--script"], "r": ["--vanilla"]}
        path = folder / ("client." + lang)
        path.write_text(stage(folder, platform, env, lang, entry) if entry else src)
        env["SDK_BINDING"] = str(root / "universal" / lang / name)
        return [exe, *flags.get(lang, []), str(path)]
    if lang == "py":
        env["PYTHONPATH"] = os.pathsep.join(str(x) for x in [folder, platform / "py", root / "universal/py"])
        (folder / "_uwros_runtime.py").write_text("""def raw(*args):
    print(*args,flush=True)
    return int(input())

def address(*args):
    raise RuntimeError('unexpected main-memory pointer')
""")
        (folder / "client.py").write_text(
            """import abb_robot
for line in open('cases'):
    code,op,*a=line.split()
    if abb_robot.call_raw_at(op,*map(int,a))!=int(code): raise ValueError(line)
""".replace("abb_robot", ident + "_robot")
        )
        return [sys.executable, "client.py"]
    if lang in ["js", "typescript"]:
        shared = folder.parents[1] / "shared"
        shared.mkdir(exist_ok=True)
        shutil.copyfile(platform.parent / "shared/reader.mjs", shared / "reader.mjs")
        for d in ("robot", "observation"):
            shutil.copyfile(platform / "js" / (d + ".mjs"), folder / (d + ".mjs"))
            shutil.copyfile(platform / "typescript" / (d + ".d.ts"), folder / (d + ".d.mts"))
        (folder / "io.mjs").write_text(READER.replace("abb.wire.encode", op))
        src = 'import "./io.mjs";\nimport {callRawAt} from "./robot.mjs";\n'
        for rc, row in zip(EXPECTED, cases):
            words = ",".join(str(x) + ("" if i == 1 else "n") for i, x in enumerate(row))
            src += f'if(callRawAt("{op}",{words})!=={rc}) throw Error("unexpected status");\n'
        if lang == "typescript":
            (folder / "client.mts").write_text(src)
            ts = sdk / "src/compilers/typescript/compiler/typescript.js"
            js = """const ts=require(process.argv[1]);const opts={strict:true,lib:["lib.es2022.d.ts"],module:ts.ModuleKind.NodeNext,target:ts.ScriptTarget.ES2022,skipLibCheck:false};
const p=ts.createProgram(["client.mts"],opts);
const errs=ts.getPreEmitDiagnostics(p);
if(errs.length){console.error(errs.map(e=>e.messageText));process.exit(1);}
if(p.emit().emitSkipped)process.exit(2);"""
            subprocess.run(["node", "-e", js, str(ts)], cwd=folder, env=env, check=True)
        else:
            (folder / "client.mjs").write_text(src)
        return ["node", "client.mjs"]
    raise KeyError(lang)
