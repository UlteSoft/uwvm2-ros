"""Check robot state qualification evidence against the SDK, routes and optional local transcripts."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import statistics

HOSTS = ("x86_64", "i686", "aarch64", "armhf", "arm")
ENGINES = ("int", "aot")
NEW = ("tesla-optimus-site-full", "agility-digit-observation", "boston-dynamics-atlas-site-full",
       "boston-dynamics-stretch-site-full", "agility-digit-site-full")


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def transcript(path):
    rows = path.read_text(errors="replace").splitlines()
    return [l for l in rows if l.startswith("PASS ")]


def verify_streams(report, routes, targets, lab):
    streams = report["streams"]
    expected = {r["name"]: r["source"] for r in routes.values()
                if r["source"] in {"mujoco", "ros2-joint-state"}}
    assert {name: row["source"] for name, row in streams.items()} == expected
    generic = report["generic_example"]
    assert generic["vendor_model"] is False and generic["profile"] == NEW[0]
    assert generic["steps"] == 1000 and generic["joints"] == 21
    references = {row["profile"]: row["sha256"] for row in [*report["trajectories"], generic]}
    cases = sorted([a, t.split("-")[0], e] for a in HOSTS[:2] for t in targets for e in ENGINES)
    for name, stream in streams.items():
        assert stream["steps"] == 1000 and stream["cases"] == cases
        assert set(stream["templates"]) == {c[1] for c in cases}
        if name in references:
            assert stream["sha256"] == references[name]
        if lab:
            log = lab / "logs" / ("stream-" + name)
            assert digest(log) == stream["log_sha256"]
            rows = log.read_text().splitlines()
            assert rows.count("CASE rust-provisioned-success PASS") == len(cases)
            results = [json.loads(s) for s in rows if s.startswith("{")]
            assert sorted([r["host"], r["target"], r["mode"]] for r in results) == cases
            for r in results:
                assert r["profile"] == name and r["frames"] == stream["steps"] and r["sha256"] == stream["sha256"]
                assert r["template"] == stream["templates"][r["target"]]
            for target, sha in stream["templates"].items():
                assert digest(lab / "build/streams" / name / (target + ".wasm")) == sha
    return sum(len(cases) * row["steps"] for row in streams.values())


def verify_raw_data(report, lab):
    logs = lab / "logs"

    def lines(name):
        return [json.loads(line) for line in (logs / name).read_text().splitlines()]

    assert lines("traces-final") == report["trajectories"]
    assert lines("trace-generic") == [report["generic_example"]]
    perf = report["measurements"]
    assert lines("bench-sdk") == perf["python_sdk_ns"] + perf["simulation_ns"]
    assert lines("bench-ros-py") == [perf["ros_python"]]
    cpp = (logs / "bench-ros-cpp").read_text().splitlines()
    assert cpp[-1] == "PASS " + str(perf["ros_cpp"]["cases"])
    assert len(cpp[:-1]) == sum(map(len, perf["ros_cpp"]["ns"].values()))
    for line in cpp[:-1]:
        count, op, median, p95 = line.split()
        assert perf["ros_cpp"]["ns"][count][op] == dict(median=float(median), p95=float(p95))
    for host in HOSTS[:2]:
        data = perf[host]
        for prefix, group, rounds in (("bench-" + host + "-r", data, 3),
                                      ("full-" + host + "-", data["upgraded_site"], 3),
                                      ("quiet-" + host + "-", data["legacy_site_recheck"], 5)):
            for i in range(rounds):
                records = lines(prefix + str(i + 1))
                assert len(records) == len(group["timings_ns"])
                for raw, row in zip(records, group["timings_ns"]):
                    assert raw.pop("ns") == row["rounds_ns"][i]
                    assert all(row[k] == v for k, v in raw.items())


def verify_benchmarks(report):
    benchmarks = report["measurements"]
    for arch in HOSTS[:2]:
        profile = benchmarks[arch]
        for group, count, rounds in ((profile, 24, 3), (profile["upgraded_site"], 16, 3),
                                     (profile["legacy_site_recheck"], 4, 5)):
            stats = group["timings_ns"]
            assert len({(r["profile"], r["mode"], r["method"]) for r in stats}) == len(stats) == count
            for r in stats:
                assert len(r["rounds_ns"]) == rounds
                pairs = [v["before"]["median"] / v["after"]["median"] for v in r["rounds_ns"]]
                assert r["paired_speedup"] == round(statistics.median(pairs), 4)
            assert group["paired_speedup"] == round(statistics.median(r["paired_speedup"] for r in stats), 4)
    for op in ("encode", "decode"):
        values = [v["ns"]["before_" + op]["median"] / v["ns"]["after_" + op]["median"]
                  for v in benchmarks["python_sdk_ns"]]
        assert len(values) == report["tests"]["legacy_contracts"]
        assert benchmarks["sdk_" + op + "_median_speedup"] == round(statistics.median(values), 3)
    assert benchmarks["ros_cpp"]["cases"] == report["tests"]["ros_cpp"]
    assert sum(benchmarks["ros_python"]["cases"].values()) == report["tests"]["ros_python"]


def verify(report, sdk, deployer, lab=None):
    if not __debug__:
        raise RuntimeError("run with assertions enabled")
    vm = Path(__file__).resolve().parents[2]
    roots = {"vm": vm, "sdk": sdk, "deployer": deployer}
    assert set(report["sources"]) == set(roots)
    assert report["execution"]["memory_max"] == 64 << 30 and report["execution"]["memory_swap_max"] == 0
    if lab:
        for name, sha in report["log_files"].items():
            assert Path(name).name == name and digest(lab / "logs" / name) == sha, name
        verify_raw_data(report, lab)
        assert (lab / "logs/reproducible").read_text().count("80 reproducible") == 6
        for interruption in report.get("interruptions", []):
            assert interruption["counted"] is False
            if interruption["qemu_signal"] == "SIGSEGV":
                old = lab / "logs/earlier/final-c-wasm64_adm16-0-aarch64-kernel"
                job = lab / "logs/final-c-wasm64_adm16-aarch64-job-0"
                assert digest(old) == interruption["serial_sha256"] and not any(
                    line.startswith("STATE_DONE") for line in old.read_text(errors="replace").splitlines())
                assert digest(job) == interruption["launcher_sha256"] and "SIGSEGV" in job.read_text()
    for key, files in report["sources"].items():
        assert files
        for rel, sha in files.items():
            path = (roots[key] / rel).resolve()
            assert path.is_relative_to(roots[key].resolve()) and digest(path) == sha, rel
    routes = json.loads((sdk / "platform/robot_state/routes.json").read_bytes())
    names = [r["name"] for r in routes.values()]
    targets = runpy.run_path(str(sdk / "install/install.py"))["GUEST_PACKAGE_ABIS"]
    assert set(targets) == set(report["guests"])
    assert len(routes) == report["tests"]["legacy_contracts"] + len(NEW)
    expected_logs = {"bench-sdk", "bench-ros-py", "bench-ros-cpp", "install", "unit", "deployer-final",
                     "trace-generic", "traces-final", "reproducible"}
    for host in HOSTS[:2]:
        expected_logs.update(("live2-" + host, "humanoid-vm-" + host))
        for prefix, rounds in (("bench-" + host + "-r", 3), ("full-" + host + "-", 3), ("quiet-" + host + "-", 5)):
            expected_logs.update(prefix + str(i + 1) for i in range(rounds))
    assert expected_logs <= report["log_files"].keys()
    assert report["execution"]["stream_hosts"] == list(HOSTS[:2])
    assert len(routes) == len(set(names)) == len(set(r["sha256"] for r in routes.values()))
    assert {n for n in names if n in NEW} == set(NEW)
    assert report["hardware"] is False and report["vendor_certified"] is False
    assert set(report["hosts"]) == set(HOSTS)
    assert sorted(r["profile"] for r in report["trajectories"]) == sorted(
        r["name"] for r in routes.values() if r["source"] == "mujoco")
    catalog = json.loads((sdk / "platform/robot_state/models.json").read_bytes())
    for row in report["trajectories"]:
        assert row["steps"] == 1000 and row["model"] == catalog[row["profile"]]["assets_sha256"]
        assert row["joints"] == len(catalog[row["profile"]]["joints"])
    expected = {f"PASS {i} {mode} {tag}" for i, tag in enumerate(sorted(routes)) for mode in ENGINES}
    stream_frames = verify_streams(report, routes, targets, lab)
    verify_benchmarks(report)
    client_cases = 0
    for target, guest in report["guests"].items():
        assert tuple(guest["width_adm"]) == tuple(targets[target])
        assert set(guest["profiles"]) == set(routes)
        for tag, row in guest["profiles"].items():
            assert row["contract_sha256"] == routes[tag]["sha256"]
            if lab:
                sample = lab / "build/samples" / (routes[tag]["name"] + ".bin")
                assert digest(sample) == row["frame_sha256"]
        assert set(guest["runs"]) == set(HOSTS)
        for host, languages in guest["runs"].items():
            assert set(languages) == {"c", "c++"}
            for language, result in languages.items():
                assert result["distinct_passes"] == len(expected)
                assert result["transcripts"] and not result["partial_transcripts"]
                prefix = "final-" + language + "-" + target.split("-")[0] + "-"
                assert all(n.startswith(prefix) and n.endswith(host + ("-kernel" if host not in HOSTS[:2] else ""))
                           for n in result["transcripts"])
                if lab:
                    observed = set()
                    for name, sha in result["transcripts"].items():
                        assert Path(name).name == name
                        path = lab / "logs" / name
                        assert digest(path) == sha, name
                        rows = transcript(path)
                        assert len(set(rows)) == len(rows) and not observed.intersection(rows)
                        if host not in HOSTS[:2]:
                            output = path.read_text(errors="replace").splitlines()
                            assert "WIRE_PASS" in output and "MANIFEST_DIGIT_PASS" in output
                            assert f"STATE_DONE {len(rows)}" in output
                        observed.update(rows)
                    assert observed == expected, (target, host, language, len(observed))
                    folder = lab / "build" / ("final-" + language + "-" + target.split("-")[0])
                    for i, tag in enumerate(sorted(routes)):
                        assert digest(folder / f"{i}.wasm") == guest["profiles"][tag][language + "_sha256"]
                client_cases += len(expected)
    signed = negatives = 0
    for host, info in report["hosts"].items():
        deployments = info["deployments"]
        if lab:
            assert {"state-driver", "uwvm2-ros", "wros-deployer", "cosign", "attachment-provisioner"} <= set(info["artifacts"])
            for name, sha in info["artifacts"].items():
                assert Path(name).name == name and digest(lab / "build" / host / name) == sha
        observed = set()
        for run in deployments:
            assert run["negative_wrong_route"] and run["hardware"] is False
            if lab:
                assert Path(run["directory"]).name == run["directory"]
                serial = lab / "build" / host / run["directory"] / "serial.log"
                assert digest(serial) == run["sha256"]
                log = serial.read_text(errors="replace").splitlines()
                assert "STATE_SIGNED_PASS" in log and "STATE_SIGNED_FAILED" not in log
                assert "CASE denied-wrong-route PASS" in log
                assert sorted(l.split()[1] for l in log if l.startswith("CASE signed-") and l.endswith(" PASS")) == sorted(run["cases"])
            for case, profile in run["cases"].items():
                assert profile in names and case.startswith("signed-")
                assert (run["set"], profile) not in observed
                observed.add((run["set"], profile))
            negatives += 1
        assert observed == ({("wat", n) for n in names} | {(t, n) for t in targets for n in NEW})
        signed += len(observed)
    assert report["totals"] == dict(guest_runs=client_cases, signed=signed, rejected_wrong_route=negatives,
                                    stream_frames=stream_frames,
                                    model_steps=sum(r["steps"] for r in report["trajectories"]))
    return report["totals"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--deployer", type=Path, required=True)
    parser.add_argument("--lab", type=Path, help="optional retained qualification directory beneath the project's .tmp")
    parser.add_argument("--report", type=Path, default=Path(__file__).resolve().parents[2] /
                        "documents/runtime/robot-state-abi-20261213.json")
    args = parser.parse_args()
    print(json.dumps(verify(json.loads(args.report.read_bytes()), args.sdk, args.deployer, args.lab)))
