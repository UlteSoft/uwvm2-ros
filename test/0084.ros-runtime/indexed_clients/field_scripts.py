"""Send one decimal byte array per line to the SDK's scripting wrappers."""

import os
import subprocess
from script_platform import CLIENTS
from scripts import PROBES

CODE = {
    "lua": r"""
local robot=dofile(os.getenv("PLATFORM"))
local i=0
for line in io.lines() do
  i=i+1
  local data={}
  for x in line:gmatch("%S+") do data[#data+1]=tonumber(x) end
  local rec=robot.decode_observation(data)
  EDITS
  print(table.concat(rec and robot.encode_observation(rec) or {}," "))
end
""",
    "ruby": r"""
require ENV.fetch("PLATFORM")
robot=UwRosV2PlatformRobot
STDIN.each_line.with_index(1) do |s,i|
  r=robot.decode_observation(s.split.map(&:to_i))
  EDITS
  puts (r ? robot.encode_observation(r) : []).join(" ")
end
""",
    "perl": r"""
use strict; use warnings; use lib '.';
require $ENV{PLATFORM};
while (<STDIN>) {
  my $rec=UwRosV2::PlatformRobot::decode_observation([split]);
  EDITS
  my $out=UwRosV2::PlatformRobot::encode_observation($rec);
  print join(" ",@{$out || []}),"\n";
}
""",
    "php": r"""<?php
use UwRosV2\Platform\Robot;
require getenv("PLATFORM");
$i=0;
while (($line=fgets(STDIN)) !== false) {
  ++$i;
  $rec=Robot::decodeObservation(array_map('intval',explode(" ",trim($line))));
  EDITS
  echo implode(' ',$rec===null ? [] : Robot::encodeObservation($rec)),"\n";
}
""",
    "cl": r"""
(load (sb-ext:posix-getenv "PLATFORM"))
(loop for i from 1 for line = (read-line *standard-input* nil nil) while line do
  (let* ((a (with-input-from-string (s line)
               (coerce (loop for x = (read s nil nil) while x collect x) 'vector)))
         (r (uwrosv2-robot:decode-observation a)))
  EDITS
    (format t "~{~a~^ ~}~%" (when r (coerce (uwrosv2-robot:encode-observation r) 'list)))))
""",
    "r": r"""
source(Sys.getenv("PLATFORM"))
i <- 0L
for(line in readLines(file("stdin"))) {
  i <- i+1L
  rec <- wros_decode_observation(as.integer(strsplit(line," ",fixed=TRUE)[[1L]]))
  EDITS
  cat(paste(wros_encode_observation(rec),collapse=" "),"\n",sep="")
}
""",
    "tcl": r"""
source $::env(PLATFORM)
set i 0
while {[gets stdin data]>=0} {
  incr i
  set r [::uwrosv2_robot::decode_observation $data]
  EDITS
  puts [join [::uwrosv2_robot::encode_observation $r] " "]
}
""",
}


def evaluate(args, name, frames, changes):
    base = len(frames)
    frames = frames + [frames[-1]] * len(changes)
    data = "".join(" ".join(map(str, f)) + "\n" for f in frames)
    for lang, code in CODE.items():
        d = args.output / name / lang
        target = d / "uwrosv2/platform" / name
        target.parent.mkdir(parents=True, exist_ok=False)
        root = args.sdk / "include/u2rosv2/platform" / name / lang
        target.symlink_to(root, target_is_directory=True)
        env = dict(os.environ, PLATFORM=str(root / CLIENTS[lang][0]))
        script = d / ("test." + lang)
        assignments = []
        for i, edit in enumerate(changes, base + 1):
            key = edit.name
            values = list(edit.bits.to_bytes(edit.width, "little"))
            csv = ",".join(map(str, values))
            space = " ".join(map(str, values))
            assignments.append(
                {
                    "lua": f'if i=={i} then rec["{key}"]={{{csv}}} end',
                    "ruby": f"r[:{key}] = [{csv}] if i=={i}",
                    "perl": f'$rec->{{"{key}"}} = [{csv}] if $. == {i};',
                    "php": f'if ($i=={i}) $rec["{key}"]=[{csv}];',
                    "cl": f"(when (= i {i}) (setf (cdr (assoc :{key.replace('_', '-')} r)) #({space})))",
                    "r": f'if (i=={i}) rec[["{key}"]] <- c({csv})',
                    "tcl": f"if {{$i=={i}}} {{dict set r {key} {{{space}}}}}",
                }[lang]
            )
        script.write_text(code.replace("EDITS", "\n  ".join(assignments)))
        flags = {"cl": ["--noinform", "--disable-debugger", "--script"], "r": ["--vanilla"]}
        with (d / "log").open("w") as log:
            raw = subprocess.check_output(
                [PROBES[lang][0], *flags.get(lang, []), script],
                cwd=d,
                env=env,
                input=data,
                stderr=log,
                text=True,
                timeout=45,
            )
        yield lang, [bytes(map(int, line.split())) for line in raw.splitlines()]
