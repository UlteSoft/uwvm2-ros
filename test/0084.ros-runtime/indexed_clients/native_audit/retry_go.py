"""Repeat only timed-out field probes with the same VM, engine arguments and Wasm bytes."""

import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from direct import go_flags
from evidence import ROOT, SDK, check, digest, guard
from verify import load, retry_fields, sha

VM = Path(os.environ["Z"]) / "build/paired/x86_64/uwvm2-ros"
OUT = (ROOT / "typed").resolve()
DEST = ROOT / "go-retry"
PLATFORMS = load(SDK / "src/platform/platform_contracts.json")["platforms"]


def retry(name):
    guard()
    check(name in PLATFORMS, name)
    folder = OUT / name / "go"
    failure = folder / "failure"
    binary = folder / "probe.wasm"
    lines = failure.read_text().splitlines()
    module = PLATFORMS[name]["extension_module"]
    command = [str(VM), *map(str, go_flags(SDK, binary, "aot", module))]
    check(
        lines[-1].startswith("subprocess.TimeoutExpired:")
        and "--runtime-aot" in lines[-1]
        and " ".join(command) == (folder / "log").read_text().splitlines()[-1],
        name,
    )
    h, vm = sha(binary), sha(VM)
    file = DEST / (name + ".json")
    if file.is_file():
        saved = load(file)
        check(
            saved["guest"] == h
            and saved["vm"] == vm
            and saved["failure"] == sha(failure)
            and saved["command"] == digest(json.dumps(command).encode())
            and saved["exit_code"] == 0,
            name,
        )
        return
    t = time.monotonic_ns()
    with (DEST / (name + ".log")).open("wb") as stream:
        result = subprocess.run(
            command,
            cwd=folder,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            timeout=1500,
        )
    elapsed = time.monotonic_ns() - t
    check(result.returncode == 0 and sha(binary) == h and sha(VM) == vm, (name, result.returncode))
    receipt = dict(
        guest=h,
        vm=vm,
        exit_code=result.returncode,
        failure=sha(failure),
        elapsed_ns=elapsed,
        command=digest(json.dumps(command).encode()),
    )
    file.write_text(json.dumps(receipt, sort_keys=True) + "\n")
    print("AOT retry", name, round(elapsed / 1e9, 2), flush=True)


def run():
    guard()
    DEST.mkdir(exist_ok=True)
    names = sorted(f.parent.parent.name for f in OUT.glob("*/go/failure"))
    check(names, "no timed out Go calls")
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(retry, names))
    retry_fields(load(OUT / "results.json"), {n: load(DEST / (n + ".json")) for n in names})


if __name__ == "__main__":
    run()
