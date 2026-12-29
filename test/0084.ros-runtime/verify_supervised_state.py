"""Check offline state deployments against independent inputs and the powered-off ext4 disk.

The codec campaign uses six signed C/C++ fixtures. The driver campaign uses
signed observers. Digit uses the last recorded packet batch. The other site
contracts use synthetic samples. No physical robot or timing SLA is certified.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile
from xml.etree import ElementTree as ET

from replay_ros_indexed_sdk import check_vm, require
from robot_state_site_fixtures import PROFILES, TARGETS, RobotState, packets_for, stream_bytes
from run_scene_vm import sha, verify_gate
from robot_state_arm_matrix import ABIS, add_serial_tcg, guest_lines


def unique(items):
    result = {}
    for key, value in items:
        require(key not in result, f"duplicate JSON key {key}")
        result[key] = value
    return result


def decode(data):
    return json.loads(data, object_pairs_hook=unique)


def receipt(preview, result, *, engine, approval, runtime, xml, module, driver=None, site="digit"):
    """Require the exact approved plan and a completed, supervised, signed launch."""
    for row, stage, status in ((preview, "approval", "PREVIEW"), (result, "complete", "PASS")):
        require(row["schema"] == "wros-deploy/2" and row["stage"] == stage and row["status"] == status,
                f"unexpected deployment phase {stage}")
        require(re.fullmatch("[0-9a-f]{64}", approval) and row["approval_sha256"] == approval,
                "approval mismatch")
        require(re.fullmatch("[0-9a-f]{32}", row["attempt_id"]), "invalid attempt ID")
        begin, end = row["started_unix_ms"], row["updated_unix_ms"]
        require(type(begin) is type(end) is int and 0 < begin <= end, "invalid receipt times")
    require(preview["attempt_id"] != result["attempt_id"], "reused attempt")
    for key in ("supervised", "deployer_attestation_enforced", "require_signed", "runtime_elf_verified"):
        require(result[key] is True, key)
    require(result["dev_shm_present"] is False and result["run_shm_present"] is False, "shared memory disk")
    require(result["security_warnings"] == [] and result["deployment_id"] == "cell", "review required")
    require(result["manifest_sha256"] == xml and result["runtime_sha256"] == runtime, "wrong runtime or plan")
    limits = result["cgroup"]
    require(type(limits["memory_max"]) is int and 0 < limits["memory_max"] <= 64 * 1024**3
            and type(limits["memory_swap_max"]) is int and limits["memory_swap_max"] == 0,
            "missing guest resource limits")
    vm, = result["vms"]
    require(vm["id"] == "body" and vm["engine"] == {"int": "interpreter", "aot": "aot"}[engine]
            and vm["wasm_sha256"] == module and vm["seccomp_enforced"] is True, "VM mismatch")
    require(type(vm["exit_code"]) is int and vm["exit_code"] == 0 and vm["unassessed_count"] == 0,
            "guest failed or imports unassessed")
    count = int(driver is not None)
    require(vm["permissions_count"] == (7 if count else 1) and result["max_risk_threshold"] == (6 if count else 3)
            and vm["max_effective_risk"] == (6 if count else 1), "changed rights or risk")
    for key in ("observations_verified", "driver_elfs_verified"):
        require(type(result[key]) is int and result[key] == count, key)
    require(len(result["drivers"]) == count, "wrong driver count")
    if count:
        provider, = result["drivers"]
        require(provider["id"] == "source" and provider["vm"] == "body" and provider["sha256"] == driver
                and provider["observation_delivered"] is True
                and provider["grant"] == f"driver/joint-state/{PROFILES[site]}:read:/state",
                "missing or incorrect read-only driver evidence")
    return result["updated_unix_ms"] - result["started_unix_ms"]


def check_read_grants(review, route):
    """Verify the exact read-only interface set independently of the grant count."""
    expected = {"capability.open", "driver.connect", "driver.submit", "driver.result",
                "driver.disconnect", "robot_state.codec"}
    require(review.tag == "recommendations" and not review.attrib and len(review) == len(expected) + 1,
            "unexpected permission declarations")
    seen = set()
    for item in review.findall("interface"):
        name = item.get("name")
        require(not len(item) and name in expected and item.attrib == {"name": name, "expose": "allow"},
                "wrong exposed interface")
        seen.add(name)
    permission = review.find("driver-resource")
    require(seen == expected and permission is not None and len(permission) == 0 and
            permission.attrib == {"alias": "joint-state", "operation": route, "access": "allow"},
            "unexpected driver permissions")


def disk_identity(image):
    info = image.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns



def measure_attempt(records, root, engine, step, attempt_id):
    """Consume exactly one successful fixed-plan CLI invocation in serial order."""
    def take(pattern):
        line = next(records, "")
        match = re.fullmatch(pattern, line)
        require(match is not None, f"missing or inconsistent {step} timing for {attempt_id}")
        return match.groups()

    prefix = r"TRACE INFO deployment "
    phases, commits = {}, {}

    def commit(stage, status):
        value, = take(f"{prefix}commit {attempt_id} {stage} {status} elapsed_us=([0-9]+) persisted=true")
        commits[stage] = int(value)

    def phase(stage):
        value, = take(f"{prefix}phase {attempt_id} {stage} elapsed_us=([0-9]+)")
        phases[stage] = int(value)

    if step == "deploy":
        first, last = map(int, take(r"WINDOW first_ns=([0-9]+) last_ns=([0-9]+)"))
    commit("arguments", "STARTED")
    take(f"{prefix}attempt {attempt_id}")
    phase("arguments")
    phase("preflight")
    if step == "preview":
        commit("approval", "PREVIEW")
    else:
        for stage in ("approval", "verification", "permissions", "activation"):
            phase(stage)
        commit("supervision", "STARTED")
        phase("supervision")
        commit("complete", "PASS")
    begin, wall, user, system = map(int, take(
        rf"MEASURE /{re.escape(root)} {engine} {step} begin_ns=([0-9]+) wall_ns=([0-9]+) "
        r"user_us=([0-9]+) sys_us=([0-9]+)"))
    # STARTED writes are included in their phases. Only the final publish is
    # outside the phase counters. CPU can exceed wall time with two vCPUs.
    terminal = commits["approval" if step == "preview" else "complete"]
    accounted = (sum(phases.values()) + terminal) * 1000
    require(begin > 0 and wall > 0 and accounted <= wall and
            all(commits[k] <= v for k, v in phases.items() if k in commits), "inconsistent phase durations")
    result = dict(begin_ns=begin, wall_ns=wall, user_us=user, sys_us=system, phase_us=phases,
                  commit_us=commits, unassigned_ns=wall - accounted)
    if step == "deploy":
        require(begin <= first <= last <= begin + wall, "observation outside execution")
        result.update(before_read_ns=first - begin, read_ns=last - first, after_read_ns=begin + wall - last)
    return result


def verify_timings(lines, rows):
    """Bind wall and CPU times to both persisted attempt IDs and the peer exchange."""
    records = iter(line for line in lines if line.startswith(("WINDOW", "MEASURE", "TRACE")))
    previous_end = 0
    for row in rows:
        root = "cell/partners/" + row["fixture"]
        row["timing"] = {}
        for step, key in (("preview", "preview"), ("deploy", "receipt")):
            data = measure_attempt(records, root, row["mode"], step, row[key]["attempt_id"])
            require(previous_end <= data["begin_ns"], "overlapping CLI measurements")
            previous_end = data["begin_ns"] + data["wall_ns"]
            row["timing"][step] = data
    require(next(records, None) is None, "unexpected timing record")



def extract(image, directory, name):
    # All guest names below come from this verifier's fixed plan.
    path = directory / "entry"
    path.unlink(missing_ok=True)
    subprocess.run(["/usr/sbin/debugfs", "-R", f"dump /{name} entry", image],
                   cwd=directory, capture_output=True, check=True)
    require(path.is_file() and not path.is_symlink(), f"missing {name}")
    return path


REFUSALS = {
    "approval": ("approval", "manifest confirmation mismatch"),
    "signer": ("verification", "Invalid runtime ELF signature rejected"),
    "driver": ("verification", 'Unsigned ELF signature rejected for "source"'),
    "permission": ("permissions", "separate reviewed driver permission"),
}


def audit_refusal(args):
    """Only the specified persisted failure counts. A guest crash or timeout fails the test."""
    folder = args.output
    group = f"{args.site}-{TARGETS[0]}"
    root = f"cell/partners/{group}"
    image = folder / "state.ext4"
    initial = disk_identity(image)
    inventory = decode((folder / "inventory.json").read_bytes())
    log = guest_lines(folder / "serial.log", args.serial_tcg)
    require(not any(line.startswith(("WINDOW", "SITE_", "DEPLOY", "RESULT 1", "Kernel panic")) for line in log)
            and log.count("CGROUP_READY") == 1 and log.count("RESULT 0") == 1
            and sum(line.startswith("FAILED ") for line in log) == 1, "unexpected guest outcome")
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        def read(name):
            return extract(image, Path(tmp), name)

        for name, original in (("init", folder / "init"), ("opt/vm", args.vm), ("opt/deployer", args.deployer),
                               ("cell/approver.pem", args.signer), ("cell/cosign", args.cosign),
                               (f"{root}/bundle/state-driver.elf", args.driver),
                               (f"{root}/bundle/read.xml", folder / "read.xml"),
                               (f"{root}/bundle/supervised-int.xml", folder / f"{group}-int.xml"),
                               (f"{root}/bundle/body.wasm", args.signed_dir / group / "bundle/body.wasm")):
            require(sha(read(name)) == inventory[name] == sha(original), f"incorrect refusal input {name}")
        preview, result = (decode(read(f"{root}/int-{step}.json").read_bytes()) for step in ("preview", "deploy"))
    stage, reason = REFUSALS[args.expect_refusal]
    for entry in (preview, result):
        require(entry["schema"] == "wros-deploy/2" and re.fullmatch("[0-9a-f]{32}", entry["attempt_id"])
                and re.fullmatch("[0-9a-f]{64}", entry["approval_sha256"]), "invalid attempt")
    require(preview["attempt_id"] != result["attempt_id"] and preview["status"] == "PREVIEW"
            and preview["stage"] == "approval" and preview["approval_sha256"] == result["approval_sha256"]
            and result["stage"] == stage and result["status"] == "FAIL" and reason in result["error"],
            f"unexpected refusal {result.get('error')}")
    require(disk_identity(image) == initial, "guest image changed during refusal audit")
    return dict(host=args.host.name, fixture=group, expected_refusal=args.expect_refusal,
                preview=preview, receipt=result)



def audit(folder, host, vm, deployer, driver=None, stream=None, site=None, recording=None, signed_dir=None,
          require_timings=False, serial_tcg=False, cosign=None, signer=None):
    image = (folder / "state.ext4").resolve(strict=True)
    initial_disk = disk_identity(image)
    inventory = decode((folder / "inventory.json").read_bytes())
    require(not serial_tcg or host in ABIS, "unexpected serial TCG evidence on a native host")
    serial = guest_lines(folder / "serial.log", serial_tcg)
    events = [s for s in serial if s.startswith(("CGROUP_", "SITE_", "DEPLOY", "RESULT", "FAILED"))]
    require(not any("Kernel panic" in line for line in serial), "guest panic")
    expected = ["CGROUP_READY"]
    groups = ["observer"] if driver else [f"{abi}-{lang}" for abi in ("wasm32", "wasm64", "wasm64_adm16")
                                           for lang in ("c", "c++")]
    base = "cell/site-test" if driver else "cell/codecs2"
    if site:
        require(driver and recording and signed_dir, "site audit requires an independent recording and signed inputs")
        groups = [f"{site}-{target}" for target in TARGETS]
        base = "cell/partners"
    schedule = [(group, mode) for group in groups for mode in ("int", "aot")]
    attempts, rows = set(), []
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        temp = Path(tmp)

        def checked(name, independent=None):
            path = extract(image, temp, name)
            digest = sha(path)
            require(inventory[name] == digest, f"changed disk input {name}")
            if independent is not None:
                require(digest == sha(independent), f"wrong staged file {name}")
            return path

        for name, original in (("opt/vm", vm), ("opt/deployer", deployer)):
            check_vm(checked(name, original), host)
        checked("init", folder / "init")
        checked("cell/cosign", cosign)
        checked("cell/approver.pem", signer)
        checked(base + ("/root.pem" if driver else "/private/pki/local/root.pem"),
                signed_dir / "root.pem" if site else None)
        require(checked("fixtures/index", folder / "index").read_text() ==
                "".join(f"{group} {mode}\n" for group, mode in schedule), "incomplete launch schedule")
        if driver:
            if site:
                api = RobotState(PROFILES[site])
                packets = packets_for(site, api, recording)
                require(len(packets) == 33 and checked("fixtures/14.stream").read_bytes() ==
                        stream_bytes(api, packets), "changed observation stream")
            else:
                require(stream is not None, "missing independent Digit reference")
                checked("fixtures/14.stream", stream)
        # Inputs shared by both engines are immutable on the powered-off disk.
        # Check each distinct path once and keep separate XML and receipt checks.
        driver_digest = sha(driver) if driver else None
        for group in groups:
            root = f"{base}/{group}"
            if driver:
                check_vm(checked(root + "/bundle/state-driver.elf", driver), host)
                require(sha(checked(root + "/policies/vendor.pem")) == inventory["cell/approver.pem"],
                        "unexpected provider signer")
            for item in ("policies/body.policy", "policies/runtime.policy", "bundle/body.wasm"):
                checked(f"{root}/{item}", signed_dir / group / item if site else None)
            review = checked(root + ("/bundle/read.xml" if driver else "/bundle/codec.xml"))
            if site:
                check_read_grants(ET.parse(review).getroot(), api.route["key"])
        for group, engine in schedule:
            root = f"{base}/{group}"
            wasm = inventory[root + "/bundle/body.wasm"]
            xml = checked(f"{root}/bundle/supervised-{engine}.xml", folder / f"{group}-{engine}.xml")
            digest = sha(xml)
            plan = ET.parse(xml)
            machine = plan.find("vm")
            require(machine is not None and machine.get("sha256") == wasm and machine.get("uid") == "10001"
                    and machine.get("gid") == "10001" and machine.get("vm-policy") == "runtime.policy",
                    "wrong VM identity or policy")
            if site:
                require(machine.get("engine") == {"int": "interpreter", "aot": "aot"}[engine] and
                        machine.get("aot-policy") == ("fast-compile" if engine == "aot" else None) and
                        machine.get("recommendations") == "read.xml" and
                        plan.find("driver") is not None and plan.find("driver").get("sha256") == driver_digest,
                        "wrong execution policy or driver digest")
            if driver:
                attachment = plan.find("driver/attachment")
                require(attachment is not None and attachment.get("uid") == attachment.get("gid") == "24002"
                        and attachment.get("robot-state-peer-uid") == "24003", "wrong driver identity")
                profile = PROFILES[site or "digit"]
                require(machine.get("robot-state-version") == profile and
                        attachment.get("robot-state-route") == f"{profile}:read:/state" and
                        attachment.get("contract-sha256") == RobotState(profile).route["sha256"],
                        "mismatched site selection")
                expected.append("SITE_READ uid=24003 frames=33")
            preview, result = [decode(extract(image, temp, f"{root}/{engine}-{phase}.json").read_bytes())
                               for phase in ("preview", "deploy")]
            approval = preview["approval_sha256"]
            expected.append(f"DEPLOYED /{root} {engine} cell={approval}")
            duration = receipt(preview, result, engine=engine, approval=approval, runtime=inventory["opt/vm"],
                               xml=digest, module=wasm, driver=driver_digest, site=site or "digit")
            for item in (preview, result):
                require(item["attempt_id"] not in attempts, "duplicate deployment attempt")
                attempts.add(item["attempt_id"])
            rows.append(dict(host=host, fixture=group, mode=engine, duration_ms=duration,
                             preview=preview, receipt=result))
    require(disk_identity(image) == initial_disk, "guest image changed during offline audit")
    require(events == expected + [f"DEPLOY_COMPLETE {len(rows)}", "RESULT 1"], "serial mismatch")
    if require_timings:
        require(site is not None, "timing checks require a supervised site")
        verify_timings(serial, rows)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("folder", "vm", "deployer", "driver", "stream"):
        parser.add_argument("--" + arg, type=Path, required=arg not in ("driver", "stream"))
    parser.add_argument("--site", choices=tuple(PROFILES))
    parser.add_argument("--recording", type=Path, help="verified Digit audit directory")
    parser.add_argument("--signed-dir", type=Path, help="independent signed fixture inputs")
    parser.add_argument("--host", required=True, choices=("x86_64", "i686", "aarch64", "armhf", "arm"))
    parser.add_argument("--cosign", type=Path, help="independent cosign executable")
    parser.add_argument("--signer", type=Path, help="independent public ELF signer certificate")
    parser.add_argument("--require-timings", action="store_true", help="require monotonic CLI and read timings")
    add_serial_tcg(parser)
    args = parser.parse_args()
    verify_gate()
    if args.site:
        if not (args.driver and args.recording and args.signed_dir) or args.stream:
            parser.error("use --site with --recording, --signed-dir and --driver")
    elif bool(args.driver) != bool(args.stream):
        parser.error("provide both --driver and --stream for the Digit observer")
    for row in audit(**vars(args)):
        print(json.dumps(row))

