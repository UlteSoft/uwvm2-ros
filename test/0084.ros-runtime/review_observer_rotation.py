"""Reconcile private lab signing and commissioning logs, never a production approval service."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from verify_guest_sessions import disk
from verify_guest_storage import sha, direct
from verify_industrial_deployment import HOSTS, require


def review(directory, logs, deployers, known, host):
    root = directory / host / "final-fleet-0"
    image = root / "signed.ext4"
    log = (root / "serial.log").read_text()
    issues = (logs / ("issue-" + host)).read_text()
    old, = [h for h in known if h["host"] == host]
    require("LAB_COMPLETE" in log and log.count("preserved VM state") == 2 and
            "STATE_SIGNED_FAILED" not in log and "INFO deployment attempt" not in log, "commissioning failed")
    manifests = [json.loads(line)["manifest"] for line in issues.splitlines() if line.startswith('{"status":"VERIFIED"')]
    approvals = dict(re.findall(r"^LAB_REVIEW (\S+) observer=([a-f0-9]{64})$", log, re.M))
    require(len(manifests) == len(approvals) == 2, "missing releases")
    require(sha(image) == direct(image), "commissioned disk mismatch")
    releases = []
    for i, m in enumerate(manifests):
        role = f"abi-0-{i}"
        require(m["algorithm"] == "ES384" and m["module_id"] == "main" and m["capabilities"] == 32 and
                m["version"] == i + 1 and base64.b64decode(m["sha256"]).hex() == old["wasm"], "unexpected module")
        files = {}

        def read(name):
            raw = disk(image, name)
            require(raw, f"no {name}")
            files[name] = hashlib.sha256(raw).hexdigest()
            return raw

        view = f"bundle/{role}/"
        trust = f"trust/{role}/"
        vm, driver = ET.fromstring(read(view + "deployment.xml"))
        for name in ("rights.xml", "guest.wasm", "provider"):
            read(view + name)
        require(files[view+"rights.xml"] == old["rights"] and vm.get("sha256") == files[view+"guest.wasm"] and
                driver.get("sha256") == files[view+"provider"] and vm.get("engine") == "interpreter"
                and vm.get("robot-state-version") == "tesla-optimus-site-full@1.0.0", "unexpected capabilities")
        spki, = m["signer_spkis"]
        for scope in ("admission", "vm"):
            policy = read(trust + scope + ".policy").decode().splitlines()
            require(f"policy_version={i+1}" in policy and f"state_dir=/run/abi-0-0-{scope}" in policy and
                    f"trust_root=/trust/{role}-root.pem" in policy and
                    f"module=main|uwvm2|{spki}|{i+1}|0|32|ES384" in policy, "policy or rollback root changed")
        for name in ("bin/runtime-" + role, "bin/wros-deployer", "trust/" + role + "-root.pem", trust+"publisher.pem"):
            read(name)
        require(files["bin/wros-deployer"] == sha(deployers / host / "wros-deployer"), "unreviewed deployer")
        releases.append(dict(role=role, approval=approvals[role], artifacts=files, spki=spki,
             signer=files[trust+"publisher.pem"], manifest=files[view+"deployment.xml"],
             starts=m["not_before"], expires=m["not_after"]))
    require(all(releases[0][key] != releases[1][key] for key in ("spki","signer","approval","manifest")),
            "did not rotate")
    return dict(source=sha(image), log=sha(root / "serial.log"), releases=releases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("source", "logs", "deployers", "prior", "output"):
        parser.add_argument("--"+arg, type=Path, required=True)
    args = parser.parse_args()
    groups = {}
    for host in HOSTS:
        groups[host] = review(args.source, args.logs, args.deployers, json.loads(args.prior.read_bytes()), host)
        print(host, "two releases reviewed", flush=True)
    args.output.write_text(json.dumps(groups, indent=2)+"\n")
