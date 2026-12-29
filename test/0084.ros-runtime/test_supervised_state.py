"""Regression controls for offline deployment evidence. No deployment is issued."""
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from replay_ros_indexed_sdk import combined_state_plan
from robot_state_site_fixtures import PROFILES, RobotState, packets_for, stream_bytes
from run_ros_indexed_sdk import state_sources
from run_scene_vm import verify_gate
from verify_supervised_state import check_read_grants, decode, receipt, verify_timings


class SupervisedEvidence(unittest.TestCase):
    def setUp(self):
        shared = dict(schema="wros-deploy/2", approval_sha256="a"*64, started_unix_ms=10, updated_unix_ms=12)
        self.review = dict(**shared, stage="approval", status="PREVIEW", attempt_id="b"*32)
        self.result = dict(**shared, stage="complete", status="PASS", attempt_id="c"*32, deployment_id="cell",
                           supervised=True, deployer_attestation_enforced=True, require_signed=True,
                           runtime_elf_verified=True, dev_shm_present=False, run_shm_present=False,
                           security_warnings=[], runtime_sha256="1"*64, manifest_sha256="2"*64,
                           cgroup=dict(memory_max=1 << 30, memory_swap_max=0), max_risk_threshold=6,
                           observations_verified=1, driver_elfs_verified=1,
                           vms=[dict(id="body", engine="aot", exit_code=0, wasm_sha256="3"*64, seccomp_enforced=True,
                                     unassessed_count=0, permissions_count=7, max_effective_risk=6)],
                           drivers=[dict(id="source", vm="body", sha256="4"*64, observation_delivered=True,
                                         grant="driver/joint-state/agility-digit-site-full@1.0.0:read:/state")])
        self.expected = dict(engine="aot", approval="a"*64, runtime="1"*64, xml="2"*64, module="3"*64, driver="4"*64)

    def test_signed_isolated_driver(self):
        self.assertEqual(receipt(self.review, self.result, **self.expected), 2)
        for key in ("runtime", "xml", "module", "driver", "approval", "engine", "site"):
            changed = dict(self.expected)
            changed[key] = {"site": "atlas", "engine": "int"}.get(key, "5"*64)
            with self.subTest(key=key), self.assertRaises(ValueError):
                receipt(self.review, self.result, **changed)

    def test_incomplete_receipts(self):
        for key, value in (("attempt_id", self.review["attempt_id"]), ("stage", "verification"),
                           ("status", "STARTED"), ("updated_unix_ms", 2), ("runtime_elf_verified", False),
                           ("require_signed", False), ("deployer_attestation_enforced", False),
                           ("supervised", False), ("driver_elfs_verified", 0), ("observations_verified", True),
                           ("observations_verified", 0), ("security_warnings", ["warning"]), ("drivers", []),
                           ("max_risk_threshold", 10), ("cgroup", dict(memory_max=1 << 30, memory_swap_max=1))):
            with self.subTest(key=key), self.assertRaises(ValueError):
                receipt(self.review, dict(self.result, **{key: value}), **self.expected)

    def test_driver_receipt_requires_the_right_source(self):
        for item, key, value in (("vms", "exit_code", False), ("vms", "exit_code", 121),
                                 ("vms", "seccomp_enforced", False), ("vms", "permissions_count", 8),
                                 ("drivers", "observation_delivered", False), ("drivers", "grant", "driver/other"),
                                 ("drivers", "vm", "foreign")):
            altered = deepcopy(self.result)
            altered[item][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                receipt(self.review, altered, **self.expected)

    def test_trace_requires_persisted_attempts_and_ordered_reads(self):
        a, b = "1" * 32, "2" * 32
        rows = [dict(fixture="digit-wasm32", mode="aot", preview=dict(attempt_id=a),
                     receipt=dict(attempt_id=b))]

        def stage(key, name, status=None):
            stem = "TRACE INFO deployment "
            if status:
                return f"{stem}commit {key} {name} {status} elapsed_us=1 persisted=true"
            return f"{stem}phase {key} {name} elapsed_us=2"

        def begin(key):
            return [stage(key, "arguments", "STARTED"), f"TRACE INFO deployment attempt {key}",
                    stage(key, "arguments"), stage(key, "preflight")]

        cmd = "MEASURE /cell/partners/digit-wasm32 aot "
        lines = [*begin(a), stage(a, "approval", "PREVIEW"),
                 cmd + "preview begin_ns=1000 wall_ns=9000 user_us=2 sys_us=2",
                 "WINDOW first_ns=30000 last_ns=31000", *begin(b), stage(b, "approval"),
                 stage(b, "verification"), stage(b, "permissions"), stage(b, "activation"),
                 stage(b, "supervision", "STARTED"), stage(b, "supervision"), stage(b, "complete", "PASS"),
                 cmd + "deploy begin_ns=11000 wall_ns=21000 user_us=21 sys_us=4"]
        verify_timings(lines, rows)
        data = rows[0]["timing"]["deploy"]
        self.assertEqual(data["read_ns"], 1000)
        self.assertEqual(data["unassigned_ns"], 6000)
        self.assertEqual(data["before_read_ns"] + data["read_ns"] + data["after_read_ns"], data["wall_ns"])
        for index, value, changed in ((0, "true", "false"), (0, a, b), (-1, "21000", "1"),
                                      (-1, "11000", "9000"), (-1, "aot", "int"),
                                      (6, "31000", "1"), (6, "31000", "32001"),
                                      (5, "digit", "atlas"), (-2, "PASS", "FAIL")):
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                bad = lines[:]
                bad[index] = bad[index].replace(value, changed)
                verify_timings(bad, rows)
        for bad in (lines[1:], lines + lines[-1:], lines[:6] + lines[7:]):
            with self.assertRaises(ValueError):
                verify_timings(bad, rows)


    def test_review_identity_not_just_count(self):
        route = RobotState(PROFILES["digit"]).route["key"]
        review = ET.Element("recommendations")
        for name in ("capability.open", "driver.connect", "driver.submit", "driver.result", "driver.disconnect",
                     "robot_state.codec"):
            ET.SubElement(review, "interface", name=name, expose="allow")
        ET.SubElement(review, "driver-resource", alias="joint-state", operation=route, access="allow")
        check_read_grants(review, route)
        for position, attribute, value in [(0, "name", "driver.connect"), (2, "name", "driver.unreviewed"),
                                           (1, "expose", "deny"), (6, "alias", "other"), (6, "access", "deny"),
                                           (6, "operation", RobotState(PROFILES["atlas"]).route["key"])]:
            with self.subTest(attribute=attribute, value=value), self.assertRaises(ValueError):
                changed = deepcopy(review)
                changed[position].set(attribute, value)
                check_read_grants(changed, route)
        with self.assertRaises(ValueError):
            ET.SubElement(review[2], "interface", name="unknown")
            check_read_grants(review, route)

    def test_duplicate_keys(self):
        with self.assertRaises(ValueError):
            decode('{"vms":[{"exit_code":121,"exit_code":0}]}')

    def test_synthetic_samples(self):
        for site in ("optimus", "atlas", "stretch"):
            api = RobotState(PROFILES[site])
            samples = packets_for(site, api, None)
            self.assertEqual(len(samples), 33)
            self.assertEqual(len(set(samples)), 33)
            self.assertEqual(api.decode(samples[0]).frame_id, "synthetic")
            self.assertEqual(stream_bytes(api, samples)[:32].hex(), api.route["sha256"])

    def test_wide_operands(self):
        fixtures = state_sources("wide-boundaries")
        self.assertEqual(set(fixtures), {f"state-wide-{op}" for op in ("source", "destination", "length", "empty", "wrap")})
        self.assertEqual({spec[1:] for spec in fixtures.values()}, {(121, 64)})

    def test_grouped_replay_rejects_duplicate_files_and_keys(self):
        first = ("bulk-boundaries", Path("a"))
        other = ("wide-boundaries", Path("b"))
        batch = ({"one": "file1"}, [("key1", [], {})])
        for second in [({"one": "other"}, [("key2", [], {})]), ({"two": "file2"}, [("key1", [], {})])]:
            with patch("replay_ros_indexed_sdk.state_plan", side_effect=[batch, second]), self.assertRaises(ValueError):
                combined_state_plan("arm", [first, other])
        with patch("replay_ros_indexed_sdk.state_plan", return_value=batch), self.assertRaises(ValueError):
            combined_state_plan("arm", [first, first])
        for invalid in ([], [("unknown", Path("a"))]):
            with self.assertRaises(ValueError):
                combined_state_plan("arm", invalid)


if __name__ == "__main__":
    verify_gate()
    unittest.main()

