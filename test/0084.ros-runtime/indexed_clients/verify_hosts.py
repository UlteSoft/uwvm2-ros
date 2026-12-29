"""Reconcile native receipts, Linux-user QEMU runs and QEMU system guest shards by case, status and module digest."""

import argparse
import hashlib
from collections import Counter
import csv
import re
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_scene_vm import sha, verify_gate
from relay import verify_output

HOSTS = ("x86_64", "i686", "aarch64", "armhf", "arm")
GROUPS = ("core", "vm", "delivery", "frames", "codecs", "dispatch", "carriers")


def require(ok, context):
    if not ok:
        raise ValueError(context)


LINUX_AOT_POLICIES = ("debug", "fast-compile", "balanced", "max")


def linux_commands(lines, policy):
    """Bind any explicit AOT policy to a second digest of the executed command list."""
    require(policy in LINUX_AOT_POLICIES, ("Linux AOT policy", policy))
    commands = []
    for line in lines:
        key, rc, runtime, *args = line.split()
        require(runtime in ("--runtime-aot", "--runtime-int") and key.endswith("-" + runtime.removeprefix("--runtime-")), key)
        require("runtime.llvm.policy" not in args, ("policy already specified", key))
        if runtime == "--runtime-aot":
            args = ["--wasm-policy-global", "runtime.llvm.policy", policy, *args]
        commands.append(" ".join([key, rc, runtime, *args]))
    digest = hashlib.sha256(("\n".join(commands) + "\n").encode()).hexdigest()
    return commands, digest


def load(f):
    return json.loads(f.read_text())


def collect(rows):
    out = {}
    for name, value in rows:
        require(name not in out, ("duplicate", name))
        out[name] = value
    return out


def guest_receipt(log, retry=None):
    lines = log.read_text().splitlines()
    require(lines and lines[0].startswith("LINUX aarch64 "), log)
    errors = [line for line in lines if line.startswith("FAIL ")]
    require(not errors or retry is not None, log)
    passed = collect(
        (name, int(status))
        for _, name, status in (line.split() for line in lines if line.startswith("PASS "))
    )
    require(
        [line for line in lines if line.startswith("MATRIX_DONE ")]
        == [f"MATRIX_DONE {len(passed)} {len(errors)}"],
        log,
    )
    for line in errors:
        # Raw wait status 14 is the per-test SIGALRM. Never convert a wrong
        # result, trap or missing receipt to a retry.
        found = re.fullmatch(r"FAIL (go-[a-zA-Z0-9_-]+-aot) 14 0 *", line)
        require(found is not None and found[1] not in passed, (log, line))
        key = found[1]
        passed[key] = retry(key)
    return passed


def sdk_commands(folder, path, sdk, entries):
    """Derive the complete command set from the SDK, not from the execution receipt."""
    from direct import go_flags
    from generic import WASI
    from run_ros_sdk_matrix import flags

    prefixes = {
        "frames-input": ("wat", "send-c", "send-c++"),
        "dispatch-input": ("dispatch",),
        "codecs-input": ("as", "rust", "zig", "go"),
        "carriers-input": ("carriers",),
        "tagged-input": ("carriers",),
    }
    expected = {}
    for name, entry in entries.items():
        for prefix in prefixes[folder]:
            stem = prefix + "-" + name
            binary = stem + ".wasm"
            for engine in ("int", "aot"):
                if prefix in ("wat", "send-c", "send-c++"):
                    args = ["--runtime-" + engine, "--runtime-compile-threads", "1",
                            "--runtime-llvm-jit-cache-path", "disable"]
                    if prefix != "wat":
                        args += ["--wasm-set-main-module-name", "main", *WASI]
                    args += ["--run", binary]
                elif prefix == "go":
                    args = go_flags(sdk, path / binary, engine, entry["extension_module"])
                    args[-1] = binary
                else:
                    args = flags(entry["extension_module"], binary, engine)
                    if folder == "tagged-input":
                        args[args.index("runtime.memtag-backend") + 1] = "arm-mte"
                expected[stem + "-" + engine] = ["0", *args]
    return expected


def catalog(build, folder, sdk):
    path = build / folder
    if folder == "core-input":
        src = path / "expected.json"
        expected = load(src)
        table = {}
        for key, item in expected.items():
            wasm = item["args"][-1]
            if wasm not in table:
                table[wasm] = sha(path / wasm)
            require(table[wasm] == item["sha256"], wasm)
        return {key: (item["expected"], item["sha256"]) for key, item in expected.items()}, sha(src)
    src = path / "manifest.json"
    manifest = load(src)
    for wasm, h in manifest.items():
        require(Path(wasm).name == wasm and sha(path / wasm) == h, wasm)
    rows = [line.split() for line in (path / "argv").read_text().splitlines()]
    if folder in ("frames-input", "codecs-input", "carriers-input", "tagged-input", "dispatch-input"):
        entries = load(sdk / "src/platform/platform_contracts.json")["platforms"]
        require("argv" in manifest and collect((key, args) for key, *args in rows)
                == sdk_commands(folder, path, sdk, entries), (folder, "incomplete or changed invocation"))
    for key, rc, *args in rows:
        wasm = args[-1]
        if key.startswith("send-"):
            _, lang, p = wasm[:-5].split("-", 2)
            require(sha(build / "fields" / p / lang / "expected.bin") == manifest[wasm + ".out"], key)
        if folder == "codecs-input":
            lang, p = wasm[:-5].split("-", 1)
            srcdir = build / "typed" / p / lang
            if lang == "go":
                tiny = build / "tiny-fields" / p
                require(sha(tiny / "tiny" / "probe.go") == sha(srcdir / "probe.go"), key)
                srcdir = tiny
            require(sha(srcdir / "probe.wasm") == manifest[wasm], key)
        elif folder == "frames-input":
            if key.startswith("send-"):
                require(sha(build / "fields" / p / lang / "test.wasm") == manifest[wasm], key)
            else:
                p = wasm[4:-5]
                require(sha(build / "projected" / p / "wat/test.wasm") == manifest[wasm], key)
    if folder in ("carriers-input", "tagged-input"):
        from replay_carriers import captures

        source = build / "carriers-input"
        data = load(source / "captures.json")
        contract = sdk / "src/platform/platform_contracts.json"
        entries = load(contract)["platforms"]
        require(sha(contract) == data["contracts"] and set(data["sources"]) == set(entries), contract)
        for name, entry in entries.items():
            samples, checks = captures(build, entry)
            summary = data["sources"][name]
            binary = build / "carriers" / name / "relay.wasm"
            require(summary["inputs"] == checks and summary["calls"] == len(samples), name)
            require(summary["guest"] == sha(binary) == manifest[f"carriers-{name}.wasm"], binary)
        require(len(rows) == 2 * len(entries), folder)
        if folder == "tagged-input":
            original = (source / "argv").read_text()
            require(original.count("runtime.memtag-backend software") == len(rows), source)
            require(
                original.replace("runtime.memtag-backend software", "runtime.memtag-backend arm-mte")
                == (path / "argv").read_text(),
                folder,
            )
    if folder == "dispatch-input":
        wrappers = load(build / "wrappers/clients.json")["rows"]
        guests = {r["platform"]: r["guest"] for r in wrappers if r["language"] == "wat"}
        require(len(guests) == 36 and len(rows) == 2 * len(guests), folder)
        for name, h in guests.items():
            require(
                sha(build / "wrappers" / name / "wat/guest.wasm") == h == manifest[f"dispatch-{name}.wasm"],
                name,
            )
    if folder == "delivery-input":
        examples = load(build / "examples/examples.json")["rows"]
        for item in examples:
            key = "pack-{platform}-{language}-{target}.wasm".format(**item)
            require(item["wasm"] == manifest[key] and item["runs"] == {"aot": 0, "int": 0}, key)
        for binary in (build / "rust-bundle").glob("*.wasm"):
            require(sha(binary) == manifest[binary.name], binary)
    if folder in ("set32", "set64"):
        for binary in (build / "c-bundle").glob("*.wasm"):
            require(sha(binary) == manifest[binary.name], binary)
    return collect((key, (int(rc), manifest[args[-1]])) for key, rc, *args in rows), sha(src)


def check_shard(build, path, host, group, expected):
    """Bind this log to the exact command, module and status scheduled in its index."""
    lines = (path / "index").read_text().splitlines()
    if group == "vm":
        folder = build / ("set64" if host == "aarch64" else "set32")
    else:
        folder = build / (group + "-input")
    if group == "core" and not (folder / "argv").exists():
        original = load(folder / "expected.json")
        originals = {" ".join([key, str(item["expected"]), *item["args"]]) for key, item in original.items()}
    else:
        originals = set((folder / "argv").read_text().splitlines())
    require(lines and set(lines) <= originals, path)
    source = folder if group in ("core", "vm") else build / (path.name.rsplit("-", 4)[0] + "-input")
    keys = set()
    for line in lines:
        key, status, *_, binary = line.split()
        require(key in expected and key not in keys and Path(binary).name == binary, (path, key))
        require((int(status), sha(source / binary)) == expected[key], (path, key))
        keys.add(key)
    return keys


def arm_elf(vm, host):
    """Verify the executable ABI independently of the folder name or QEMU command."""
    with vm.open("rb") as f:
        header = f.read(52)
    require(len(header) == 52 and header[:4] == b"\x7fELF" and header[5] == 1, vm)
    machine = int.from_bytes(header[18:20], "little")
    if host == "aarch64":
        require(header[4] == 2 and machine == 183, vm)
    else:
        flags = int.from_bytes(header[36:40], "little")
        require(header[4] == 1 and machine == 40 and host in ("arm", "armhf"), vm)
        require(flags & 0x600 == (0x400 if host == "armhf" else 0x200), (host, vm))


def reconcile(build, logs, host, group, expected, manifest, vm, retries, superseded, *, user_mode=False):
    root = build / "vm" / host
    receipts = {}
    if user_mode:
        require(host in HOSTS[2:] and group in ("carriers", "frames", "codecs", "dispatch", "delivery", "tagged"),
                (host, group))
        arm_elf(root / "uwvm2-ros", host)
        src = root / (group + ".linux-user.json")
        r = load(src)
        require(r["runtime"] == vm and r["manifest"] == manifest and r["host"] == host, src)
        if "aot_policy" in r or "commands_sha256" in r:
            lines = (build / (group + "-input") / "argv").read_text().splitlines()
            _, digest = linux_commands(lines, r.get("aot_policy"))
            require(r.get("commands_sha256") == digest, (src, "AOT command digest"))
        emu = r["emulator"]
        require(emu["mode"] == "linux-user" and emu["cpu"] == "max"
                and re.fullmatch("[0-9a-f]{64}", emu["binary"]) and re.fullmatch("[0-9a-f]{64}", emu["loader"]), src)
        require(all(ok is True for k, rc, ok in r["cases"]), src)
        actual = collect((k, (rc, expected[k][1])) for k, rc, _ in r["cases"])
        receipts[src.name] = sha(src)
    elif host in HOSTS[:2]:
        src = root / ({"core": "core", "vm": "native"}.get(group, group) + ".json")
        r = load(src)
        if group == "core":
            actual = {k: tuple(v) for k, v in r.items()}
        else:
            require(r["runtime"] == vm and r["manifest"] == manifest, src)
            require(all(ok is True for k, rc, ok in r["cases"]), src)
            actual = collect((k, (rc, expected[k][1])) for k, rc, _ in r["cases"])
        receipts[src.name] = sha(src)
    else:
        rows = []
        groups = ["core-vm" if group == "core" else group]
        # Extra shards may replace an entire original batch. Only exclude
        # original receipts after checking that all commands were rescheduled.
        alternatives = {
            ("arm", "codecs"): "compiled",
            ("armhf", "codecs"): "compiled",
            ("arm", "delivery"): "packaged",
            ("armhf", "delivery"): "packaged",
            ("aarch64", "delivery"): "adm64",
        }
        replacement = alternatives.get((host, group))
        rerun = set()
        if replacement:
            for batch in root.glob(replacement + "-*-of-*-1"):
                keys = check_shard(build, batch, host, group, expected)
                require(not keys.intersection(rerun), ("duplicate replacement", batch))
                rerun.update(keys)
            if rerun:
                groups.append(replacement)

        def retry(key):
            path = root / f"retry-{host}-{key}-0-of-1-1"
            require(check_shard(build, path, host, group, expected) == {key}, path)
            log = logs / (path.name + "-" + host + "-kernel")
            require(guest_receipt(log) == {key: 0}, log)
            receipts[log.name] = sha(log)
            retries.append(key)
            return 0

        for g in groups:
            for path in sorted(root.glob(g + "-*-of-*-1")):
                log = logs / (path.name + "-" + host + "-kernel")
                if rerun and g == group:
                    keys = check_shard(build, path, host, group, expected)
                    if keys.intersection(rerun):
                        require(keys <= rerun, (path, "partial replacement"))
                        old = log.read_text().splitlines()
                        require(not any(l.startswith("FAIL ") for l in old), log)
                        superseded[log.name] = dict(commands=len(keys), sha256=sha(log))
                        continue
                passed = guest_receipt(log, retry if g == "compiled" else None)
                require(set(passed) == check_shard(build, path, host, group, expected), path)
                receipts[log.name] = sha(log)
                if group == "core":
                    diagnostics = load(path / "verified.json")
                    require(set(diagnostics) == set(passed), path)
                    for k, v in diagnostics.items():
                        require(tuple(v) == expected[k], k)
                for k, rc in passed.items():
                    rows.append((k, (rc, expected[k][1])))
        actual = collect(rows)
    require(
        expected == actual, (host, group, len(expected), len(actual), list(set(expected) ^ set(actual))[:5])
    )
    return receipts


def language_cells(build, hosts, result):
    from run import LANGUAGES

    index = load(build / "carriers-input/captures.json")["sources"]
    table = collect(((host, group, key), (status, h)) for host, group, key, status, h in result)
    cells = []
    for host in hosts:
        for name, info in sorted(index.items()):
            for language in LANGUAGES:
                capture = ""
                if language in info["inputs"]:
                    group, key = "carriers", "carriers-" + name
                    mode = "host_arguments"
                    capture = info["inputs"][language]
                elif language in ("c", "c++", "wat"):
                    group = "frames"
                    key = ("wat-" if language == "wat" else "send-" + language + "-") + name
                    mode = "wasm_frame"
                else:
                    require(language in ("rust", "zig", "go", "as"), language)
                    group, key = "codecs", language + "-" + name
                    mode = "wasm_codec"
                rc, h = table[host, group, key + "-int"]
                require(rc == 0 and table[host, group, key + "-aot"] == (0, h), key)
                cells.append((host, name, language, mode, "PASS", "PASS", h, capture))
    require(len(cells) == len(hosts) * len(index) * len(LANGUAGES), "host cells")
    return cells


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", type=Path, default=Path(__file__).resolve().parents[4] / "uwvm2-ros-sdk-v2-new")
    p.add_argument("--with-arm-mte", action="store_true")
    p.add_argument("--linux-user", action="store_true", help="require Linux user-mode QEMU receipts for ARM")
    p.add_argument("--work", type=Path, default=Path.cwd())
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--hosts", nargs="+", choices=HOSTS, default=HOSTS)
    p.add_argument("--groups", nargs="+", choices=GROUPS, default=GROUPS)
    args = p.parse_args()
    verify_gate()
    work = args.work.resolve()
    out = args.output.resolve()
    for d in (work, out):
        verify_output(d)
    build = work / "build"
    proofs = {}
    cache = {}
    result = []
    for host in args.hosts:
        proof = proofs[host] = dict(vm_sha256=sha(build / "vm" / host / "uwvm2-ros"), batches={})
        user_mode = args.linux_user and host in HOSTS[2:]
        proof["execution"] = "linux-user" if user_mode else "native" if host in HOSTS[:2] else "system-guest"
        groups = list(args.groups)
        if host == "aarch64" and args.with_arm_mte:
            groups.append("tagged")
        for group in groups:
            folder = {"vm": "set64" if host in ("x86_64", "aarch64") else "set32"}.get(
                group, group + "-input"
            )
            if folder not in cache:
                cache[folder] = catalog(build, folder, args.sdk.resolve())
            expected, manifest = cache[folder]
            retries = []
            superseded = {}
            receipts = reconcile(
                build, work / "logs", host, group, expected, manifest, proof["vm_sha256"], retries, superseded,
                user_mode=user_mode,
            )
            if user_mode:
                batch = load(build / "vm" / host / (group + ".linux-user.json"))
                emu = batch["emulator"]
                require(proof.setdefault("emulator", emu) == emu, "different emulators or loaders")
            proof["batches"][group] = dict(
                cases=len(expected),
                retried_after_timeout=retries,
                superseded=superseded,
                statuses=dict(Counter(rc for rc, _ in expected.values())),
                manifest=manifest,
                receipts=receipts,
            )
            result.extend((host, group, k, v[0], v[1]) for k, v in sorted(expected.items()))
            print(host, group, len(expected), flush=True)
            if user_mode and "aot_policy" in batch:
                proof["batches"][group].update(aot_policy=batch["aot_policy"], commands_sha256=batch["commands_sha256"])
        proof["cases"] = sum(r["cases"] for r in proof["batches"].values())
    out.mkdir(parents=True, exist_ok=False)
    import gzip, io

    with (
        (out / "hosts.csv.gz").open("wb") as f,
        gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as z,
        io.TextIOWrapper(z, encoding="utf8", newline="") as stream,
    ):
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("host", "group", "case", "verified_status", "wasm_sha256"))
        writer.writerows(result)
    summary = dict(hosts=proofs, total=len(result), cases_sha256=sha(out / "hosts.csv.gz"))
    if {"frames", "codecs", "carriers"}.issubset(args.groups):
        cells = language_cells(build, args.hosts, result)
        target = out / "host-languages.csv.gz"
        with (
            target.open("wb") as f,
            gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as z,
            io.TextIOWrapper(z, encoding="utf8", newline="") as stream,
        ):
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(
                ("host", "platform", "language", "route", "int", "aot", "module_sha256", "capture_sha256")
            )
            writer.writerows(cells)
        summary.update(language_cells=len(cells), language_cells_sha256=sha(target))
    (out / "hosts.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
