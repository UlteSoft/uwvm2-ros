"""Collect an explicit allowlist after all guest disks are closed and independently reviewed."""
import argparse
from io import BytesIO
from pathlib import Path
import re
import sys
import zipfile

from storage_readback import compare, save
from verify_observer_followup import (CASES, HOSTS, LANGS, canonical, parse, require, sha, verify, verify_archive)

HERE = Path(__file__).resolve().parent


def collect(root, sdk, campaigns):
    data = {}
    state = sdk / "platform/robot_state"
    sys.path.insert(0, str(state.parent))
    from robot_state.unattended import CODE

    def file(name, source):
        require(source.is_file() and not source.is_symlink(), "expected regular evidence " + str(source))
        require(name not in data and not name.endswith((".ext4",".key",".pfx")), "disallowed member")
        body = source.read_bytes()
        require(not re.search(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----",body), "private material")
        data[name] = body

    for f in ("run_ros_memory_types.py","observer_multimemory.py","verify_guest_sessions.py",
              "qemu_observer_rotation.py","verify_observer_rotation.py","qemu_observer_endpoints.py",
              "verify_observer_followup.py","package_observer_followup.py","check_observer_followup_rejections.py","storage_readback.py"):
        file("source/"+f, HERE/f)
    for f in ("endpoint_director.py","remote_lab.py","system_manager.py","system-manager.sh","managed.py","bench.py"):
        file("source/guest/"+f,HERE/"observer_continuity"/f)
    for f in (*CODE,"delivery.py","relay_https.py","renew_publisher.py"):
        file("source/sdk/"+f, state/f)
    file("source/delivery_service.py",state/"delivery_service.py")
    for f in ("wros-observer.service","wros-alert-inbox.service","wros-alert-relay.service",
              "wros-observer.service.d/delivery.conf","wros-renew.service","wros-duty.service",
              "wros-renew.timer","wros-duty.timer"):
        file("source/"+Path(f).name, state/"examples/unattended"/f)
    for client in (*LANGS[:-1],*("c-"+h for h in HOSTS)):
        file("layout/"+client+".json",root/"work/mixed-clients"/(client+".json"))
    for host in HOSTS:
        file("approvals/"+host+".json",root/"renew"/(host+"-reviews.json"))
        for batch,index in CASES:
            folder = root/"work"/batch/host/f"final-fleet-{index}"
            for f in ("review.json","serial.log","signed.readback","compressed.json","initial.json"):
                file(f"deploy/{host}/{batch}-{index}/"+f,folder/f)
        if host in HOSTS[:2]:
            file("memory/"+host+".json",root/("mem-"+host)/"results.json")
        else:
            file(f"memory/matrix-{host}.log",root/f"logs/confirm-matrix-{host}-kernel")
    file("memory/hw-aarch64.log",root/"logs/confirm-hw-aarch64-kernel")
    file("memory/guest-init.c",root/"tools/state-init.c")
    file("memory/qemu.py",root/"arm-matrix.py")
    for backend in ("matrix","hw"):
        file("memory/"+backend+".json",root/"build"/backend/"cases.json")
        file("memory/"+backend+".args",root/"build"/backend/"argv")
    station = root/"sign/build/private/ca2"
    for f in ("report.json","old.pem","issuer.pem","current.crl"):
        file("issuer/"+f,station/f)
    digest = parse(data["issuer/report.json"])["renewal"]["candidate"]["previous"]
    require(re.fullmatch("[a-f0-9]{64}",digest), "unexpected candidate name")
    for f in ("ready.json","request.der","publisher.pem"):
        file("issuer/"+f,station/"stage"/digest/f)
    for campaign in campaigns:
        folder = root/campaign
        for h in HOSTS:
            for f in ("boot-6.log","boot-4.log","boot-5.log","journal.json","system-review.json"):
                file(campaign+"/"+h+"/"+f,folder/h/f)
            record, = parse(data[campaign+"/"+h+"/system-review.json"])["results"]
            for eid in record["delivered"]:
                require(re.fullmatch("[a-f0-9]{32}",eid), "wrong message name")
                file(campaign+"/records/"+eid+".json", folder/"records"/(eid+".json"))
        timer,server = ("finaltimer","full") if campaign == "renew" else ("longtimer","long-full")
        file(campaign+"/timer.json",root/timer/"review.json")
        file(campaign+"/timer.log",root/timer/"boot-7.log")
        file(campaign+"/remote.json",root/"sign/build/private"/server/"report.json")
    for key in ("results.json", "snapshot.json"):
        file("installation/"+key,root/"installation"/key)
    for key in ("install-all.py", "install-check.py"):
        file("installation/"+key,root/key)
    file("installation/installer.py",sdk/"install/install.py")
    file("installation/ENDPOINTS.zh.md",state/"ENDPOINTS.zh.md")
    file("simulation/trajectories.jsonl",root/"trajectories.json")
    file("simulation/units.log",root/"logs/vendor-job")
    for name in ("paired.txt","summary.json","sha-hotspots.csv","elf-hotspots.csv","elf-collect","sha-collect",
                 "hash.rs","fast_sha256.rs","profile","build","elf-run","sha-run"):
        file("perf/"+name,root/"perf"/name)
    if "hour" in campaigns:
        file("perf/pressure.jsonl",root/"pressure.jsonl")
        file("perf/pressure-sampler.py",root/"sample.py")
    file("storage/history.json",HERE.parents[1]/"documents/runtime/observer-endurance-1215/incident-patterns.json")
    file("storage/first.json",root/"followup1.json")
    file("storage/interim.json",root/"interim.json")
    file("storage/last.json",root/"followup-final.json")
    file("storage/scope.json",root/"scope.json")
    file("storage/reader.py",root/"read-incident.py")
    for f in ("review.json","serial.log","signed.readback","compressed.json","initial.json"):
        file("replay/"+f,root/"work/rerun/i686/final-fleet-0"/f)
    for key, item in (("first.json","first-anomaly-sample.json"),("second.json","cross-anomaly-sample.json"),
                      ("methods.json","views1/results.json"),("late.json","last-anomaly-sample.json"),
                      ("late-methods.json","views2/results.json"),("diagnosis.py","cross-read.py"),
                      ("extent.log","incident-extents.log"),("audit.py","audit-disks.py"),
                      ("audited.json","re-audit/reviews.json"),("tests.log","logs/final-storage")):
        file("incident/"+key, root/item)
    file("source/test_storage_readback.py",HERE/"test_storage_readback.py")
    file("excluded/aarch64-early-stop.log",root/"boot4/aarch64/boot-6.log")
    return data


def package(root, sdk, output):
    data = collect(root, sdk, ("renew","hour"))
    result = verify(data.__getitem__, ("renew","hour"))
    data["summary.json"] = canonical(result)
    data["hashes.json"] = canonical({name:sha(body) for name,body in data.items()})
    archive = BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=7) as bundle:
        for name,body in sorted(data.items()):
            bundle.writestr(zipfile.ZipInfo(name),body,compress_type=zipfile.ZIP_DEFLATED)
    path = output/"observer-followup.zip"
    output.mkdir(mode=0o700)
    save(path,archive.getvalue())
    checksum = compare(path,path.with_suffix(".inconsistent"))["sha256"]
    require(checksum==sha(archive.getvalue()) and verify_archive(path,checksum)==result, "invalid archive")
    save(output/"observer-followup.sha256", (checksum+"  "+path.name+"\n").encode())
    import json
    save(output/"summary.json",(json.dumps(result,indent=2)+"\n").encode())
    print("VERIFIED",checksum,len(data),"members",len(archive.getvalue()),"bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root","sdk","output"):
        parser.add_argument("--"+key,type=Path,required=True)
    args = parser.parse_args()
    package(args.root,args.sdk,args.output)
