"""Invoke the platform's RobotClient before dispatching the indexed call.

The script APIs take the payload by value, and their transport takes the
memory index. Feed the latter and the actual payload length to the universal
carrier. The host independently checks the operation, selector and addresses.
"""

CLIENTS = {
    "lua": (
        "robot.lua",
        r"""
local robot=dofile(os.getenv("PLATFORM"))
local sdk=dofile(os.getenv("SDK_BINDING"))
sdk.set_indexed_carrier(function(...)
  io.write(table.concat({...}," "),"\n")
  io.flush()
  return tonumber(io.read())
end)
for line in io.lines("cases") do
  local t={}
  for x in line:gmatch("%S+") do t[#t+1]=x end
  local function send(op,key,memory,data)
    return sdk.call_raw_at(op,key,memory,t[5],#data,t[7],t[8],t[9])
  end
  local client=robot.new_client(tonumber(t[4]),0,send)
  assert(client:encode_wire(tonumber(t[3]),{@BYTES},false)==tonumber(t[1]))
end
""",
    ),
    "ruby": (
        "robot.rb",
        r"""
require ENV.fetch("SDK_BINDING")
require ENV.fetch("PLATFORM")
$stdout.sync=true
UwRosV2.set_indexed_carrier do |*a|
  puts a.join(" ")
  Integer(STDIN.readline)
end
File.foreach("cases") do |line|
  want,_,key,mem,src,_,dst,cap,written=line.split
  send_call = lambda do |op,k,big,m,data|
    raise if big
    UwRosV2.call_raw_at(op,k,m,src.to_i,data.length,dst.to_i,cap.to_i,written.to_i)
  end
  client=UwRosV2PlatformRobot::RobotClient.new(mem.to_i,0,send_call)
  raise unless client.encode_wire(key.to_i,[@BYTES])==want.to_i
end
""",
    ),
    "perl": (
        "Robot.pm",
        r"""
use strict; use warnings; use lib '.';
require $ENV{SDK_BINDING};
require $ENV{PLATFORM};
$|=1;
UwRosV2::set_indexed_carrier(sub {print join(" ",@_),"\n"; return int(<STDIN>);});
open my $f,'<','cases' or die;
while (<$f>) {
  my @r=split;
  my $client=UwRosV2::PlatformRobot->new_client($r[3],0,sub {
    my ($op,$k,$big,$m,$b)=@_; die if $big;
    return UwRosV2::call_raw_at($op,$k,$m,$r[4],scalar(@$b),@r[6..8]);
  });
  die unless $client->encode_wire($r[2],[@BYTES],0)==$r[0];
}
""",
    ),
    "php": (
        "robot.php",
        r"""<?php
use UwRosV2\Universal;
require getenv("SDK_BINDING");
require getenv("PLATFORM");
Universal::setIndexedCarrier(function (...$a) {
  fwrite(STDOUT,join(" ",$a)."\n"); fflush(STDOUT);
  return (int)fgets(STDIN);
});
foreach (file("cases",FILE_IGNORE_NEW_LINES) as $line) {
  $r=explode(" ",$line);
  $client=new UwRosV2\Platform\Robot((int)$r[3],0,
    function($op,$key,$big,$m,$data) use ($r) {
      if ($big) throw new Exception("unexpected endianness");
      return [Universal::callRawAt($op,$key,$m,$r[4],count($data),$r[6],$r[7],$r[8]),[]];
    });
  if ($client->encodeWire((int)$r[2],[@BYTES])[0] !== (int)$r[0]) throw new Exception($line);
}
""",
    ),
    "r": (
        "robot.R",
        r"""
source(Sys.getenv("SDK_BINDING"))
source(Sys.getenv("PLATFORM"))
reply <- file("stdin","r")
uwrosv2_set_indexed_carrier(function(...) {
  cat(paste(...,collapse=" "),"\n",sep="")
  flush(stdout())
  as.integer(readLines(reply,n=1))
})
for (s in readLines("cases")) {
  r <- strsplit(s," ",fixed=TRUE)[[1]]
  tx <- function(op,k,big,m,data) {
    stopifnot(!big)
    uwrosv2_call_raw_at(op,k,m,r[5],length(data),r[7],r[8],r[9])
  }
  client <- wros_robot_client(as.integer(r[4]),0,tx)
  stopifnot(client$encode_wire(r[3],as.raw(c(@BYTES)))==as.integer(r[1]))
}
close(reply)
""",
    ),
    "tcl": (
        "robot.tcl",
        r"""
source $::env(SDK_BINDING)
source $::env(PLATFORM)
proc invoke {args} {puts [join $args " "];flush stdout;return [gets stdin]}
::uwrosv2::set_indexed_carrier invoke
proc tx {op k big m data} {
 global r
 if {$big} {error "unexpected endianness"}
 return [::uwrosv2::call_raw_at $op $k $m [lindex $r 4] [llength $data] {*}[lrange $r 6 8]]
}
set f [open cases r]
while {[gets $f r]>=0} {
 if {[::uwrosv2_robot::encode_wire [lindex $r 2] {@LIST} 0 [lindex $r 3] tx] != [lindex $r 0]} {error $r}
}
close $f
""",
    ),
    "cl": (
        "robot.lisp",
        r"""
(load (sb-ext:posix-getenv "SDK_BINDING"))
(load (sb-ext:posix-getenv "PLATFORM"))
(uwrosv2-universal:set-indexed-carrier
 (lambda (&rest args) (format t "~{~a~^ ~}~%" args)
   (finish-output) (parse-integer (read-line))))
(with-open-file (stream "cases")
 (loop for line = (read-line stream nil nil) while line do
  (let ((start (position #\Space line)))
    (with-input-from-string (s line :start (1+ (position #\Space line :start (1+ start))))
      (destructuring-bind (key mem src n dst cap wr) (loop for x = (read s nil nil) while x collect x)
        (declare (ignore n))
        (let* ((tx (lambda (op k big m data) (assert (not big))
                     (uwrosv2-universal:call-raw-at op k m src (length data) dst cap wr)))
               (client (uwrosv2-robot:make-robot-client :memory-index mem :transport tx)))
          (assert (= (parse-integer line :end start)
                     (uwrosv2-robot:robot-encode-wire client key #(@LIST))))))))))
""",
    ),
}


def stage(folder, platform, env, lang, entry):
    filename, code = CLIENTS[lang]
    root = platform / lang
    env["PLATFORM"] = str(root / filename)
    package = folder / "uwrosv2/platform" / platform.name
    package.parent.mkdir(parents=True, exist_ok=True)
    package.symlink_to(root, target_is_directory=True)
    payload = list(map(str, bytes.fromhex(entry["wire_sample"]["guest_hex"])))
    return code.replace("@BYTES", ",".join(payload)).replace("@LIST", " ".join(payload))
