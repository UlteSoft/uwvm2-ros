"""Reconcile each build with the signed ext4 image, deployer receipt and site log.

Run only on unmounted, disposable lab disks. The lab contains work/host,
work/compiled and one work/<batch>/<host>/final-fleet-<index> per target.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import runpy
import sys
import xml.etree.ElementTree as ET

from verify_industrial_deployment import HOSTS, TARGETS, PROFILES, CONTRACTS, require, sha, valid
from verify_robot_state_completion import roles, signed_payload


def disk(image, path):
    return subprocess.check_output(["/usr/sbin/debugfs", "-R", "cat /" + path, image],
                                   stderr=subprocess.PIPE)


CLIENTS = ("rust", "wat", "cpp", "objc", "objcpp", "as")
COMMANDS = ("swift", "ada", "moonbit", "csharp", "visual-basic", "fsharp")

NATIVE = ("d", "fortran", "nim", "odin", "zig")
MANAGED = ("java", "kotlin", "go", "js", "typescript", "lua", "ruby", "tcl")
OTHERS = ("pascal", "py", "perl", "php")
WORKSPACE = ("r", "cl")
ALL_CLIENTS = CLIENTS + COMMANDS + NATIVE + MANAGED + OTHERS + WORKSPACE


def client_module(root, name):
    if name not in ("wat", "as", "cpp", "objc", "objcpp"):
        return root / "work/apps/robot_state" / name / "guest.wasm"
    if name in ("wat", "as"):
        return root / "work/one" / (name + ".wasm")
    tool = {"cpp": "c++", "objc": "objective-c", "objcpp": "objective-c++"}[name]
    return root / "work/frontend" / (tool + "-TESLA_OPTIMUS_SITE_FULL-wasm32.wasm")


def verify(root, host, index, batch, *, clients=(), deployer=None, inspect=None, aot_policy=None,
           rust_pair=False, client_image=None, client_images=None):
    from robot_state.commission import verify_receipt
    from robot_state.runtime_imports import session_imports
    from robot_state.deployment import signing_capabilities, startup_rights
    if client_images is not None:
        require(clients and client_image is None and not rust_pair and set(clients)==set(client_images),
                "one reviewed artifact per client")
    if client_image is not None:
        require(len(clients) == 1 and not rust_pair, "one client image per deployment")
    target = TARGETS[index]
    names = clients or ("c",) * len(PROFILES)
    labels = [f"abi-0-{i}" for i in range(len(names))] if clients else roles(index)
    profiles = (PROFILES[0],) * len(names) if clients else PROFILES
    grants = (CONTRACTS[0],) * len(names) if clients else CONTRACTS
    if rust_pair:
        require(not clients, "Rust pair requires its own disk")
        names = ("rust",) * (2 * len(PROFILES))
        labels += [f"abi-{index}-{i}" for i in range(len(PROFILES), len(names))]
        profiles = PROFILES * 2
        grants = CONTRACTS * 2
    folder = root / "work" / batch / host / ("final-fleet-" + str(index))
    image = folder / "signed.ext4"
    serial = (folder / "serial.log").read_text()
    staged = {name: h for h, name in (line.split(" ", 1) for line in (folder / "signed.readback").read_text().splitlines())}
    suffix = "" if clients else f"-{index}"
    logs = (root / "logs" / f"{batch}-{host}{suffix}").read_text()
    binaries = root / "work/host" / host
    require(serial.count("LAB_COMPLETE") == 1 and serial.count("SITE_DATA_PASS") == len(names)
            and serial.count("OBSERVED ") == len(names) and "FAILED" not in serial, "incomplete run")
    require(signed_payload(image, "/bin/runtime-signed", binaries / "uwvm2-ros") == staged["bin/runtime-signed"],
            "runtime changed")
    for name in ("wros-deployer", "uwvm2-ros"):
        local = (deployer / host if deployer and name == "wros-deployer" else binaries) / name
        require(sha(local) == staged["bin/" + name] == sha256(disk(image, "bin/" + name)).hexdigest(),
                f"{name} changed")
    receipts = [json.loads(data) for data in re.findall(r'^\{\n  "schema": "wros-deploy/2",.*?^\}', serial, re.M | re.S)]
    require(len(receipts) == len(names), "receipt count")
    # Per-role diagnostics remain on disk. The deployment CLI overwrites
    # latest.json and consent.log between roles, leaving the final pair.
    require(json.loads(disk(image, "run/latest.json")) == receipts[-1], "final audit copy")
    approvals = re.findall(rb"^APPROVAL observer=([0-9a-f]{64})$", disk(image, "run/consent.log"), re.M)
    require(approvals == [receipts[-1]["approval_sha256"].encode()], "final approval mismatch")
    rows = []
    for role, profile, grant, receipt, language in zip(labels, profiles, grants, receipts, names, strict=True):
        use_aot = role not in roles(index) if rust_pair else index == 2
        reviewed_policy = aot_policy if use_aot else None
        where = f"{host}/{target}/{profile}/{role}"
        start = "bundle/" + role + "/"
        binary = root / "work/compiled" / host / target / (profile.replace("-", "_").upper()+".wasm")
        if clients:
            if client_images is not None:
                binary = client_images[language]
            else:
                binary = client_image if client_image is not None else client_module(root, language)
        elif rust_pair:
            binary = root / "work/rustguest" / (profile.replace("-", "_").upper() + "-" + target + ".wasm")
        data = binary.read_bytes()
        signed = disk(image, start + "guest.wasm")
        guest_hash = sha256(signed).hexdigest()
        original = sha256(data).hexdigest()
        if clients:
            require(f"MODEL {language} {original}" in logs, f"client mismatch {where}")
        require(signed.startswith(data) and len(signed) > len(data) and
                guest_hash == staged[start+"guest.wasm"] and
                f"GUEST {host} {target} {profile} {original}" in logs, f"Wasm mismatch {where}")
        require(f"RESULT {role} rc=0\nSITE_DATA_PASS\nOBSERVED {role}\n" in serial, f"peer result {where}")
        diagnostics = disk(image, "run/" + role + ".log")
        attempts = re.findall(rb"^INFO deployment attempt ([0-9a-f]{32})$", diagnostics, re.M)
        require(attempts == [receipt["attempt_id"].encode()], f"attempt mismatch {where}")
        for artifact in ("rights.xml", "deployment.xml"):
            require(sha256(disk(image, start + artifact)).hexdigest() == staged[start + artifact],
                    f"changed {artifact} {where}")
        require(receipt["manifest_sha256"] == staged[start + "deployment.xml"], f"manifest {where}")
        manifest = ET.fromstring(disk(image, start + "deployment.xml"))
        node, = manifest.findall("vm")
        require(node.get("sha256") == guest_hash and node.get("aot-policy") == reviewed_policy and
                node.get("engine") == ("aot" if use_aot else "interpreter"),
                f"unexpected engine or policy {where}")
        rights = ET.fromstring(disk(image, start + "rights.xml"))
        base = [("interface", {"name": name, "expose": "allow"}) for name in
                ("capability.open", "driver.connect", "driver.submit", "driver.result", "driver.disconnect")]
        base.append(("driver-resource", {"alias": "joint-state", "operation": grant.split("/", 2)[2],
                                         "access": "allow"}))
        require([(e.tag, e.attrib) for e in list(rights)[:6]] == base, f"unexpected ROS rights {where}")
        imports_count, permissions, denials = 7, 6, []
        if inspect:
            actual = inspect(data)
            session_imports(actual)
            expected_ros = {("uwvm_ros_v2", op) for op in
                            ("driver.connect", "driver.disconnect", "capability.open")}
            expected_ros |= {("uwvm_ros_v2.platform_extension.robot_state.v1", op) for op in
                             ("version", "profile", "feedback.take", "feedback.submit")}
            ros = [q for q in actual if q["module"] != "wasi_snapshot_preview1"]
            require(all(q["kind"] == 0 for q in actual) and len(ros) == 7 and
                    {(q["module"], q["name"]) for q in ros} == expected_ros, f"ROS imports {where}")
            if language in CLIENTS + NATIVE or language == "c":
                require(len(actual) == 7, f"unexpected command imports {where}")
        if language in COMMANDS + MANAGED + OTHERS + WORKSPACE:
            imports = actual
            fields = [q["name"] for q in imports if q["module"] == "wasi_snapshot_preview1" and q["kind"] == 0]
            require(fields and len(imports) == len(fields) + 7, "unexpected command imports")
            expected = ET.Element("recommendations")
            startup_rights(expected, fields, private_workspace=language in WORKSPACE)
            require(len(rights) == 6 + len(expected) and
                    list(map(ET.tostring, list(rights)[6:])) == list(map(ET.tostring, expected)),
                    f"unexpected startup rights {where}")
            denials = [node.get("name") for node in expected if node.get("expose") == "deny"]
            permissions += len(expected)
            imports_count = len(imports)
            mask = signing_capabilities(fields)
            require(disk(image, start + "cap") == str(mask).encode() and f"CAP {language} {mask}" in logs,
                    f"signature capability mismatch {where}")
        require(len(rights) == permissions, f"unexpected permission count {where}")
        verify_receipt(receipt, attempt=attempts[0].decode(), approval=receipt["approval_sha256"],
                       profile=profile+"@1.0.0", vm_digest=guest_hash, provider_digest=staged[start+"provider"],
                       runtime_digest=staged["bin/runtime-signed"], max_risk=6,
                       expected_startup_denials=denials, engine="aot" if use_aot else "interpreter")
        require(receipt["stage"] == "complete" and receipt["status"] == "PASS" and
                receipt["runtime_sha256"] == staged["bin/runtime-signed"] and
                all(receipt[x] is True for x in ("require_signed", "supervised", "runtime_elf_verified",
                    "deployer_attestation_enforced", "anti_ros1_ros2_bypass")) and
                all(receipt[x] is False for x in ("dev_shm_present", "run_shm_present")) and
                valid(receipt["approval_sha256"]) and valid(receipt["manifest_sha256"]) and
                receipt["observations_verified"] ==
                receipt["driver_elfs_verified"] == 1 and receipt["cgroup"]["memory_swap_max"] == 0,
                f"release policy {where}")
        vm, = receipt["vms"]
        driver, = receipt["drivers"]
        require(vm["engine"] == ("aot" if use_aot else "interpreter") and vm["imports_count"] == imports_count
                and vm["wasm_sha256"] == guest_hash and vm["exit_code"] == vm["unassessed_count"] == 0
                and vm["permissions_count"] == permissions and vm["max_effective_risk"] == receipt["max_risk_threshold"] == 6
                and vm["seccomp_enforced"] is True, f"VM policy {where}")
        require(driver["grant"] == grant and driver["observation_delivered"] is True and
                driver["sha256"] == staged[start+"provider"] ==
                signed_payload(image, "/" + start + "provider", binaries / "state-driver"), f"driver {where}")
        frame = disk(image, start+"res")
        require(frame[0] == 0 and sha256(frame).hexdigest() == staged[start+"res"], f"frame {where}")
        if profile == "agility-digit-site-full":
            require(f"DIGIT_NEWTON 1000 {len(frame)} " in logs, f"simulation {where}")
        rows.append(dict(host=host, target=target, language=language, profile=profile, engine=vm["engine"],
                         attempt=receipt["attempt_id"], approval=receipt["approval_sha256"],
                         manifest=receipt["manifest_sha256"], rights=staged[start + "rights.xml"], aot_policy=reviewed_policy,
                         diagnostics=sha256(diagnostics).hexdigest(), private_workspace=language in WORKSPACE,
                         runtime=receipt["runtime_sha256"], driver=driver["sha256"], signed=guest_hash,
                         wasm=original, deployer=staged["bin/wros-deployer"], imports=imports_count,
                         permissions=permissions, denied=denials, observation=staged[start+"res"], log=sha(folder/"serial.log")))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("--x86-batch", default="repeat")
    parser.add_argument("--arm-batch", default="resumed")
    parser.add_argument("--clients-batch", help="also verify signed Rust, WAT, C++, ObjC, ObjC++ and AS")
    parser.add_argument("--startup-batch", help="verify signed Embedded Swift, Ada, MoonBit and .NET sessions")
    parser.add_argument("--aot-policy", choices=("fast-compile", "balanced", "max", "default"),
                        help="require an explicit policy in each AOT deployment manifest")
    parser.add_argument("--session-group", action="append", default=[], metavar="BATCH=LANG,LANG",
                        help="signed guest application group in role order (repeatable)")
    parser.add_argument("--rust-pair-batch", help="verify only the 90 signed ARM Rust interpreter/AOT runs")
    parser.add_argument("--complete", action="store_true", help="require all languages, hosts and ABI runs")
    parser.add_argument("--sdk", type=Path, required=True, help="SDK checkout used to verify receipts and imports")
    parser.add_argument("--deployer", type=Path, help="alternate reviewed deployer root with one directory per host")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.sdk / "platform"))
    inspect = runpy.run_path(str(args.sdk / "src/compilers/cc/policy/imports.py"))["inspect"]
    rows = []
    if args.rust_pair_batch:
        require(not (args.complete or args.session_group or args.clients_batch or args.startup_batch),
                "verify the paired Rust matrix separately")
        hosts = ("aarch64", "armhf", "arm")
        for host in hosts:
            for index, target in enumerate(TARGETS):
                rows.extend(verify(args.lab, host, index, args.rust_pair_batch, deployer=args.deployer,
                                   inspect=inspect, aot_policy=args.aot_policy, rust_pair=True))
                print(host, target, "Rust interpreter/AOT", flush=True)
        expected = {(h, t, p, e) for h in hosts for t in TARGETS for p in PROFILES for e in ("interpreter", "aot")}
        require(len(rows) == len({r["attempt"] for r in rows}) == len(expected) == 90 and
                {(r["host"], r["target"], r["profile"], r["engine"]) for r in rows} == expected,
                "incomplete ARM Rust deployment matrix")
        for host in hosts:
            require(len({r["deployer"] for r in rows if r["host"] == host}) == 1, "different deployers")
        for target in TARGETS:
            for profile in PROFILES:
                subset = [r for r in rows if r["target"] == target and r["profile"] == profile]
                require(len({(r["wasm"], r["observation"]) for r in subset}) == 1,
                        "different build or simulation across ARM engines")
        args.output.write_text(json.dumps(rows, indent=2) + "\n")
        return
    for host in HOSTS:
        for index in range(len(TARGETS)):
            batch = args.x86_batch if host in ("x86_64", "i686") else args.arm_batch
            rows.extend(verify(args.lab, host, index, batch, deployer=args.deployer, inspect=inspect,
                               aot_policy=args.aot_policy if index == 2 else None))
            print(host, TARGETS[index], len(PROFILES), flush=True)
    require(len({row["attempt"] for row in rows}) == len(rows), "duplicate deployment")
    for target in TARGETS:
        for profile in PROFILES:
            subset = [r for r in rows if r["target"] == target and r["profile"] == profile]
            require(len({r["wasm"] for r in subset}) == len({r["observation"] for r in subset}) == 1,
                    "inconsistent build or simulation frame")
    groups = [(args.clients_batch, CLIENTS), (args.startup_batch, COMMANDS)]
    for value in args.session_group:
        batch, _, names = value.partition("=")
        clients = tuple(names.split(","))
        require(re.fullmatch(r"[A-Za-z0-9_-]+", batch) and set(clients) <= set(ALL_CLIENTS),
                "unknown guest session group")
        groups.append((batch, clients))
    for batch, clients in groups:
        if not batch:
            continue
        for host in HOSTS:
            rows.extend(verify(args.lab, host, 0, batch, clients=clients, deployer=args.deployer, inspect=inspect))
            print(host, "guest clients", len(clients), flush=True)
        require(len({row["attempt"] for row in rows}) == len(rows), "duplicate client deployment")
        for language in clients:
            same = [r for r in rows if r["language"] == language]
            require(len(same) == len(HOSTS) and len({r["wasm"] for r in same}) == 1,
                    f"client binary varies between hosts: {language}")
    if args.complete:
        require(len(set(ALL_CLIENTS)) == 31, "wrong language inventory")
        expected = {(host, target, profile, "c") for host in HOSTS for target in TARGETS for profile in PROFILES}
        expected |= {(host, TARGETS[0], PROFILES[0], language) for host in HOSTS for language in ALL_CLIENTS}
        require(len(rows) == len(expected) == 230 and
                {(r["host"], r["target"], r["profile"], r["language"]) for r in rows} == expected,
                "incomplete signed deployment matrix")
        for host in HOSTS:
            local = [r for r in rows if r["host"] == host]
            require(len({r["deployer"] for r in local}) == 1, "different deployers in one run")
            require(len({r["observation"] for r in local if r["profile"] == PROFILES[0]}) == 1,
                    "inconsistent simulated input")
    args.output.write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
