"""Cross-check frames with ROS1 roscpp and Cyclone DDS C++ serializers.

Inputs are the same pinned message sources used in the upstream audit. No ROS
master, DDS participants, or devices are used. CDR uses layout-equivalent IDL.
Unitree uses its checked-in SDK2 class and generated read/write templates.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from upstream_matrix import inputs, ros_store, checked, REFERENCE
from observation_cases import edits
from run_scene_vm import verify_gate, sha
from relay import verify_output

COMMON = r"""
#include <vector>
#include <fstream>
#include <iostream>
#include <string>
#include <cstdint>
using Bytes = std::vector<uint8_t>;
template<typename T> bool verify(Bytes data);
template<typename T> int run(const char *name) {
  std::ifstream f(std::string(name)+".bin",std::ios::binary);
  if(!f) return 1;
  unsigned count=0;
  while(f.peek()!=EOF) {
    uint32_t n=0;
    if(!f.read(reinterpret_cast<char*>(&n),4) || !n || n>1048576) return 2;
    Bytes data(n);
    if(!f.read(reinterpret_cast<char*>(data.data()),n) || !verify<T>(data)) {
      std::cerr << "mismatch " << name << " #" << count << std::endl;
      return 3;
    }
    ++count;
  }
  std::cout<<name<<" "<<count<<std::endl;
  return count==0;
}
"""
CDR = r"""
#include "Records.hpp"
#include <unitree/idl/go2/BmsState_.hpp>
namespace cdr=org::eclipse::cyclonedds::core::cdr;
template<typename T> bool verify(Bytes data) {
  if(data.size()<=4 || data[0] || data[1]>1 || data[2] || data[3]>3) return false;
  auto order=data[1] ? cdr::endianness::little_endian : cdr::endianness::big_endian;
  cdr::basic_cdr_stream rd(order), wr(order);
  const auto size=data.size()-4-data[3];
  T msg;
  rd.set_buffer(data.data()+4,size);
  if(!cdr::read(rd,msg,false) || rd.position()!=size) return false;
  if(size<1) return false;
  cdr::basic_cdr_stream short_rd(order);
  T rejected;
  short_rd.set_buffer(data.data()+4,size-1);
  if(cdr::read(short_rd,rejected,false)) return false;
  Bytes out(size,0);
  wr.set_buffer(out.data(),out.size());
  if(!cdr::write(wr,msg,false) || wr.position()!=size) return false;
  return std::equal(out.begin(),out.end(),data.begin()+4);
}
"""
ROS1 = r"""
#include <ros/serialization.h>
template<typename T> bool verify(Bytes data) {
  namespace s=ros::serialization;
  T msg;
  s::IStream in(data.data(),data.size());
  s::deserialize(in,msg);
  if(in.getLength()!=0 || s::serializationLength(msg)!=data.size()) return false;
  T partial;
  s::IStream short_in(data.data(),data.size()-1);
  try {
    s::deserialize(short_in,partial);
    return false;
  } catch (const s::StreamOverrunException&) {}
  Bytes out(data.size(),0);
  s::OStream dst(out.data(),out.size());
  s::serialize(dst,msg);
  return !dst.getLength() && out==data;
}
"""


def checked_files(args, platform, entry, reference):
    sources, files = inputs(args, platform)
    checked(sources == reference["sources"], platform)
    frames = [
        bytes.fromhex(x) for x in json.loads((args.reference / (platform + ".vectors.json")).read_text())
    ]
    from hashlib import sha256

    checked(
        [sha256(x).hexdigest() for x in frames]
        == [reference["sample"], *[f["input"] for f in reference["fields"]]],
        platform,
    )
    frames.extend(bytes.fromhex(x) for x in reference["extra_frames"])
    obs = entry["observation"]
    if obs["mode"] == 3:
        frames = [x for x in frames if len(x) != 32]
    frames += [e.expected for e in edits(obs, frames[-1])]
    (args.output / (platform + ".bin")).write_bytes(
        b"".join(len(x).to_bytes(4, "little") + x for x in frames)
    )
    return files, len(frames)


def idl_types(store, root, unitree):
    types = {}

    def render(t):
        kind, val = t
        if kind.name == "BASE":
            name, limit = val
            if name == "string" and limit:
                return f"string<{limit}>"
            return {
                "bool": "boolean",
                "float32": "float",
                "float64": "double",
                "byte": "octet",
                "char": "octet",
            }.get(name, name)
        if kind.name == "NAME":
            return struct_def(val)
        if kind.name == "SEQUENCE":
            elem, n = val
            bound = f", {n}" if n else ""
            return f"sequence<{render(elem)}{bound}>"
        raise ValueError(t)

    def struct_def(key):
        if key in types:
            return types[key][0]
        rows = []
        for i, (name, ty) in enumerate(store.fielddefs[key][1]):
            keyname = name if unitree else f"v{i}"
            suffix = ""
            if ty[0].name == "ARRAY":
                ty, count = ty[1]
                suffix = f"[{count}]"
            typ = render(ty)
            if unitree and typ == "int8":
                typ = "uint8"
            rows.append(f"  {typ} {keyname}{suffix};")
        name = "BmsState_" if unitree else "Msg" + str(len(types))
        types[key] = (name, "\n".join([f"@final struct {name} {{", *rows, "};"]))
        return name

    top = struct_def(root)
    return "\n".join(x[1] for x in types.values()), top


def test(args, group, registry, report):
    d = args.output
    env = os.environ.copy()

    def run(*cmd, capture=False):
        return subprocess.run(
            list(map(str, cmd)),
            cwd=d,
            env=env,
            check=True,
            stdout=subprocess.PIPE if capture else None,
            text=True,
            timeout=300,
        ).stdout

    includes = []
    idl = []
    main = []
    counts = {}
    targets = {}
    ros = args.ros1
    prefix = args.dds
    if group == "cdr":
        env["LD_LIBRARY_PATH"] = str(prefix / "lib")
    else:
        env["PYTHONPATH"] = os.pathsep.join(
            map(
                str,
                [ros / "genmsg-0.6.0/src", ros / "gencpp-0.7.0/src", ros / "empy-3.3.4", env["PYTHONPATH"]],
            )
        )
        (d / "include").mkdir()
    generated = {}
    for p, entry in registry.items():
        obs = entry["observation"]
        if p in REFERENCE or (obs["format"] == "ros1") != (group == "ros1"):
            continue
        files, counts[p] = checked_files(args, p, entry, report[p])
        root, store = ros_store(obs, files)
        pkg, _, cls = root.split("/")
        if group == "cdr":
            text, top = idl_types(store, root, p == "unitree")
            if p == "unitree":
                (d / "Unitree.idl").write_text(
                    "module unitree_go { module msg { module dds_ {\n" + text + "\n}; }; };\n"
                )
                typ = "unitree_go::msg::dds_::BmsState_"
            else:
                namespace = "P" + str(len(idl))
                idl.append("module " + namespace + " {\n" + text + "\n};")
                typ = namespace + "::" + top
        else:
            for path, body in files.items():
                if not path.endswith(".msg"):
                    continue
                name = Path(path).stem
                package = pkg if name == cls else "std_msgs" if name == "Header" else pkg
                key = package + "/" + name
                if key in generated:
                    checked(generated[key] == body, key)
                generated[key] = body
            typ = pkg + "::" + cls
            includes.append(f"#include <{pkg}/{cls}.h>")
        targets[p] = root
        main.append(f'  if(run<{typ}>("{p}")) return 1;')
    if group == "cdr":
        (d / "Records.idl").write_text("\n".join(idl) + "\n")
        for file in ["Unitree", "Records"]:
            run(prefix / "bin/idlc", "-l", "cxx", "-x", "final", file + ".idl")
        # idlc emits the missing get_type_props specialization. Both translation
        # units compile with the original OEM header, never the generated class.
        (d / "Unitree.hpp").write_text("#include <unitree/idl/go2/BmsState_.hpp>\n")
        extra = [
            "Unitree.cpp",
            "Records.cpp",
            "-I" + str(args.sdk / "src/platform/unitree/upstream/sdk2/include"),
            "-I" + str(prefix / "include/ddscxx"),
            "-I" + str(prefix / "include"),
            "-L" + str(prefix / "lib"),
            "-lddscxx",
            "-lddsc",
            "-pthread",
        ]
    else:
        packages = set()
        for key, body in generated.items():
            package, cls = key.split("/")
            (d / "msg" / package).mkdir(parents=True, exist_ok=True)
            (d / "include" / package).mkdir(exist_ok=True)
            (d / "msg" / (key + ".msg")).write_bytes(body)
            packages.add(package)
        gen = ros / "gencpp-0.7.0"
        for key in sorted(generated):
            package = key.split("/")[0]
            run(
                sys.executable,
                gen / "scripts/gen_cpp.py",
                "-p",
                package,
                "-o",
                d / "include" / package,
                "-e",
                gen / "scripts",
                *[f"-I{x}:{d / 'msg' / x}" for x in sorted(packages)],
                d / "msg" / (key + ".msg"),
            )
        core = ros / "roscpp_core-0.7.3"
        extra = [
            "-Iinclude",
            "-I" + str(ros / "boost/usr/include"),
            *[
                "-I" + str(core / pkg / "include")
                for pkg in ["cpp_common", "rostime", "roscpp_serialization", "roscpp_traits"]
            ],
            core / "roscpp_serialization/src/serialization.cpp",
        ]
    src = group + ".cpp"
    (d / src).write_text(
        "\n".join([COMMON, *includes, CDR if group == "cdr" else ROS1, "int main(){", *main, "return 0;}"])
    )
    run("/usr/bin/g++", "-std=c++17", "-O1", src, *extra, "-o", group)
    result = run("./" + group, capture=True)
    checked(dict((k, int(v)) for k, v in (x.split() for x in result.splitlines())) == counts, group)
    return [
        dict(
            platform=p,
            type=targets[p],
            frames=n,
            truncated_rejected=n,
            codec=group,
            guest_input=sha(d / (p + ".bin")),
            native_header=p == "unitree",
            result="PASS",
        )
        for p, n in counts.items()
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("sdk", "reference", "interfaces", "aimdk", "output", "dds", "ros1"):
        parser.add_argument("--" + k, type=lambda v: Path(v).resolve(), required=True)
    parser.add_argument("--groups", choices=["ros1", "cdr"], nargs="+", default=["ros1", "cdr"])
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output)
    args.output.mkdir(parents=True, exist_ok=False)
    registry = json.loads((args.sdk / "src/platform/platform_contracts.json").read_text())["platforms"]
    ref = args.reference / "report.json"
    report = {r["platform"]: r for r in json.loads(ref.read_text())["rows"]}
    rows = []
    checked(
        {x for x in registry if x not in REFERENCE} == {x for x in report if x not in REFERENCE},
        "reference scope",
    )
    proof = {}
    if "cdr" in args.groups:
        unitree = args.sdk / "src/platform/unitree/upstream/sdk2/include/unitree/idl/go2/BmsState_.hpp"
        proof["unitree_go/BmsState_.hpp"] = sha(unitree)
        for dep in ("libddscxx.so", "libddsc.so", "libcycloneddsidlcxx.so"):
            proof[dep] = sha(args.dds / "lib" / dep)
    if "ros1" in args.groups:
        proof["serialization.h"] = sha(
            args.ros1 / "roscpp_core-0.7.3/roscpp_serialization/include/ros/serialization.h"
        )
        proof["msg.h.template"] = sha(args.ros1 / "gencpp-0.7.0/scripts/msg.h.template")
    for g in args.groups:
        rows += test(args, g, registry, report)
    (args.output / "native.json").write_text(
        json.dumps(dict(reference=sha(ref), dependencies=proof, rows=rows), indent=2) + "\n"
    )
    print(len(rows), "message types", sum(x["frames"] for x in rows), "frames")


if __name__ == "__main__":
    main()
