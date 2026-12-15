"""Reconcile 750 SDK guest/engine runs separately from the signed CLI tests.

Set PYTHONPATH to SDK/platform. Inputs are the retained per-case logs, built
Guest modules, application samples and the Newton simulation directory.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from check_robot_release import changed
from robot_state import RobotState
from robot_state_arm_matrix import ABIS, LANGUAGES, verify_log
from robot_state_digit_stream import trajectory
from verify_industrial_deployment import HOSTS, TARGETS, PROFILES, require, sha


def samples(source, digit):
    packets = {}
    for profile in PROFILES:
        api = RobotState(profile + "@1.0.0")
        if profile == "agility-digit-site-full":
            body = trajectory(digit, api)[-1]
        else:
            body = changed(api, (source / (profile + ".bin")).read_bytes())
        api.decode(body)
        packets[profile] = sha256(body).hexdigest()
    return packets


def report(lab, host, language, packets):
    policy = None
    if host not in ABIS:
        log = lab / "logs" / f"guest-{host}-{language}"
    elif language != "rust":
        log = lab / "logs" / f"dual-{host}-{language}"
        serial = lab / "work/dualmatrix" / host / language / "serial.log"
    else:
        policy = "fast-compile"
        stage, name = (("policy-compile", "policy") if host == "aarch64" else ("policy-repeat", "repeat"))
        log = lab / "logs" / f"rust-{name}-{host}"
        serial = lab / "work" / stage / host / language / "serial.log"
    lines = log.read_text().splitlines()
    results = [json.loads(line) for line in lines if line.startswith("{")]
    if host in ABIS:
        verify_log(serial, results)
        if policy:
            require(serial.read_text().splitlines().count("AOT_POLICY " + policy) == 1, "unexpected ARM policy")
    else:
        require(lines.count("CASE rust-provisioned-success PASS") == 30, "missing native guest completion")
    expected = []
    for profile in PROFILES:
        for target in TARGETS:
            filename = profile.replace("-", "_").upper() + "-" + target + ".wasm"
            path = (lab / "work/rustguest" / filename if language == "rust"
                    else lab / "work/frontend" / (language + "-" + filename))
            for engine in ("int", "aot"):
                expected.append(dict(host=host, language=language, profile=profile, target=target, engine=engine,
                                     packet=packets[profile], guest=sha(path)))
    require(expected == results, f"unexpected guest, packet or case order for {host}/{language}")
    for r in results:
        r.update(log=sha(log), serial=sha(serial) if host in ABIS else None,
                 aot_policy=policy if r["engine"] == "aot" else None)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    for key in ("samples", "digit", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    packets = samples(args.samples, args.digit)
    rows = []
    for host in HOSTS:
        for language in LANGUAGES:
            rows.extend(report(args.lab, host, language, packets))
        print(host, "verified", len(rows), flush=True)
    require(len(rows) == len({(r["host"], r["language"], r["target"], r["profile"], r["engine"])
                              for r in rows}) == 750, "missing engine/ABI cases")
    args.output.write_text(json.dumps(rows, indent=2) + "\n")
