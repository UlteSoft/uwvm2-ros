"""Generate disposable offline test authorities and sign the local state matrix.

Run in the private, disk-backed /cell mount used by the test bundle. This
tool creates fresh keys, never imports a site key and never installs trust.
Only the selected public files are used by run_supervised_state.py.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from robot_state_site_fixtures import PROFILES, TARGETS
from run_scene_vm import sha, verify_gate


def run(*argv):
    result = subprocess.run(argv, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} failed with status {result.returncode}",
                           result.stderr.decode(errors="replace")[-400:])


def issue(args, scratch):
    support = Path(__file__).resolve().parents[1] / "0073.ros-tests/support/source/security_wsea"
    sys.path.insert(0, str(support))
    from algorithm_matrix import Fixtures

    trust = Fixtures(scratch / "wsea").pki("local", family="ED25519")
    base = Path("/cell/partners")
    base.mkdir(mode=0o700)
    shutil.copyfile(trust["root"], base / "root.pem")
    now = datetime.datetime.now(datetime.timezone.utc)

    def stamp(delta):
        return (now + datetime.timedelta(seconds=delta)).strftime("%Y-%m-%dT%H:%M:%SZ")

    command = (args.cosign, "wasm", "secure")
    for site, profile in PROFILES.items():
        for target in TARGETS:
            name = f"{site}-{target}"
            directory = base / name
            (directory / "bundle").mkdir(parents=True)
            (directory / "policies").mkdir()
            raw = args.fixtures / name / f"{target}-mem4.wasm"
            record = json.loads((raw.parent / "route.json").read_bytes())
            if (record["guest"], record["target"], record["profile"]) != (sha(raw), target, profile):
                raise ValueError(f"inconsistent fixture {name}")
            image = directory / "bundle/body.wasm"
            policies = []
            for role, state in (("body", "state"), ("runtime", "runtime-state")):
                policy = directory / "policies" / f"{role}.policy"
                run(*command, "policy-init", "--output", policy, "--state-dir", directory / state,
                    "--trust-root", base / "root.pem", "--certificate", trust["certificate"],
                    "--module-id", "body", "--algorithms", "Ed25519", "--capabilities", "32")
                policies.append(policy)
            run(*command, "sign", raw, "--policy", policies[0], "--key", trust["key"],
                "--certificate", trust["certificate"], "--crl", trust["crl"], "--module-id", "body",
                "--module-version", "1", "--algorithm", "Ed25519", "--capabilities", "32",
                "--not-before", stamp(-60), "--not-after", stamp(3600), "--output", image)
            for policy in policies:
                run(*command, "verify", image, "--policy", policy)
            print(json.dumps(dict(name=name, source=sha(raw), signed=sha(image),
                                  policy=sha(policies[0]), vm_policy=sha(policies[1]))))

    binaries = Path("/cell/executables")
    binaries.mkdir(mode=0o700)
    key, signer = scratch / "local.key", binaries / "approver.pem"
    run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
        "-sha256", "-days", "2", "-subj", "/CN=Read-only replay test", "-keyout", key, "-out", signer)
    # Pair reference and candidate runs with exactly the same Wasm, clock
    # window, policies, rollback state and trusted certificate.
    variants = [(args.binaries, binaries)]
    if args.reference_binaries:
        reference = Path("/cell/reference")
        reference.mkdir(mode=0o700)
        variants.append((args.reference_binaries, reference))
    for inputs, destination in variants:
        for host in ("x86_64", "i686", "aarch64", "armhf", "arm"):
            for program in ("uwvm2-ros", "state-driver"):
                source = inputs / host / program
                output = destination / (host if program == "uwvm2-ros" else host + "-driver")
                run(args.sign_file, "sha256", key, signer, source, output)
                output.chmod(0o500)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("fixtures", "binaries", "cosign", "sign-file"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--reference-binaries", type=Path, help="optional unsigned comparison builds")
    args = parser.parse_args()
    verify_gate()
    os.umask(0o077)
    if not Path("/cell").is_dir() or any(Path("/cell").iterdir()):
        parser.error("mount a fresh private project test directory at /cell")
    with tempfile.TemporaryDirectory(dir="/cell") as scratch:
        issue(args, Path(scratch))


if __name__ == "__main__":
    main()

