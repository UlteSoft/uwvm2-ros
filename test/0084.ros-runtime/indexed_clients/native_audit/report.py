"""Aggregate only exact-name receipts and keep the old inventory as a fixed denominator."""

import csv
import gzip
import json
import os
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

from evidence import BASE, OUT, ROOT, SDK, SITE, check, guard
from verify import (
    ARCHES,
    CATALOG_SHA,
    LAYER_PINS,
    LEVELS,
    aggregate,
    configured_clients,
    coverage,
    inventory,
    layer_tables,
    limitations,
    load,
    retry_fields,
    sha,
    supplemental,
    timing,
    timings,
    verify_constructor,
    verify_driver_bench,
    verify_host,
    method_cases,
    performance_rows,
    verify_kernels,
    verify_benchmarks,
    verify_limit_repeat,
    verify_limits,
    verify_memory,
    verify_release_memory,
    verify_release_hosts,
    verify_paired,
    verify_profiles,
    verify_replay,
    verify_resume,
    verify_selected,
    verify_simulation,
    verify_workspaces,
)

HERE = Path(__file__).resolve().parent
DEST = ROOT / "archive"
WORK = Path(os.environ["Z"])


def dump(path, obj):
    data = json.dumps(obj, sort_keys=True, indent=1, allow_nan=False, ensure_ascii=False).encode() + b"\n"
    path.write_bytes(gzip.compress(data, mtime=0) if path.suffix == ".gz" else data)


def table(name, rows):
    with (DEST / name).open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def seal():
    (DEST / "SHA256SUMS").write_text(
        "".join(
            sha(f) + "  " + f.name + "\n"
            for f in sorted(DEST.iterdir())
            if f.is_file() and f.name != "SHA256SUMS"
        )
    )


def kernels(vm, path=ROOT / "memory-bench"):
    if (path / "vm").exists():
        check((path / "vm").read_text().strip() == vm, "different VM benchmark")
    data = dict(
        vm=vm,
        wasmtime=(path / "wasmtime").read_text().strip(),
        version=(path / "version").read_text().strip(),
        groups={},
    )

    def collect(folder, files):
        results = []
        for file in files:
            for line in (folder / file).read_text().splitlines():
                rec = json.loads(line)
                check(sha(folder / (rec["case"] + ".wasm")) == rec["wasm"], rec["case"])
                results.append(rec)
        return results

    for line in (path / "cpus").read_text().splitlines():
        group, cpu = line.split()
        folder = path / group
        data["groups"][group] = dict(
            cpu=int(cpu),
            main=collect(folder, ("kernels.jsonl", "wire.jsonl")),
            repeat=collect(folder / "repeat", ("wasmtime.jsonl", "extension.jsonl")),
        )
    verify_kernels(data, vm)
    return data


def simulation(folder=ROOT / "simulation"):
    import re

    def records(base, *files):
        return [json.loads(line) for f in files for line in (base / f).read_text().splitlines()]

    log = (folder / "unittest.log").read_text()
    check(log.rstrip().endswith("\nOK") and "\nRan 54 tests in " in log, "unit tests must pass without skips")
    tests = sorted(re.findall(r"^(test_\w+ \([^)]+\)) \.\.\.", log, re.M))
    packets = {f.name: sha(f) for f in (folder / "digit").iterdir() if f.suffix in (".bin", ".packet")}
    result = dict(
        cpu=int((folder / "cpu").read_text()),
        tests=tests,
        digit=packets,
        trajectories=records(folder, "trajectories.jsonl", "unitree.jsonl"),
        timing=records(folder, "bench-sim.jsonl", "unitree-bench.jsonl"),
        motion=load(folder / "motion.json"),
    )
    if "SIM_REFERENCE" in os.environ:
        base = Path(os.environ["SIM_REFERENCE"]).resolve()
        check(base.is_relative_to(WORK.resolve()) and base != folder.resolve(), "simulation baseline")
        check(
            records(base, "trajectories.jsonl", "unitree.jsonl") == result["trajectories"],
            "changed trajectory",
        )
        result["baseline"] = records(base, "bench-sim.jsonl", "unitree-bench.jsonl")
    verify_simulation(result)
    return result


def build():
    guard()
    DEST.mkdir(exist_ok=True)
    original = BASE / "native-methods.csv"
    check(sha(original) == CATALOG_SHA, "unexpected inventory")
    with original.open() as stream:
        baseline = list(csv.DictReader(stream))
    source = load(ROOT / "inventory.json")
    prior = load(ROOT / "ref/vendor_methods.json")
    check(
        source["contracts"] == prior["contracts"] == sha(SDK / "src/platform/platform_contracts.json"),
        "contract",
    )
    compare = {(p, x["name"]): x for p, v in source["platforms"].items() for x in v}
    check(len(compare) == len(baseline), "SDK inventory length")
    from lookup_names import expected_names

    expected = expected_names()
    check(all(expected[p][n] == r["embedded"] for (p, n), r in compare.items()), "live inventory")
    check(
        all(
            set(source["lookups"][p]) == {k for k, v in fields.items() if v} for p, fields in expected.items()
        ),
        "SDK lookup catalog",
    )
    methods = {p: load(OUT / (p + ".json")) for p in LEVELS}
    for row in baseline:
        p, n = row["platform"], row["catalog_name"]
        e = compare[p, n]
        check(
            row["embedded_lookup"] == str(e["contract_preview"])
            and row["from_extractor"] == str(e["extracted"])
            and row["from_domain_spec"] == str(e["domain_spec"]),
            (p, n),
        )
        if p == "abb":
            check(
                e["declaration"]["kind"] == methods[p][n]["kind"]
                and e["declared_method"] == (methods[p][n]["level"] != "legacy"),
                n,
            )
        if row["vendor_sdk_offline"] == "UNTESTED" and p not in LEVELS:
            check(not e["extracted"] and e["domain_spec"], (p, n))
            methods.setdefault(p, {})[n] = dict(level="specification", reason="no matched implementation")
    extra = load(OUT / "abb_extra.json")
    check(
        {k: v["declaration"] for k, v in extra.items()} == source["additional_declarations"]["abb"],
        "supplementary declarations",
    )
    spot = load(ROOT / "ref/spot/spot.json")
    services = load(ROOT / "ref/services.json")
    check(spot["capture"] == sha(WORK / "build/scripted/boston_dynamics/js/js.out"), "spot capture")
    check(
        services["summary"]["catalog_sha256"]
        == sha(SDK / "include/u2rosv2/platform/shared/ros_services.json"),
        "ROS registry",
    )
    proof = dict(
        methods=methods,
        dispatch=load(OUT / "dispatch.json"),
        arity=load(OUT / "arity.json"),
        enums=load(OUT / "enums.json"),
        configured_client=load(OUT / "pro630.json"),
        client_controls=load(OUT / "pro630-checks.json"),
        regression=prior,
        extra=extra,
        spot=spot,
        services=services,
    )
    rows = inventory(baseline, proof)
    print(Counter(r["group"] for r in rows))
    print(Counter(r["level"] for r in rows))
    table("abb-extra.csv", supplemental(extra))
    table("names.csv", rows)
    table("method-cases.csv", method_cases(proof))
    table("platforms.csv", aggregate(rows))
    table("coverage.csv", coverage(rows, supplemental(extra)))
    table("limitations.csv", limitations(proof))
    table("configured.csv", configured_clients(proof))
    dump(DEST / "arity-timing.json", load(OUT / "arity-timing.json"))
    dump(DEST / "evidence.json.gz", proof)
    dump(DEST / "stretch-perf.json", load(OUT / "stretch-perf.json"))
    measurements = load(OUT / "binding.json")
    timing(measurements)
    dump(DEST / "timing.json", measurements)
    if (OUT / "core-timing.json").is_file():
        dump(DEST / "core-timing.json", load(OUT / "core-timing.json"))
    if "REPEAT_ARCHIVE" in os.environ:
        other = Path(os.environ["REPEAT_ARCHIVE"]).resolve()
        check(
            other.is_relative_to(WORK.resolve()) and other != DEST.resolve(),
            "expected separate scratch archive",
        )
        replica = dict(
            stretch=load(other / "stretch-perf.json"),
            timing=load(other / "timing.json"),
            arity=load(other / "arity-timing.json"),
            digests={
                k: sha(other / k) for k in ("names.csv", "platforms.csv", "evidence.json.gz", "abb-extra.csv")
            },
        )
        if (other / "core-timing.json").is_file():
            replica["pinned"] = load(other / "core-timing.json")
        dump(DEST / "repeat.json", replica)
    timings(DEST)
    snapshots = {}
    assets = [
        *HERE.glob("*.py"),
        *HERE.glob("*.sh"),
        *HERE.glob("*.cpp"),
        *HERE.glob("*.diff"),
        HERE / "sources.json",
        HERE / "usb_requires_device.json",
    ]
    snapshots["runners"] = {p.name: sha(p) for p in assets}
    src = [
        SDK / "src/platform" / p
        for p in (
            "native_inventory.py",
            "contracts_loader.py",
            "domain_sdk_emitters.py",
            "abb/declarations.json",
            "platform_contracts.json",
        )
    ]
    for name in LEVELS:
        folder = SITE / name
        for suffix in (".py", ".hpp", ".inc", ".cpp", ".json"):
            src.extend(folder.glob("*" + suffix))
    for platform in sorted({row["platform"] for row in baseline}):
        src.append(SDK / "include/u2rosv2/platform" / platform / "wat/robot.wat")
        ident = platform.replace("-", "_")
        src.append(SDK / "include/u2rosv2/platform" / platform / "c/uwrosv2" / ident / "robot.h")
    src.extend(
        SDK / "src/platform" / filename
        for filename in ("extract_platform_contracts.py", "official_parity.py", "generate.py")
    )
    src.append(SDK / "include/u2rosv2/platform/shared/reader.mjs")
    state = SITE / "robot_state"
    for pattern in ("*.py", "*.h", "*.json", "tests/*.py", "tests/*.c", "rust/profiles.rs"):
        src.extend(state.glob(pattern))
    routes = ("robot_state_profiles.inc", "robot_state_routes.inc")
    scene = Path(os.environ["V"]) / "src/uwvm2/imported/ros/scene"
    deployer = Path(os.environ.get("DEPLOYER", SDK.parent / "wros-deployer"))
    snapshots["scene"] = {n: sha(scene / n) for n in routes}
    snapshots["deployer"] = {"src/robot_state_routes.rs": sha(deployer / "src/robot_state_routes.rs")}
    snapshots["sdk"] = {str(p.relative_to(SDK)): sha(p) for p in sorted(src)}
    snapshots["vm"] = {
        p.name: sha(p)
        for p in [
            *(
                Path(os.environ["I"]) / n
                for n in (
                    "method_clients.py",
                    "method_typed.py",
                    "method_scripts.py",
                    "domain_methods.py",
                    "upstream_matrix.py",
                    "verify_matrix.py",
                    "field_clients.py",
                    "field_matrix.py",
                    "field_readers.py",
                    "field_scripts.py",
                    "observation_cases.py",
                )
            ),
            Path(os.environ["I"]) / "vendor_methods.py",
            Path(os.environ["I"]) / "elephant_contracts.py",
            Path(os.environ["I"]) / "spot_methods.py",
            Path(os.environ["I"]) / "service_matrix.py",
        ]
    }
    indexed = Path(os.environ["I"])
    for source in ("generic.py", "platform_profiles.py", "run.py", "relay.py", "direct.py"):
        snapshots["vm"][source] = sha(indexed / source)
    snapshots["runtime"] = {
        name: sha(indexed.parent / name)
        for name in (
            "run_ros_memory_types.py",
            "state_workspace_guest.c",
            "state_wide_boundary_guest.c",
            "state_tag_boundary_guest.c",
            "replay_ros_indexed_sdk.py",
            "robot_state_arm_matrix.py",
            "run_ros_indexed_sdk.py",
            "benchmark_ros_memories.py",
            "run_scene_vm.py",
            "run_scene_memtag.py",
            "run_ros_sdk_matrix.py",
        )
    }
    snapshots["catalog"] = sha(original)
    snapshots["sources"] = load(HERE / "sources.json")
    shutil.copyfile(HERE / "verify.py", DEST / "verify.py")
    if "--methods-only" in sys.argv:
        return
    runs = []
    folders = [ROOT, ROOT / "layer-repeat"]
    if os.environ.get("EXTRA_LAYER_RUNS"):
        folders.extend(Path(v) for v in os.environ["EXTRA_LAYER_RUNS"].split(os.pathsep))
    for folder in folders:
        check(folder.resolve().is_relative_to(WORK.resolve()), "layer run location")
        runs.append({name: load(folder / (name + ".json")) for name in LAYER_PINS})
    for name in LAYER_PINS:
        check(
            len({(folder / (name + ".json")).resolve() for folder in folders}) == len(folders),
            "independent layer files",
        )
    for name, records in layer_tables(runs, rows).items():
        table(name, records)
    dump(DEST / "vendor-runs.json.gz", runs)
    drivers = [load(ROOT / f"driver-bench{suffix}.json") for suffix in ("", "-repeat")]
    drivers.extend(load(p) for p in sorted(ROOT.glob("driver-bench-[0-9]*.json")))
    verify_driver_bench(drivers)
    dump(DEST / "driver-bench.json", drivers)
    factory = load(OUT / "factory.json")
    verify_constructor(proof, factory)
    dump(DEST / "factory.json", factory)
    import verify_matrix
    from names_report import collect
    from verify import compare_languages, lookup_timing, verify_fields, verify_languages

    field_data = dict(
        reference=load(ROOT / "reference/report.json"),
        field_matrix=load(ROOT / "fields/report.json"),
        typed=load(ROOT / "typed/results.json"),
        projected=load(ROOT / "projected/results.json"),
    )
    field_root = ROOT
    if (ROOT / "go-retry").is_dir():
        from retry_go import retry

        keys = [f.stem for f in sorted((ROOT / "go-retry").glob("*.json"))]
        for name in keys:
            retry(name)
        initial = field_data["typed"]
        logs = {name: load(ROOT / "go-retry" / (name + ".json")) for name in keys}
        field_data.update(typed_initial=initial, go_retries=logs, typed=retry_fields(initial, logs))
        # Do not edit the original field runner's failed rows. Present the
        # independent matrix validator with a private view of the combined run.
        field_root = Path(tempfile.mkdtemp(dir=ROOT))
        for name in ("reference", "fields", "projected"):
            (field_root / name).symlink_to(ROOT / name)
        (field_root / "typed").mkdir()
        for source in (ROOT / "typed").iterdir():
            if source.is_dir():
                (field_root / "typed" / source.name).symlink_to(source)
        dump(field_root / "typed/results.json", field_data["typed"])
    track = verify_matrix.upstream(
        field_root,
        load(SDK / "src/platform/platform_contracts.json")["platforms"],
        prior["vm"],
        prior["contracts"],
    )
    check(sum(r["preserved"] for r in track) == 262, "field preservation")
    verify_fields(field_data, BASE / "fields.csv", prior["vm"], prior["contracts"])
    dump(DEST / "field-receipts.json.gz", field_data)
    dataset = collect(rows, supplemental(extra), BASE / "methods.csv")
    dump(DEST / "languages.json.gz", dataset)
    if "REPEAT_LANGUAGES" in os.environ:
        second = Path(os.environ["REPEAT_LANGUAGES"]).resolve()
        check(
            second.is_relative_to(WORK.resolve()) and not second.is_relative_to(ROOT.resolve()),
            "independent language run",
        )
        replica = load(second)
        verify_languages(replica, rows, supplemental(extra), BASE / "methods.csv")
        compare_languages(dataset, replica)
        dump(DEST / "languages-repeat.json.gz", replica)
    bench = load(ROOT / "bench-names/results.json")
    check(bench["binary"] == sha(ROOT / "bench-names/bench"), "benchmark binary")
    lookup_timing(bench)
    dump(DEST / "lookup-timing.json", bench)
    hosts = {}
    pins = load(WORK / "integrity/pins.json")
    for arch in ARCHES:
        host = load(ROOT / "hosts" / arch / "report.json")
        host["lookups"] = load(ROOT / "lookup" / (arch + ".json"))
        vm = "build/paired/" + arch + "/uwvm2-ros"
        check(host["vm"] == pins[vm] == sha(WORK / vm), arch)
        for r in host["lookups"]:
            binary = ROOT / "lookup" / (r["target"] + ("-negative" if r["negative"] else "") + ".wasm")
            check(sha(binary) == r["wasm"], binary)
        hosts[arch] = host
    platforms = {r["platform"] for r in rows}
    manifest = load(WORK / "build/carriers-input/manifest.json")
    executables = dict(
        vm={arch: pins["build/paired/" + arch + "/uwvm2-ros"] for arch in ARCHES},
        carriers={p: manifest[f"carriers-{p}.wasm"] for p in platforms},
        lookup={b.stem: sha(b) for b in (ROOT / "lookup").glob("*.wasm")},
    )
    if (ROOT / "state-limits.json").is_file():
        from limit_inputs import BUILD

        executables["release_vm"] = {a: sha(BUILD / a / "uwvm2-ros") for a in ARCHES}
    snapshots["executables"] = executables
    dump(DEST / "inputs.json", snapshots)
    verify_host(hosts, platforms, prior["vm"], executables)
    dump(DEST / "hosts.json", hosts)
    workspaces = load(ROOT / "state-workspaces.json")
    verify_workspaces(workspaces, snapshots, hosts)
    check(sha(WORK / "bin/packagecc") == workspaces["compiler"], "state guest compiler")
    for r in workspaces["rows"]:
        if r["arch"] in ("x86_64", "i686"):
            binary = ROOT / ("work-" + r["arch"]) / ("robot_state-" + r["target"] + "." + r["lang"] + ".wasm")
            check(sha(binary) == r["wasm"], "changed state guest")
    dump(DEST / "state-workspaces.json", workspaces)
    if (ROOT / "state-limits.json").is_file():
        limits = load(ROOT / "state-limits.json")
        if (ROOT / "prior-bulk.json").is_file():
            before = load(ROOT / "prior-bulk.json")
            check(before["vm"] == executables["vm"]["x86_64"], "original VM digest")
            limits.update(prior_bulk=before["rows"], prior_vm=before["vm"])
        verify_limits(limits)
        check(limits["vm"] == executables["release_vm"], "release VM changed")
        release_hosts = {}
        folder = ROOT / "release-matrix"
        for arch in ARCHES:
            row = load(folder / "hosts" / arch / "report.json")
            row["lookups"] = load(folder / "lookup" / (arch + ".json"))
            for r in row["lookups"]:
                file = r["target"] + ("-negative" if r["negative"] else "") + ".wasm"
                check(sha(folder / "lookup" / file) == r["wasm"], file)
            release_hosts[arch] = row
        verify_release_hosts(release_hosts, hosts, executables, limits)
        dump(DEST / "release-hosts.json.gz", release_hosts)
        dump(DEST / "state-limits.json.gz", limits)
        if "REPEAT_LIMITS" in os.environ:
            other = Path(os.environ["REPEAT_LIMITS"]).resolve()
            check(
                other.is_relative_to(WORK.resolve()) and other != (ROOT / "state-limits.json").resolve(),
                "independent boundary comparison",
            )
            repeated = load(other)
            verify_limit_repeat(limits, repeated)
            dump(DEST / "state-limits-repeat.json.gz", repeated)

    def collect_memory(path):
        multi = {}
        for file in path.glob("*/results.json"):
            report = load(file)
            for name, h in report["inputs"].items():
                check(sha(file.parent / name) == h, name)
            multi[file.parent.name] = report
        return multi

    if (ROOT / "state-limits.json").is_file():
        release = collect_memory(ROOT / "release-matrix" / "memory")
        verify_release_memory(release, hosts, snapshots["runtime"]["run_ros_memory_types.py"], limits)
        dump(DEST / "release-memory.json.gz", release)
    multi = collect_memory(ROOT / "memory")
    verify_memory(multi, hosts, snapshots["runtime"]["run_ros_memory_types.py"])
    dump(DEST / "memory.json.gz", multi)
    if "REPEAT_MEMORY" in os.environ:
        copied = Path(os.environ["REPEAT_MEMORY"]).resolve()
        check(
            copied.is_relative_to(WORK.resolve()) and copied != (ROOT / "memory").resolve(), "memory repeat"
        )
        replay = {p.parent.name: load(p) for p in copied.glob("*/results.json")}
        verify_replay(multi, replay)
        dump(DEST / "memory-replay.json.gz", replay)
    if "SELECTED_MEMORY" in os.environ:
        folder = Path(os.environ["SELECTED_MEMORY"]).resolve()
        check(folder.is_relative_to(WORK.resolve()) and folder != (ROOT / "memory").resolve(), "selected run")
        selected = {p.parent.name: load(p) for p in folder.glob("*/results.json")}
        verify_selected(multi, selected)
        dump(DEST / "memory-selected.json.gz", selected)
    resume = load(ROOT / "resume.json")
    verify_resume(resume, multi)
    dump(DEST / "resume.json", resume)
    first = simulation()
    dump(DEST / "simulation.json.gz", first)
    pairs = [json.loads(line) for line in (ROOT / "simulation/paired.jsonl").read_text().splitlines()]
    verify_paired(pairs, first)
    dump(DEST / "paired.json.gz", pairs)
    if "SIM_REPEAT" in os.environ:
        other = Path(os.environ["SIM_REPEAT"]).resolve()
        check(
            other.is_relative_to(WORK.resolve()) and other != (ROOT / "simulation").resolve(),
            "simulation repeat",
        )
        dump(DEST / "simulation-repeat.json.gz", simulation(other))
    dump(DEST / "memory-benchmark.json.gz", kernels(executables["vm"]["x86_64"]))
    if "release_vm" in executables:
        release_vm = executables["release_vm"]["x86_64"]
        results = kernels(release_vm, ROOT / "release-matrix/memory-bench")
        dump(DEST / "release-benchmark.json.gz", results)
        direct = load(ROOT / "wire-compare/results.json")
        recheck = ROOT / "recheck"
        check((recheck / "vm").read_text().strip() == release_vm, "wrong follow-up VM")
        direct["wasmtime"] = (recheck / "wasmtime").read_text().strip()
        direct["recheck"] = {}
        for line in (recheck / "cpus").read_text().splitlines():
            kind, cpu = line.split()
            samples = [json.loads(r) for r in (recheck / kind / "cases.jsonl").read_text().splitlines()]
            direct["recheck"][kind] = dict(cpu=int(cpu), rows=samples)
        for kind, group in direct["groups"].items():
            follow = ROOT / "wire-compare" / kind / "followup.jsonl"
            group["followup"] = (
                [json.loads(line) for line in follow.read_text().splitlines()] if follow.is_file() else []
            )
        for collection, path in (("groups", ROOT / "wire-compare"), ("recheck", recheck)):
            for kind, trial in direct[collection].items():
                for row in [*trial["rows"], *trial.get("followup", [])]:
                    check(sha(path / kind / (row["case"] + ".wasm")) == row["wasm"], row["case"])
        dump(DEST / "memory-comparison.json.gz", direct)
        verify_benchmarks(DEST, executables)
        table("performance.csv", performance_rows(results, direct))
    generic = load(ROOT / "generic/results.json")
    profiles = load(ROOT / "profiles/results.json")
    verify_profiles(generic, profiles, snapshots, {r["language"] for r in dataset})
    for row in generic["rows"]:
        wasm = (
            ROOT / "generic" / ("relay.wasm" if row["route"] == "carrier" else row["language"] + "/abi.wasm")
        )
        check(sha(wasm) == row["guest"], row["language"])
    for group, kind in (("rows", "query"), ("controls", "full")):
        for row in profiles[group]:
            platform = row["platform"]
            check(sha(ROOT / "profiles" / platform / (kind + ".wasm")) == row["sha256"], platform)
    dump(DEST / "generic.json", generic)
    dump(DEST / "profiles.json.gz", profiles)
    seal()


if __name__ == "__main__":
    build()
