"""Check that semantic verification also rejects inconsistent inner records."""
import argparse
from pathlib import Path
import zipfile

from verify_observer_followup import canonical, parse, require, verify, verify_archive


def rejections(records, campaigns):
    verify(records.__getitem__, campaigns)
    refused = []
    def test(name, key, alter):
        alternate = alter(records[key])
        require(alternate != records[key], "ineffective test "+name)
        try:
            verify(lambda file: alternate if file == key else records[file], campaigns)
        except (ValueError, IndexError, KeyError):
            refused.append(name)
            return
        raise RuntimeError("accepted inconsistent evidence "+name)

    def modify(action):
        def changed(raw):
            obj = parse(raw)
            action(obj)
            return canonical(obj)
        return changed

    test("wrong memory index","layout/rust.json",
         modify(lambda r:r["layout"]["driver.connect"].update(index=0)))
    test("ADM omitted","layout/go.json",modify(lambda r:r["layout"]["feedback.submit"].update(ignored=0)))
    test("missing language","deploy/i686/languages-0/review.json",modify(lambda r:r["results"].pop()))
    test("wrong observed data","deploy/arm/multi-0/review.json",
         modify(lambda r:r["results"][0].update(observation="0"*64)))
    test("missing approval","deploy/aarch64/abi-2/review.json",
         modify(lambda r:r["results"][0].update(approval="0"*64)))
    test("changed issuer","issuer/publisher.pem",lambda b:b+b"\n")
    test("missing installation","installation/results.json",modify(lambda r:r.pop("swift")))
    test("wrong ARM capability","memory/hw-aarch64.log",lambda b:b.replace(b"HWCAP2_MTE=1",b"HWCAP2_MTE=0"))
    test("atomic test omitted","memory/x86_64.json",modify(lambda r:r["cases"].pop()))
    test("wrong historical control","storage/interim.json",
         modify(lambda r:r["rows"][0]["samples"][0].update(direct="0"*64)))
    test("suppressed guest OOM","renew/arm/boot-4.log",lambda b:b.replace(b"oom_kill=1",b"oom_kill=0"))
    test("wrong service account","renew/i686/boot-5.log",lambda b:b.replace(b"inbox=24005",b"inbox=0"))
    test("changed journal","renew/x86_64/journal.json",modify(lambda r:r["record"].update(resolved=0)))
    test("unacknowledged failure","renew/remote.json",modify(lambda r:r["receipts"].pop()))
    test("timer unit changed","source/wros-renew.timer",lambda b:b+b"\n")
    test("omitted quarantine","incident/audited.json",modify(lambda r:r.pop("work/multi/i686/final-fleet-0")))
    test("wrong direct stream","incident/audited.json",
         modify(lambda r:r["work/multi/i686/final-fleet-0"]["direct"].update(sha256="0"*64)))
    if "hour" in campaigns:
        test("short observation","hour/aarch64/system-review.json",
             modify(lambda r:r["results"][0].update(duration_ns=1)))
        test("wrong ACK","hour/remote.json",
             modify(lambda r:r["receipts"][0]["ack"].update(sha256="0"*64)))
    return refused


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive",type=Path)
    parser.add_argument("--sha256",required=True)
    args = parser.parse_args()
    verify_archive(args.archive,args.sha256)
    with zipfile.ZipFile(args.archive) as archive:
        raw = {name:archive.read(name) for name in archive.namelist()}
    print("REJECTED",len(rejections(raw, ("renew","hour"))))
