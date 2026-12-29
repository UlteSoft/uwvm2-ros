#!/usr/bin/env python3
"""Real product launch-policy errors versus offline Wasm validation."""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import subprocess

import vm_matrix as m
import initialization_matrix as linking


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vm", required=True, type=Path)
    parser.add_argument("--engine", choices=("int", "aot"), required=True)
    parser.add_argument("--runner", default="")
    parser.add_argument("--hardware-supported", action="store_true",
                        help="Explicit expectation for a genuinely OS-enabled AArch64 MTE test profile")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    fixture = args.out / "valid.wasm"
    fixture.write_bytes(m.scalars(False,memory32_adm=8))
    base = shlex.split(args.runner) + [str(args.vm.resolve()), "--runtime-" + args.engine,
                                      "--runtime-compile-threads", "0"]
    if args.engine == "aot":
        base += ["--runtime-llvm-jit-cache-path", "disable"]
    cases = [
        ("default-auto-sync-crash", [], 0),
        ("explicit-software-sync-crash", ["--wasm-policy-global", "runtime.memtag-backend","software","--runtime-memtag-mode","sync","--runtime-memtag-action","crash"],0),
        ("software-sync-silent", ["--runtime-memtag-action","silent-log","err"],0),
        ("software-async-crash", ["--wasm-policy-global","runtime.memtag-backend","software","--runtime-memtag-mode","async"],0),
        ("software-async-silent", ["--runtime-memtag-mode","async","--runtime-memtag-action","silent-log","err"],0),
        ("software-asymm-crash", ["--wasm-policy-global", "runtime.memtag-backend", "software", "--runtime-memtag-mode", "asymm"], 0),
        ("software-asymm-silent", ["--runtime-memtag-mode", "asymm", "--runtime-memtag-action", "silent-log", "err"], 0),
        ("software-store-only-crash", ["--wasm-policy-global", "runtime.memtag-backend", "software", "--runtime-memtag-mode", "store-only"], 0),
        ("software-store-only-silent", ["--runtime-memtag-mode", "store-only", "--runtime-memtag-action", "silent-log", "err"], 0),
        ("software-async-store-only-crash", ["--wasm-policy-global", "runtime.memtag-backend", "software", "--runtime-memtag-mode", "async-store-only"], 0),
        ("software-async-store-only-silent", ["--runtime-memtag-mode", "async-store-only", "--runtime-memtag-action", "silent-log", "err"], 0),
        ("removed-silent",["--runtime-memtag-action","silent"],126),
        ("removed-client-typo",["--runtime-memtag-action","client"],126),
        ("removed-slient-log-typo",["--runtime-memtag-action","slient-log","err"],126),
        ("silent-log-missing-sink",["--runtime-memtag-action","silent-log"],126),
        ("silent-log-missing-path",["--runtime-memtag-action","silent-log","path"],126),
        ("silent-log-invalid-target",["--runtime-memtag-action","silent-log","file","bad"],126),
        ("silent-log-empty-path",["--runtime-memtag-action","silent-log","path",""],126),
        ("silent-log-out",["--runtime-memtag-action","silent-log","out"],0),
        ("silent-log-path",["--runtime-memtag-action","silent-log","path",str(args.out/"reports.jsonl")],0),
        ("silent-log-invalid-path",["--runtime-memtag-action","silent-log","path",str(args.out/"absent"/"report.jsonl")],126),
        ("invalid-action",["--runtime-memtag-action","log"],126),
        ("missing-action",["--runtime-memtag-action"],126),
        ("obsolete-disable-checks", ["--runtime-disable-memtag"], 126),
        ("obsolete-module-checks-key", ["--wasm-policy-global", "runtime.memtag-checks", "off"], 126),
        ("obsolete-global-backend", ["--runtime-memtag-backend", "software"], 126),
        ("obsolete-feature", ["--wasm-feature-disable-memtag-extension"], 126),
        ("invalid-backend",["--wasm-policy-global", "runtime.memtag-backend","unknown"],126),
        ("invalid-tag-execution",["--wasm-policy-global", "runtime.memtag","unknown"],126),
        ("missing-backend",["--wasm-policy-global", "runtime.memtag-backend"],126),
        ("invalid-mode",["--runtime-memtag-mode","unknown"],126),
        ("missing-mode",["--runtime-memtag-mode"],126),
        ("removed-software-async",["--runtime-memtag-mode","software-async"],126),
        ("removed-hardware-async",["--runtime-memtag-mode","hardware-async"],126),
        ("removed-hardware-sync",["--runtime-memtag-mode","hardware-sync"],126),
        ("removed-workers",["--runtime-memtag-workers","4"],126),
        ("removed-report",["--runtime-memtag-report","log"],126),
        ("removed-report-output",["--runtime-memtag-report-output","err"],126),
        ("disabled-async",["--runtime-memtag-mode","async","--wasm-policy-global", "runtime.memtag", "unchecked"],0),
        ("disabled-async-reordered",["--wasm-policy-global", "runtime.memtag", "unchecked","--runtime-memtag-mode","async"],0),
        ("disabled-hardware",["--wasm-policy-global", "runtime.memtag", "unchecked","--wasm-policy-global", "runtime.memtag-backend","arm-mte"],127),
        ("offline-hardware-validation",["--mode","validation","--wasm-policy-global", "runtime.memtag-backend","arm-mte"],0),
        ("invalid-log-path",["--log-output","file",str(args.out/"absent"/"report.jsonl")],126),
    ]
    for mode in ("sync","async"):
        for action in ("crash","silent-log"):
            expected=0 if args.hardware_supported and action=="crash" else 127
            cases.append(("hardware-"+mode+"-"+action,["--wasm-policy-global", "runtime.memtag-backend","arm-mte","--runtime-memtag-mode",mode,"--runtime-memtag-action",action]+(["err"] if action=="silent-log" else []),expected))
            cases.append(("hardware-order-"+mode+"-"+action,["--runtime-memtag-action",action]+(["err"] if action=="silent-log" else [])+["--runtime-memtag-mode",mode,"--wasm-policy-global", "runtime.memtag-backend","arm-mte"],expected))
    launches = [(name, flags, expected, fixture) for name, flags, expected in cases]
    no_tags = ["--wasm-policy-global", "runtime.memtag", "no"]
    owner = args.out / "owner.wasm"
    owner.write_bytes(linking.owner())
    alias = args.out / "alias.wasm"
    alias.write_bytes(linking.alias())
    peer = args.out / "consumer.wasm"
    peer.write_bytes(linking.consumer(through_alias=True, bad=True, callee=True))
    unchecked_peer = args.out / "unchecked-consumer.wasm"
    unchecked_peer.write_bytes(linking.consumer(through_alias=True, bad=True))
    linked = ["--wasm-set-main-module-name", "main", "--wasm-preload-library", str(owner), "owner",
              "--wasm-preload-library", str(alias), "alias"]
    launches.extend([
        ("linked-no-tags", linked + no_tags, 0, peer),
        ("linked-no-tags-with-checked-owner", linked + no_tags + ["--wasm-policy-single", "owner", "runtime.memtag", "checked"], 127, peer),
        ("linked-unchecked-caller-before-global-no", linked + ["--wasm-policy-single", "main", "runtime.memtag", "unchecked"] + no_tags, 127, peer),
        ("linked-single-no-owner-checked-importer-fails", linked + ["--wasm-policy-single", "owner", "runtime.memtag", "no"], 127, peer),
        ("linked-single-no-consistent", linked + ["--wasm-policy-single", "owner", "runtime.memtag", "no",
            "--wasm-policy-single", "alias", "runtime.memtag", "no", "--wasm-policy-single", "main", "runtime.memtag", "no"], 0, peer),
        ("no-cannot-be-a-group-setting", ["--wasm-policy-group", "guests", "runtime.memtag", "no"], 126, fixture),
        ("global-add-module-no-tags", ["--wasm-set-main-module-name", "main"] + no_tags + ["--wasm-policy-global-add-module", "main"], 0, fixture),
        ("global-add-module-missing-fails", ["--wasm-set-main-module-name", "main"] + no_tags + ["--wasm-policy-global-add-module", "missing"], 126, fixture),
        ("global-add-module-conflicts-with-group", ["--wasm-set-main-module-name", "main", "--wasm-policy-global", "runtime.memtag", "checked",
            "--wasm-policy-global-add-module", "main", "--wasm-policy-group", "guests", "runtime.memtag", "unchecked",
            "--wasm-policy-group-add-module", "guests", "main"], 126, fixture),
        ("global-add-module-conflicts-with-single", ["--wasm-set-main-module-name", "main", "--wasm-policy-global", "runtime.memtag", "checked",
            "--wasm-policy-global-add-module", "main", "--wasm-policy-single", "main", "runtime.memtag", "unchecked"], 126, fixture),
        ("memory-policy-no-tags-consistent", linked + ["--wasm-policy-memory", "owner", "0", "runtime.memtag", "no",
            "--wasm-policy-memory", "alias", "0", "runtime.memtag", "no", "--wasm-policy-memory", "main", "0", "runtime.memtag", "no"], 0, peer),
        ("memory-policy-backend-and-pages", ["--wasm-set-main-module-name", "main",
            "--wasm-policy-memory", "main", "0", "runtime.memtag-backend", "software",
            "--wasm-policy-memory", "main", "0", "runtime.memory-pages", "1:2"], 0, fixture),
        ("memory-policy-duplicate-key-fails", ["--wasm-policy-memory", "main", "0", "runtime.memtag", "checked",
            "--wasm-policy-memory", "main", "0", "runtime.memtag", "unchecked"], 126, fixture),
        ("one-module-cannot-join-two-groups", ["--wasm-policy-group-add-module", "one", "main",
            "--wasm-policy-group-add-module", "two", "main"], 126, fixture),
        ("linked-checked-owner-unchecked-importer", linked + ["--wasm-policy-group", "guests", "runtime.memtag", "checked",
            "--wasm-policy-group-add-module", "guests", "main", "--wasm-policy-single", "main", "runtime.memtag", "unchecked"], 0, unchecked_peer),
    ])
    for ignored in (4, 7, 8):
        for backend in ("default", "auto", "software", "arm-mte", "x86-mtt"):
            physical = args.hardware_supported and backend in ("default", "auto", "arm-mte")
            guest = m.Program()
            guest.eq(m.op(0x20), 3 if physical else 2)
            guest.eq(m.op(0x23), 4)
            guest.eq(m.op(0x24), 24 if physical and ignored >= 8 else 28)
            narrow = args.out / f"memory32-adm{ignored}-{backend}.wasm"
            narrow.write_bytes(m.module(guest.code, memory32_adm=ignored))
            flags = [] if backend == "default" else ["--wasm-policy-global", "runtime.memtag-backend", backend]
            expected = 127 if backend == "x86-mtt" or (backend == "arm-mte" and not physical) else 0
            launches.append((f"memory32-adm{ignored}-{backend}", flags, expected, narrow))
    rows = []
    for name, flags, expected, guest in launches:
        command = base + flags + ["--", str(guest.resolve())]
        done = subprocess.run(command, capture_output=True, timeout=30)
        output = (done.stdout + done.stderr).decode(errors="replace")
        (args.out / (name + ".log")).write_text(output)
        rows.append(dict(name=name, command=command, fixture_sha256=hashlib.sha256(guest.read_bytes()).hexdigest(),
                         exit=done.returncode, expected=expected,
                         passed=done.returncode == expected and (expected == 0 or "[error]" in output)))
    import re
    help_result=subprocess.run(shlex.split(args.runner)+[str(args.vm.resolve()),"--help","all"],capture_output=True,timeout=30)
    help_text=(help_result.stdout+help_result.stderr).decode(errors="replace")
    controls=set(re.findall(r"--(?:runtime-[a-z-]*memtag[a-z-]*|wasm-feature-disable-memtag-extension)",help_text))
    wanted={"--runtime-memtag-mode","--runtime-memtag-action"}
    scopes=("--wasm-policy-global", "--wasm-policy-global-add-module", "--wasm-policy-group",
            "--wasm-policy-group-add-module", "--wasm-policy-single", "--wasm-policy-memory",
            "--wasm-policy-memory-backend")
    rows.append(dict(name="memtag-help-controls",passed=help_result.returncode==0 and controls==wanted
                     and all(scope in help_text for scope in scopes),controls=sorted(controls)))
    help_policy_result=subprocess.run(shlex.split(args.runner)+[str(args.vm.resolve()),"--help","policy"],capture_output=True,timeout=30)
    help_policy_text=(help_policy_result.stdout+help_policy_result.stderr).decode(errors="replace")
    policy_tokens=scopes + ("parser.", "init.", "runtime.compile-threads", "runtime.scheduling-policy", "runtime.memory-reservation-bytes")
    rows.append(dict(name="policy-help-section",
                     passed=help_policy_result.returncode==0 and all(token in help_policy_text for token in policy_tokens),
                     exit=help_policy_result.returncode))
    report = dict(binary_sha256=hashlib.sha256(args.vm.read_bytes()).hexdigest(),
                  fixture_sha256=hashlib.sha256(fixture.read_bytes()).hexdigest(),
                  passed=sum(row["passed"] for row in rows), total=len(rows), rows=rows)
    (args.out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("passed", "total", "binary_sha256")}))
    for row in rows:
        if not row["passed"]:
            print("FAIL", row["name"], row.get("exit"), "expected", row.get("expected"))
    return int(report["passed"] != report["total"])


if __name__ == "__main__":
    raise SystemExit(main())
