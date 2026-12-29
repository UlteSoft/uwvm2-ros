"""Original ABB RWS implementations with in-memory, failing HTTP transport."""

import json
import os
import subprocess
import sys
from pathlib import Path

from evidence import ROOT, SDK, check, digest, guard, names

folder = ROOT / "cpp/abb"
site = SDK / "src/platform/abb/upstream/abb_librws"
repo = Path(os.environ.get("ABB_REPO", SDK / ".tmp/abb-upstream/abb_librws"))
revision = json.loads((site / "UPSTREAM.json").read_bytes())["commit"]
include = site / "include"
lib = ROOT / "tools/usr/lib/x86_64-linux-gnu"
env = dict(os.environ, LD_LIBRARY_PATH=str(lib))


def prepare():
    check(
        subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", revision + "^{commit}"], text=True
        ).strip()
        == revision,
        revision,
    )
    sources = []
    for name in [
        "rws_client",
        "rws_common",
        "rws_interface",
        "rws_poco_client",
        "rws_rapid",
        "rws_state_machine_interface",
    ]:
        unit = folder / (name + ".cpp")
        src = subprocess.check_output(["git", "-C", str(repo), "show", revision + ":src/" + unit.name])
        if name == "rws_poco_client":
            pos = src.index(b"POCOClient::POCOResult POCOClient::makeHTTPRequest(")
            src = (
                b"#include <iostream>\nextern std::string captured;\n"
                + src[:pos]
                + b"""
POCOClient::POCOResult POCOClient::makeHTTPRequest(const std::string& method,const std::string& uri,const std::string& content){
    ::captured += method+" "+uri+" "+content+"\\n";
    return POCOResult();
}
POCOClient::POCOResult POCOClient::webSocketConnect(const std::string&,const std::string&,const Poco::Int64){throw std::runtime_error("websocket blocked");}
POCOClient::POCOResult POCOClient::webSocketReceiveFrame(){throw std::runtime_error("websocket blocked");}
void POCOClient::webSocketShutdown(){}
"""
                + src[src.index(b"std::string POCOClient::findSubstringContent(") :]
            )
        unit.write_bytes(src)
        sources.append(unit)
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(compile_one, sources))


def compile_one(path):
    subprocess.run(
        [
            os.environ["CXX"],
            "-std=c++17",
            "-I" + str(ROOT / "tools/usr/include"),
            "-I" + str(folder),
            "-I" + str(include),
            "-c",
            str(path),
            "-o",
            str(path.with_suffix(".o")),
        ],
        check=True,
    )


def probes():
    found = json.load(open(folder / "ast.json"))
    expressions = {
        "RWSInterface": "client",
        "RWSClient": "rws",
        "RWSStateMachineInterface": "client",
        "Services": "client.services()",
        "POCOClient": "http",
        "TriBool": "tri",
    }
    for s in ["SG", "Main", "EGM", "Watchdog", "Utility", "RAPID"]:
        expressions[s] = "client.services()." + s.lower() + "()"
    code = [
        """#include <iostream>
#include "abb_librws/rws_state_machine_interface.h"
using namespace abb::rws;
using R = RWSStateMachineInterface;
std::string captured;
int main(){
  R client("offline.invalid");
  POCOClient http("offline.invalid",80,"","");
  TriBool tri;
  RWSClient rws("offline.invalid");
  using Subs = RWSClient::SubscriptionResources;
  Subs subs;
  const auto& items = subs.getResources();
  if (!items.empty()) return 2;
  subs.add("/fixture", Subs::LOW);
  subs.addIOSignal("aux", Subs::MEDIUM);
  subs.addRAPIDPersistantVariable(RWSClient::RAPIDResource("T", "M", "x"), Subs::HIGH);
  if (items.size()!=3) return 3;
  R::SGSettings sg; R::EGMSettings egm; std::string text;
  JointTarget joint; RobTarget rob; SpeedData speed; Pose pose;
  RWSInterface::MechanicalUnitDynamicInfo dyn;
  RWSInterface::MechanicalUnitStaticInfo stat;
"""
    ]
    types = {
        "const FileResource &": 'RWSClient::FileResource("fixture")',
        "const RAPIDResource &": 'RWSClient::RAPIDResource("T", "M", "x")',
        "const Coordinate &": "RWSClient::Coordinate{}",
        "const SubscriptionResources &": "subs",
        "const std::string &": '"fixture"',
        "const float": "1.25f",
        "const bool": "false",
        "const Poco::Int64": "10",
        "const unsigned int": "1u",
        "unsigned int": "1u",
        "std::string *": "&text",
        "const SGSettings &": "sg",
        "SGSettings *": "&sg",
        "EGMSettings *": "&egm",
        "const EGMSettings &": "egm",
        "const JointTarget &": "joint",
        "JointTarget *": "&joint",
        "const RobTarget &": "rob",
        "RobTarget *": "&rob",
        "const SpeedData &": "speed",
        "Pose *": "&pose",
        "MechanicalUnitDynamicInfo &": "dyn",
        "MechanicalUnitStaticInfo &": "stat",
        "const RWSClient::FileResource &": 'RWSClient::FileResource("fixture")',
        "const RWSClient::Coordinate &": "RWSClient::Coordinate{}",
    }
    # The old regex extractor missed the public RWSClient methods. Keep them
    # outside the fixed inventory even when we can observe their behavior.
    for n in sorted(set(names("abb")) | {k for k in found if k.startswith("RWSClient::")}):
        if n not in found:
            continue
        owner, method = n.split("::")
        if (
            owner not in expressions
            or "webSocket" in method
            or ("Subscription" in method and n != "RWSClient::startSubscription")
        ):
            continue
        sig = found[n][0][-1]
        params = list(filter(None, sig.split("(")[1].split(")")[0].split(", ")))
        if set(params) - types.keys():
            continue
        args = ",".join(types[p] for p in params)
        call = f"{expressions[owner]}.{method}({args})"
        code.append(
            "captured.clear();try { "
            + call
            + '; } catch (const std::runtime_error& e) { if(captured.empty()) throw; captured+="exception:"; captured+=e.what(); }'
        )
        code.append(
            'std::cout<<"'
            + n
            + ' "; for(unsigned char b:captured){const char *v="0123456789abcdef";std::cout<<v[b>>4]<<v[b&15];} std::cout<<std::endl;'
        )
    code.append("""
  auto observed = [](std::string key, bool ok, const std::string& value){
    if(!ok || value.empty()) throw std::runtime_error(key);
    std::cout << key << " ";
    for(unsigned char b: "value:" + value){
        const char* hex="0123456789abcdef";
        std::cout << hex[b>>4] << hex[b&15];
    }
    std::cout << std::endl;
  };
  TriBool f(false), t(true);
  observed("TriBool::isFalse",f.isFalse() && !t.isFalse() && !tri.isFalse(), std::to_string(f.isFalse()));
  observed("TriBool::isTrue",t.isTrue() && !f.isTrue() && !tri.isTrue(), std::to_string(t.isTrue()));
  observed("TriBool::isUnknown",tri.isUnknown() && !f.isUnknown() && !t.isUnknown(),std::to_string(tri.isUnknown()));
  auto states=tri.toString()+","+f.toString()+","+t.toString();
  observed("TriBool::toString",states=="unknown,false,true",states);
  auto content=http.findSubstringContent("A<tag>value</tag>B","<tag>","<");
  observed("POCOClient::findSubstringContent",content=="value" && http.findSubstringContent("absent","<",">").empty(),content);
  R independent("offline.invalid");
  auto& srv=client.services();
  observed("RWSStateMachineInterface::services",&srv==&client.services() && &srv!=&independent.services(), "per instance");
  observed("SubscriptionResources::getResources",&items==&subs.getResources(),std::to_string(items.size()));
  observed("SubscriptionResources::add",items[0].resource_uri=="/fixture" && items[0].priority==Subs::LOW,items[0].resource_uri);
  observed("SubscriptionResources::addIOSignal",items[1].resource_uri=="/rw/iosystem/signals/aux;state" && items[1].priority==Subs::MEDIUM,items[1].resource_uri);
  observed("SubscriptionResources::addRAPIDPersistantVariable",items[2].resource_uri=="/rw/rapid/symbol/data/RAPID/T/M/x;value" && items[2].priority==Subs::HIGH,items[2].resource_uri);
""")
    for method in ("egm", "sg", "main", "rapid", "utility", "watchdog"):
        code.append(
            f'observed("Services::{method}", &srv.{method}()==&client.services().{method}() && &srv.{method}()!=&independent.services().{method}(), "per instance");'
        )
    for owner, obj in (("RWSInterface", "client"), ("RWSClient", "rws")):
        code.append(f"""
  {{
    {owner} fresh("offline.invalid");
    auto all={obj}.getLogText(false),last={obj}.getLogTextLatestEvent(false);
    observed("{owner}::getLogTextLatestEvent",fresh.getLogTextLatestEvent(false).empty() && last.size()>0,last);
    observed("{owner}::getLogText",fresh.getLogText(false).empty() && all.find("1. ")==0 && all.size()>last.size(),all);
  }}""")
    code.append("}")
    path = folder / "probe.cpp"
    path.write_text("\n".join(code))
    compile_one(path)
    subprocess.run(
        [
            os.environ["CXX"],
            *map(str, sorted(folder.glob("rws_*.o"))),
            str(path.with_suffix(".o")),
            "-L" + str(lib),
            "-lPocoNet",
            "-lPocoFoundation",
            "-lPocoXML",
            "-o",
            str(folder / "test"),
        ],
        check=True,
        env=env,
    )


if __name__ == "__main__":
    guard()
    if "--reuse" not in sys.argv:
        prepare()
    probes()

    def capture():
        run = subprocess.run([str(folder / "test")], capture_output=True, env=env, timeout=60, check=True)
        observations = {}
        for line in run.stdout.decode().splitlines():
            name, data = line.split(" ", 1)
            value = bytes.fromhex(data)
            # Log and accessor probes may first have an empty transport observation.
            check(not observations.get(name), name)
            observations[name] = value
        return observations

    calls = capture()
    check(calls == capture(), "unstable RWS requests")
    records = {}
    for k, v in calls.items():
        if v.startswith(b"value:"):
            records[k] = dict(level="abb_value", trace=v.decode(), observation=digest(v), revision=revision)
            continue
        if not v:
            continue
        check(v.startswith((b"GET ", b"POST ", b"DELETE ", b"PUT ")), k)
        records[k] = dict(
            level="http",
            trace=v.decode(),
            observation=digest(v),
            requests=len(v.split(b"exception:")[0].splitlines()),
            revision=revision,
            exception=b"exception:" in v,
        )
    print(len(records), len(calls))
    baseline = set(names("abb", True))
    ast = json.loads((folder / "ast.json").read_bytes())
    extra = {k: dict(r, declaration=ast[k]) for k, r in records.items() if k not in baseline}
    check(all(n.startswith("RWSClient::") for n in extra), extra.keys())
    supplemental = json.loads((folder / "index.json").read_bytes())["additional_declarations"]
    check(extra.keys() <= supplemental.keys(), "missing supplementary declaration")
    for key, decl in supplemental.items():
        extra.setdefault(key, dict(declaration=decl, level="declaration"))
    (ROOT / "results/abb_extra.json").write_text(json.dumps(extra, sort_keys=True))
    (folder / "calls.json").write_text(json.dumps({k: v for k, v in records.items() if k in baseline}))
    from abb_run import report

    report()
