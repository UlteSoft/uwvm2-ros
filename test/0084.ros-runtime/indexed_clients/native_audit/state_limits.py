"""Validate tagged and wide copies on a second, compiler-compatible set of five VMs."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from evidence import ROOT, SDK, check, digest, guard
from limit_inputs import BUILD, CC, SYSROOT
from replay_ros_indexed_sdk import check_vm, state_plan, valid_result
from run_ros_memory_types import command
from state_workspaces import RUNTIME, TARGETS, Z
from verify import ARCHES, load, sha, verify_limits

KINDS = {"wide": "wide-boundaries", "tag": "tag-boundaries", "bulk": "bulk-boundaries", "work": "workspaces"}


def compile_case(item):
    host, key = item
    out = ROOT / ("next-" + host + "-" + key)
    subprocess.run(
        [
            sys.executable,
            "-B",
            RUNTIME / "run_ros_indexed_sdk.py",
            "--sdk",
            SDK,
            "--compiler",
            ROOT / "bulkcc",
            "--runtime",
            BUILD / host / "uwvm2-ros",
            "--output",
            out,
            "--state-" + KINDS[key],
            "--jobs",
            "4",
        ],
        check=True,
    )


def main():
    guard()
    check(CC.is_file() and BUILD.is_dir(), "typed compiler and five compatible VMs required")
    wrapper = (Z / "bin/packagecc").read_text()
    check(wrapper.count('"$tc/clang"') == 1, "unexpected compiler wrapper")
    (ROOT / "bulkcc").write_text(wrapper.replace('"$tc/clang"', '"$TYPED_CLANG"'))
    (ROOT / "bulkcc").chmod(0o700)
    os.environ["TYPED_CLANG"] = str(CC)
    vms = {h: BUILD / h / "uwvm2-ros" for h in ARCHES}
    pins = {a: sha(vm) for a, vm in vms.items()}
    for host, vm in vms.items():
        check_vm(vm, host)
    groups = KINDS
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(compile_case, [(a, k) for a in ("x86_64", "i686") for k in groups]))
    sysroot = SYSROOT
    libs = {host: sysroot / host / "usr/lib" / triple for host, triple in TARGETS.items()}
    loaders = {a: next(lib.glob("ld-linux*.so.*")) for a, lib in libs.items()}
    deps = {
        a: {
            f.name: sha(f) for f in [loaders[a], lib / "libatomic.so.1", lib / "libm.so.6", lib / "libc.so.6"]
        }
        for a, lib in libs.items()
    }
    tasks = []
    for key, variant in KINDS.items():
        d = ROOT / ("next-x86_64-" + key)
        check(load(d / "results.json") == load(ROOT / ("next-i686-" + key) / "results.json"), key)
        files, jobs = state_plan(d, "x86_64", variant)
        for _, args, r in jobs:
            path = files["fixtures/" + args[-1]]
            for host in ARCHES:
                tasks.append((host, "software", r, path))
            if key == "work":
                tasks.append(("aarch64", "arm-mte", r, path))

    def test(item):
        host, backend, r, path = item
        vm = vms[host]
        start = []
        if host in TARGETS:
            qemu = Z / "tools/usr/bin" / ("qemu-aarch64" if host == "aarch64" else "qemu-arm")
            start = [qemu, "-cpu", "max", loaders[host], "--library-path", libs[host]]
        args = command(dict(file=path, libraries=[]), backend)
        mode = r["mode"]
        opt = ["--wasm-policy-global", "runtime.llvm.policy", "debug"] if mode == "aot" and start else []
        p = subprocess.run(
            [*start, vm, "--runtime-" + mode, *opt, *args],
            timeout=480,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        check(
            valid_result(p.returncode, p.stdout, r["status"], r["width"]) and sha(path) == r["sha256"],
            (host, backend, r, p.returncode, p.stdout[-330:]),
        )
        return dict(r, host=host, backend=backend, status=p.returncode, output=digest(p.stdout))

    rows = []
    with ThreadPoolExecutor(18) as pool:
        for result in pool.map(test, tasks):
            rows.append(result)
            if len(rows) % 50 == 0:
                print("checked", len(rows), flush=True)
    check(len(rows) == 1332 and all(sha(vms[a]) == h for a, h in pins.items()), "limits test completeness")
    manifest = dict(
        vm=pins,
        dependencies=deps,
        clang=sha(CC),
        linker=sha(Z / "rust-target/share/toolchains/portable/bin/wasm-ld"),
        wrapper=sha(Z / "bin/packagecc"),
        rows=rows,
        qemu_aot="debug",
    )
    verify_limits(manifest)
    (ROOT / "state-limits.json").write_text(json.dumps(manifest, sort_keys=True) + "\n")
    print(len(rows), "verified from a fresh VM process per case")


if __name__ == "__main__":
    main()
