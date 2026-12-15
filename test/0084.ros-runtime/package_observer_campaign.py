"""Export a deterministic review bundle from an already reconciled private lab.

Explicit allowlist only. Exclude private guest disks, keys, trust policies,
executables, signatures and operator environment files.
"""
import argparse
import hashlib
import os
from pathlib import Path
import zipfile

from verify_observer_campaign import HOSTS, RUNS, load, require, sha, summarize


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, required=True, help="robot_state client directory")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    reports = args.lab / "proof/continuity"
    raw = args.lab / "work/continuity"
    summary = load(reports / "summary.json")
    require(summarize(reports, raw, args.sdk) == summary, "recheck before export")
    files = {"reports/" + name: reports / name for name in (*summary["inputs"], "summary.json")}
    for name in ("verify_observer_campaign.py", "check_observer_campaign_rejections.py"):
        files[name] = Path(__file__).with_name(name)
    for run in (*RUNS, "audit2"):
        steps = {"audit2": [1], "final-cut": [4, 5]}.get(run, [1, 2, 3])
        for host in HOSTS:
            base = Path(run, host)
            names = [f"boot-{i}.log" for i in steps]
            if run != "audit2":
                names.extend(["build.json", "service.json"])
            for name in names:
                files["serial/" + str(base / name)] = raw / base / name
    sdk = load(reports / "final-short.json")["hosts"][0]["sdk"]
    for name in (*sdk, "UNATTENDED.zh.md", "examples/unattended/observer.json",
                 "examples/unattended/wros-observer.service"):
        files["platform/robot_state/" + name] = args.sdk / name
    for name in ("sdk", "sdk314", "build", "full-debug", "full-release", "negative-controls"):
        files["test-logs/" + name + ".log"] = args.lab / "logs/continuity" / name
    content = {name: path.read_bytes() for name, path in files.items()}
    content["README.txt"] = (
        "Read-only lab evidence. No OEM certification, production credentials or installation rights.\n"
        "Use a private disk test folder. Compare the external archive SHA-256 before checking these local hashes.\n"
        "sha256sum -c SHA256SUMS\n"
        "python3 -B verify_observer_campaign.py reports --raw serial --sdk platform/robot_state "
        "--check reports/summary.json\n"
        "python3 -B check_observer_campaign_rejections.py reports --work .\n"
        "Only the private lab can repeat disk and signed-artifact checks. Serial data uses simulated sources.\n"
        "Do not install the lab plans. Service templates require independent approval and site commissioning.\n"
    ).encode()
    content["SHA256SUMS"] = "".join(f"{hashlib.sha256(content[k]).hexdigest()}  {k}\n"
                                    for k in sorted(content)).encode()
    with args.output.open("xb") as fd:
        with zipfile.ZipFile(fd, "w") as archive:
            for name in sorted(content):
                data = content[name]
                require(not name.startswith("/") and ".." not in Path(name).parts, "invalid export path")
                require(b"PRIVATE KEY-----" not in data, "unexpected key material")
                item = zipfile.ZipInfo(name)
                item.external_attr = 0o100600 << 16
                archive.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        fd.flush()
        os.fsync(fd.fileno())
    with zipfile.ZipFile(args.output) as archive:
        require(archive.testzip() is None and set(archive.namelist()) == set(content) and
                all(archive.read(n) == data for n, data in content.items()), "archive readback failed")
    print(sha(args.output), args.output.name)


if __name__ == "__main__":
    main()
