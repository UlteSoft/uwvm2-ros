"""Reject incomplete, duplicated, or incorrectly labelled evidence, even before sealing."""

import csv
import unittest
from copy import deepcopy
from pathlib import Path

import verify

ROOT = Path.cwd() / "archive"


class Cases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.receipts = verify.load(ROOT / "evidence.json.gz")
        cls.hosts = verify.load(ROOT / "hosts.json")
        cls.pins = verify.load(ROOT / "inputs.json")["executables"]
        with (ROOT.parent / "ros-review-1216/native-methods.csv").open() as stream:
            cls.baseline = list(csv.DictReader(stream))
        cls.platforms = {r["platform"] for r in cls.baseline}
        cls.vm = cls.receipts["regression"]["vm"]
        cls.rows = verify.inventory(cls.baseline, cls.receipts)
        cls.languages = verify.load(ROOT / "languages.json.gz")
        cls.extra = verify.supplemental(cls.receipts["extra"])
        verify.verify_host(cls.hosts, cls.platforms, cls.vm, cls.pins)

    def bad_languages(self, samples):
        with self.assertRaises(ValueError):
            verify.verify_languages(
                samples, self.rows, self.extra, ROOT.parent / "ros-review-1216/methods.csv"
            )

    def test_repeated_cell(self):
        self.bad_languages([self.languages[1], *self.languages[1:]])

    def test_truncated_catalog(self):
        r = next(i for i, r in enumerate(self.languages) if r["platform"] == "elephant")
        data = self.languages.copy()
        data[r] = dict(data[r], names=64)
        self.bad_languages(data)

    def test_missing_cross_model(self):
        self.bad_languages([dict(r, cross_model=0) for r in self.languages])

    def test_displaced_method(self):
        self.bad_languages([dict(self.languages[0], methods=["unrelated"] * 4), *self.languages[1:]])

    def test_changed_rerun(self):
        with self.assertRaises(ValueError):
            verify.compare_languages(
                self.languages, [dict(self.languages[0], bindings={}), *self.languages[1:]]
            )

    def test_rtde_without_trace(self):
        n, r = next(iter(self.receipts["methods"]["universal_robots"].items()))
        with self.assertRaises(ValueError):
            verify.verify_receipt("universal_robots", n, dict(r, trace=""))

    def test_one_changed_field(self):
        data = verify.load(ROOT / "field-receipts.json.gz")
        data["field_matrix"]["rows"][0]["fields"][0]["outputs"]["lua"] = "0" * 64
        with self.assertRaises(ValueError):
            verify.verify_fields(
                data,
                ROOT.parent / "ros-review-1216/fields.csv",
                self.vm,
                self.receipts["regression"]["contracts"],
            )

    def test_rejection_reported_as_success(self):
        k, r = next((k, r) for k, r in self.receipts["methods"]["hello_robot"].items() if "rejection" in r)
        with self.assertRaises(ValueError):
            verify.verify_receipt("hello_robot", k, dict(r, level="body"))

    def test_conversion_outcomes(self):
        k, r = next((k, r) for k, r in self.receipts["methods"]["hello_robot"].items() if "numerical" in r)
        sample = deepcopy(r)
        sample["numerical"][0]["value"] = 42
        with self.assertRaises(ValueError):
            verify.verify_receipt("hello_robot", k, sample)

    def test_missing_receipt(self):
        proof = dict(self.receipts, methods=self.receipts["methods"].copy())
        del proof["methods"]["universal_robots"]
        with self.assertRaisesRegex(ValueError, "missing"):
            verify.inventory(self.baseline, proof)

    def test_duplicate_name(self):
        with self.assertRaises(ValueError):
            verify.inventory(self.baseline + [self.baseline[0]], self.receipts)

    def test_duplicate_json(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            verify.unique([("x", 1), ("x", 2)])

    def test_level(self):
        with self.assertRaises(ValueError):
            verify.verify_receipt("kinova", "example", {"level": "body"})

    def test_array_tail(self):
        name, r = next((k, v) for k, v in self.receipts["methods"]["doosan"].items() if v["changed_inputs"])
        edited = deepcopy(r)
        edited["changed_inputs"][next(iter(edited["changed_inputs"]))] = r["observation"]
        with self.assertRaises(ValueError):
            verify.verify_receipt("doosan", name, edited)

    def test_kinova_control(self):
        name, r = next((k, v) for k, v in self.receipts["methods"]["kinova"].items() if v["tail_control"])
        with self.assertRaises(ValueError):
            verify.verify_receipt("kinova", name, dict(r, tail_control=False))

    def test_trace(self):
        name = "RWSClient::startSubscription"
        r = dict(self.receipts["extra"][name], kind="public_member")
        verify.verify_receipt("abb", name, r)
        with self.assertRaises(ValueError):
            verify.verify_receipt("abb", name, dict(r, trace=r["trace"].replace("T/M", "T/X")))

    def test_failure_as_pass(self):
        key, r = next(
            (k, v) for k, v in self.receipts["methods"]["elephant"].items() if v["level"] == "vendor_error"
        )
        with self.assertRaises(ValueError):
            verify.verify_receipt("elephant", key, dict(r, response="0" * 64))

    def bad_host(self, data):
        with self.assertRaises(ValueError):
            verify.verify_host(data, self.platforms, self.vm, self.pins)

    def test_missing_platform(self):
        data = deepcopy(self.hosts)
        data["arm"]["runs"].pop()
        self.bad_host(data)

    def test_false_control(self):
        data = deepcopy(self.hosts)
        next(x for x in data["aarch64"]["lookups"] if x["negative"])["exit_code"] = 0
        self.bad_host(data)

    def test_wrong_image(self):
        data = deepcopy(self.hosts)
        for host in data.values():
            for row in host["lookups"]:
                if row["target"] == "wasm64_adm16":
                    row["wasm"] = "0" * 64
        self.bad_host(data)

    def test_timing(self):
        t = verify.load(ROOT / "timing.json")
        t["request"]["speedup"] += 1
        with self.assertRaises(ValueError):
            verify.timing(t)

    def test_spot(self):
        spot = deepcopy(self.receipts["spot"])
        spot["cases"][0]["method"] = "unrelated"
        name = next(
            r["vendor_sdk_method"]
            for r in self.baseline
            if r["platform"] == "boston_dynamics" and r["vendor_sdk_method"]
        )
        for row in spot["cases"]:
            if row["method"] == name:
                row["method"] = "unrelated"
        with self.assertRaises(ValueError):
            verify.inventory(self.baseline, dict(self.receipts, spot=spot))

    def test_missing_configured_client(self):
        items = self.receipts["configured_client"].copy()
        items.pop("Pro630Client/go_home")
        with self.assertRaises(ValueError):
            verify.configured_clients(dict(self.receipts, configured_client=items))

    def test_changed_telegram_response(self):
        items = deepcopy(self.receipts["configured_client"])
        next(r for r in items.values() if r["outcome"] == "match")["response"] = "0" * 64
        with self.assertRaises(ValueError):
            verify.configured_clients(dict(self.receipts, configured_client=items))

    def test_send_outside_limits(self):
        info = verify.load(ROOT / "factory.json")
        info["restricted"]["messages"] = 1
        with self.assertRaises(ValueError):
            verify.verify_constructor(self.receipts, info)

    def test_no_site_checks(self):
        with self.assertRaises(ValueError):
            verify.configured_clients(dict(self.receipts, client_controls={}))

    def test_wrong_enum(self):
        data = deepcopy(self.receipts["enums"])
        data["Phoenix/jog_stop"]["invalid"].clear()
        with self.assertRaises(ValueError):
            verify.enum_checks(dict(self.receipts, enums=data))

    def test_unobserved_body(self):
        name, r = next((k, r) for k, r in self.receipts["methods"]["hello_robot"].items() if "fixture" in r)
        with self.assertRaises(ValueError):
            verify.verify_receipt(
                "hello_robot",
                name,
                dict(r, fixture=dict(r["fixture"], events=[], result=False, state_changed=False)),
            )

    def test_mismatched_rejection(self):
        name, r = next((k, r) for k, r in self.receipts["methods"]["elephant"].items() if "rejection" in r)
        with self.assertRaises(ValueError):
            verify.verify_receipt(
                "elephant", name, dict(r, rejection=dict(r["rejection"], type="ValueError"))
            )

    def test_wrong_arity(self):
        data = self.receipts["arity"].copy()
        name = next(iter(data))
        data[name] = dict(data[name], accepted=data[name]["accepted"] + 1)
        with self.assertRaises(ValueError):
            verify.arity_checks(data, set(self.receipts["dispatch"]))

    def test_inflated_arity_benchmark(self):
        data = verify.load(ROOT / "arity-timing.json")
        if not data:
            data = [dict(group="atom", cpu=0, calls=5172, pairs=[[1, 1]] * 8, ratio=1)]
        data[0]["ratio"] += 1
        with self.assertRaises(ValueError):
            verify.arity_timing(data)

    def bad_memory(self, data):
        with self.assertRaises(ValueError):
            verify.verify_memory(
                data, self.hosts, verify.load(ROOT / "inputs.json")["runtime"]["run_ros_memory_types.py"]
            )

    def test_missing_worker(self):
        data = verify.load(ROOT / "memory.json.gz")
        data["i686-software"]["cases"].pop()
        self.bad_memory(data)

    def test_renamed_memory(self):
        data = verify.load(ROOT / "memory.json.gz")
        data["arm-software"]["cases"][0]["memories"][0]["width"] = 64
        self.bad_memory(data)

    def test_missing_mte_capability(self):
        data = verify.load(ROOT / "memory.json.gz")
        data["aarch64-arm-mte"]["emulator"]["hwcap2"] = "0x0"
        self.bad_memory(data)

    def test_lost_atomic_fault(self):
        data = verify.load(ROOT / "memory.json.gz")
        row = next(case for case in data["aarch64-arm-mte"]["cases"] if case["fault"] == "tag")
        row["status"] = 0
        self.bad_memory(data)

    def bad_profile(self, generic, profiles):
        with self.assertRaises(ValueError):
            verify.verify_profiles(
                generic, profiles, verify.load(ROOT / "inputs.json"), {r["language"] for r in self.languages}
            )

    def test_granted_instead_of_denied(self):
        generic = verify.load(ROOT / "generic.json")
        first = generic["rows"][0]["runs"]["aot"]
        first[1] = first[0]
        self.bad_profile(generic, verify.load(ROOT / "profiles.json.gz"))

    def test_ignored_profile(self):
        profiles = verify.load(ROOT / "profiles.json.gz")
        profiles["rows"][0]["values"]["int"]["version"] += 1
        self.bad_profile(verify.load(ROOT / "generic.json"), profiles)

    def test_no_whole_module(self):
        profiles = verify.load(ROOT / "profiles.json.gz")
        profiles["controls"].pop()
        self.bad_profile(verify.load(ROOT / "generic.json"), profiles)

    def test_missing_retry(self):
        data = verify.load(ROOT / "resume.json")
        data["recovered"].pop()
        with self.assertRaises(ValueError):
            verify.verify_resume(data, verify.load(ROOT / "memory.json.gz"))

    def test_relabelled_generic_model(self):
        data = verify.load(ROOT / "simulation.json.gz")
        row = next(r for r in data["trajectories"] if r["profile"] == "tesla-optimus-site-full")
        row["vendor_model"] = True
        with self.assertRaises(ValueError):
            verify.verify_simulation(data)

    def test_altered_trajectory(self):
        data = verify.load(ROOT / "simulation.json.gz")
        data["trajectories"][0]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            verify.verify_simulation(data)

    def test_changed_digit(self):
        data = verify.load(ROOT / "simulation.json.gz")
        data["digit"].pop("digit_full.packet")
        with self.assertRaises(ValueError):
            verify.verify_simulation(data)

    def test_inflated_simulation_speed(self):
        data = verify.load(ROOT / "simulation.json.gz")
        data["timing"][0]["ratio"] *= 0.5
        with self.assertRaises(ValueError):
            verify.verify_simulation(data)

    def test_inflated_motion_speed(self):
        data = verify.load(ROOT / "simulation.json.gz")
        data["motion"][-1]["speedup"] += 1
        with self.assertRaises(ValueError):
            verify.verify_simulation(data)

    def test_missing_trajectory_sample(self):
        data = verify.load(ROOT / "simulation.json.gz")
        data["timing"][-1]["runs_ns"]["step_sdk"].pop()
        with self.assertRaises(ValueError):
            verify.verify_simulation(data)

    def test_unavailable_comparator(self):
        data = verify.load(ROOT / "memory-benchmark.json.gz")
        case = next(
            row for row in next(iter(data["groups"].values()))["main"] if row["case"] == "kernel0-64-adm16"
        )
        case["median_ns"]["wasmtime"] = 1
        with self.assertRaises(ValueError):
            verify.verify_kernels(data, self.pins["vm"]["x86_64"])

    def test_missing_rmw_sample(self):
        data = verify.load(ROOT / "memory-benchmark.json.gz")
        next(iter(data["groups"].values()))["repeat"][0]["ns"]["vm"].pop()
        with self.assertRaises(ValueError):
            verify.verify_kernels(data, self.pins["vm"]["x86_64"])

    def test_reversed_paired_sample(self):
        data = verify.load(ROOT / "paired.json.gz")
        data[0]["ratio"] += 1
        with self.assertRaises(ValueError):
            verify.verify_paired(data, verify.load(ROOT / "simulation.json.gz"))

    def test_changed_replay(self):
        original = verify.load(ROOT / "memory.json.gz")
        replayed = {
            target: dict(report, cases=[dict(c, reused=True) for c in report["cases"]])
            for target, report in original.items()
        }
        original = {
            target: dict(report, cases=[dict(c, reused=False) for c in report["cases"]])
            for target, report in original.items()
        }
        verify.verify_replay(original, replayed)
        replayed["armhf-software"]["cases"][-1]["status"] = 0
        with self.assertRaises(ValueError):
            verify.verify_replay(original, replayed)

    def test_workspace_guest_changed_on_arm(self):
        data = verify.load(ROOT / "state-workspaces.json")
        row = next(r for r in data["rows"] if r["backend"] == "arm-mte")
        row["wasm"] = "f" * 64
        with self.assertRaises(ValueError):
            verify.verify_workspaces(data, verify.load(ROOT / "inputs.json"), self.hosts)

    def bad_layers(self, change):
        samples = verify.load(ROOT / "vendor-runs.json.gz")
        change(samples[1])
        with self.assertRaises(ValueError):
            verify.layer_tables(samples, self.rows)

    def test_no_missing_kinova_method(self):
        self.bad_layers(lambda trial: trial["kinova"].pop("usbcommand.GetAPIVersion"))

    def test_no_fake_success_code(self):
        def change(trial):
            pair = next(v for v in trial["kinova"].values() if v.get("native", {}).get("code") == 2101)
            pair["native"]["code"] = pair["wrapped"]["code"] = 1

        self.bad_layers(change)

    def test_no_changed_library(self):
        self.bad_layers(lambda trial: trial["objects"].pop("usbcomm.so"))

    def test_no_missing_switch(self):
        self.bad_layers(lambda trial: trial["layer-checks"]["rotation"].pop())

    def test_no_dispatch_after_deadline(self):
        self.bad_layers(lambda trial: trial["layer-checks"]["expiry"].update({"native-before": ["ok", 1]}))

    def test_no_alias_upgrade(self):
        self.bad_layers(lambda trial: trial["doosan"]["c/_MultiJog"].update(target="_MultiJog"))

    def test_no_changed_request(self):
        self.bad_layers(
            lambda trial: trial["doosan"]["c/_get_robot_state"]["wrapped"].update(request="a" * 64)
        )

    def test_no_discarded_variable_output(self):
        self.bad_layers(lambda trial: trial["kinova"]["usbcomm.SendPacket"]["native"].update(size=0))

    def test_no_driver_replay(self):
        data = verify.load(ROOT / "driver-bench.json")
        with self.assertRaises(ValueError):
            verify.verify_driver_bench([data[0], data[0]])

    def test_no_invented_speedup(self):
        data = verify.load(ROOT / "driver-bench.json")
        data[0][0]["results"]["c/_movej"]["speedup"] += 0.1
        with self.assertRaises(ValueError):
            verify.verify_driver_bench(data)

    def test_removed_vendor_run(self):
        with self.assertRaises(ValueError):
            verify.layer_tables(verify.load(ROOT / "vendor-runs.json.gz")[:1], self.rows)

    def test_no_invented_packet_status(self):
        self.bad_layers(lambda trial: trial["kinova"][verify.PACKET_LIST]["native"].update(code=-12345))

    def test_stretch_wrong_monitor(self):
        data = deepcopy(self.receipts)
        data["methods"]["hello_robot"]["RobotMonitor.monitor_voltage"]["transition"]["history"][
            "monitor_voltage"
        ] = 9.0
        with self.assertRaises(ValueError):
            verify.inventory(self.baseline, data)

    @staticmethod
    def timeout_sample():
        h = "a" * 64
        original = dict(
            vm=h,
            rows=[
                dict(platform="agilex", language="go", guest=h, engines=["int"], passed=False, lossless=True)
            ],
        )
        return original, {"agilex": dict(guest=h, vm=h, failure=h, command=h, exit_code=0, elapsed_ns=1)}

    def test_failed_go_retry(self):
        original, logs = self.timeout_sample()
        logs["agilex"]["exit_code"] = 1
        with self.assertRaises(ValueError):
            verify.retry_fields(original, logs)

    def test_no_switched_go_guest(self):
        original, logs = self.timeout_sample()
        logs["agilex"]["guest"] = "b" * 64
        with self.assertRaises(ValueError):
            verify.retry_fields(original, logs)

    def test_go_interpreter_required(self):
        original, logs = self.timeout_sample()
        original["rows"][0]["engines"] = []
        with self.assertRaises(ValueError):
            verify.retry_fields(original, logs)

    def test_no_false_reexecution(self):
        original = verify.load(ROOT / "memory.json.gz")
        replay = deepcopy(original)
        for case in replay["i686-software"]["cases"]:
            case["reused"] = True
        with self.assertRaises(ValueError):
            verify.verify_selected(original, replay)

    def test_no_wrong_fault_class(self):
        path = ROOT / "state-limits.json.gz"
        if path.is_file():
            trial = verify.load(path)
            next(r for r in trial["rows"] if r["status"] == 122)["status"] = 121
        else:
            self.skipTest("no secondary VM dataset")
        with self.assertRaises(ValueError):
            verify.verify_limits(trial)

    def test_swapped_limit_guest(self):
        path = ROOT / "state-limits.json.gz"
        if path.is_file():
            trial = verify.load(path)
            trial["rows"][-1]["sha256"] = "1" * 64
        else:
            self.skipTest("no secondary VM dataset")
        with self.assertRaises(ValueError):
            verify.verify_limits(trial)

    def test_position_replaced_by_keyword_output(self):
        records = deepcopy(self.receipts["methods"]["hello_robot"])
        records["StepperBase.pack_trigger"]["packet_cases"]["positional"]["capture"] = ["s"]
        with self.assertRaises(ValueError):
            verify.stretch_cases(records)

    def test_missing_load_test_corruption(self):
        records = deepcopy(self.receipts["methods"]["hello_robot"])
        del records["StepperBase.rpc_load_test_reply"]["packet_cases"]["corrupt"]
        with self.assertRaises(ValueError):
            verify.stretch_cases(records)

    def test_swapped_status(self):
        records = deepcopy(self.receipts["methods"]["hello_robot"])
        cases = records["Pimu_Protocol_P5.unpack_status"]["status_cases"]
        cases["keyword"] = cases["positional"]
        with self.assertRaises(ValueError):
            verify.stretch_cases(records)

    def test_missing_thread_barrier(self):
        records = deepcopy(self.receipts["methods"]["hello_robot"])
        records["Robot.wait_command"]["component_cases"][1]["parallel"] = False
        with self.assertRaises(ValueError):
            verify.stretch_cases(records)

    def test_wrong_fit_error(self):
        records = deepcopy(self.receipts["methods"]["hello_robot"])
        records["MobileBaseImuCalibrator.calculate_error"]["array_cases"][1]["expected"][0] = 0.0
        with self.assertRaises(ValueError):
            verify.stretch_cases(records)

    def test_deadline_after_member(self):
        run = verify.load(ROOT / "stretch-perf.json")
        run["checks"]["deadlines"]["member"].append("call")
        with self.assertRaises(ValueError):
            verify.stretch_timing(run)

    def test_lost_worker_sequence(self):
        run = verify.load(ROOT / "stretch-perf.json")
        run["checks"]["sequence"] = [2, 3]
        with self.assertRaises(ValueError):
            verify.stretch_timing(run)

    def test_wrong_baseline(self):
        run = verify.load(ROOT / "stretch-perf.json")
        run["checks"]["before"]["native.py"] = "0" * 64
        with self.assertRaises(ValueError):
            verify.stretch_timing(run)

    def test_ratios_recomputed(self):
        run = verify.load(ROOT / "stretch-perf.json")
        if not run["timings"]:
            self.skipTest("no pinned timing")
        row = next(iter(run["timings"].values()))
        row["bytes4096"]["speedup"] *= 2
        with self.assertRaises(ValueError):
            verify.stretch_timing(run)

    def release(self, kind):
        if not (ROOT / "state-limits.json.gz").is_file():
            self.skipTest("no secondary VM dataset")
        limits = verify.load(ROOT / "state-limits.json.gz")
        data = verify.load(ROOT / ("release-" + kind + ".json.gz"))
        source = verify.load(ROOT / "inputs.json")["runtime"]["run_ros_memory_types.py"]
        return data, limits, source

    def test_release_vm_substitution(self):
        data, limits, source = self.release("memory")
        data["i686-software"]["runtime"] = self.hosts["i686"]["vm"]
        with self.assertRaises(ValueError):
            verify.verify_release_memory(data, self.hosts, source, limits)

    def test_release_replay(self):
        data, limits, source = self.release("memory")
        data["aarch64-arm-mte"]["cases"][0]["reused"] = True
        with self.assertRaises(ValueError):
            verify.verify_release_memory(data, self.hosts, source, limits)

    def test_release_lookup_substitution(self):
        data, limits, _ = self.release("hosts")
        data["armhf"]["lookups"][0]["vm"] = self.hosts["armhf"]["vm"]
        with self.assertRaises(ValueError):
            verify.verify_release_hosts(data, self.hosts, self.pins, limits)

    def test_release_carrier_substitution(self):
        data, limits, _ = self.release("hosts")
        data["arm"]["runs"][0]["wasm"] = "1" * 64
        with self.assertRaises(ValueError):
            verify.verify_release_hosts(data, self.hosts, self.pins, limits)

    def test_elephant_lost_state(self):
        data = deepcopy(self.receipts["methods"]["elephant"])
        case = data["MyBuddyEmoticon/pause"]["state_cases"][0]
        case["after"] = case["prior"]
        with self.assertRaises(ValueError):
            verify.elephant_states(data)

    def test_elephant_repeated_version(self):
        data = deepcopy(self.receipts["methods"]["elephant"])
        cases = data["Exoskeleton/get_atom_version"]["state_cases"]
        cases[1] = cases[0]
        with self.assertRaises(ValueError):
            verify.elephant_states(data)

    def test_elephant_dropped_flush(self):
        data = deepcopy(self.receipts["methods"]["elephant"])
        case = data["ChassisControl/set_color"]["state_cases"][1]
        case["events"] = ["serial"]
        with self.assertRaises(ValueError):
            verify.elephant_states(data)

    def performance_change(self, group, change):
        if not (ROOT / "memory-comparison.json.gz").is_file():
            self.skipTest("no release benchmarks")
        data = verify.load(ROOT / "memory-comparison.json.gz")
        row = next(iter(data[group].values()))["rows"][0]
        change(row)
        with self.assertRaises(ValueError):
            verify.verify_comparisons(
                data,
                verify.load(ROOT / "memory-benchmark.json.gz"),
                verify.load(ROOT / "release-benchmark.json.gz"),
            )

    def test_missing_wire_recheck(self):
        if not (ROOT / "memory-comparison.json.gz").is_file():
            self.skipTest("no release benchmarks")
        data = verify.load(ROOT / "memory-comparison.json.gz")
        group = next(iter(data["groups"].values()))
        if group["followup"]:
            group["followup"].pop()
        else:
            group["followup"].append(group["rows"][0])
        with self.assertRaises(ValueError):
            verify.verify_comparisons(
                data,
                verify.load(ROOT / "memory-benchmark.json.gz"),
                verify.load(ROOT / "release-benchmark.json.gz"),
            )

    def test_wire_substituted_guest(self):
        self.performance_change("groups", lambda row: row.update(wasm="0" * 64))

    def test_wire_truncated_sample(self):
        self.performance_change("groups", lambda row: row["ns"]["before"].pop())

    def test_recheck_change_clock(self):
        self.performance_change("recheck", lambda row: row.update(clock="thread"))

    def test_recheck_false_median(self):
        self.performance_change("recheck", lambda row: row["median_ns"].update(vm=0))


if __name__ == "__main__":
    unittest.main()
