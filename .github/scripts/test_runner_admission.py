"""Exercise the same isolated entry point and output files used by Actions."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("runner_admission.py")
X86 = {"ROS_X86_64_ADMISSION": "/reviewed/private-runner.json", "ROS_X86_64_LLVM23_PREFIX": "/reviewed/llvm 23"}
ARM = {"ROS_AARCH64_ADMISSION": "/arm/private-runner.json", "ROS_AARCH64_LLVM23_PREFIX": "/arm/llvm"}


class Selection(unittest.TestCase):
    def invoke(self, mode, settings, status):
        with tempfile.TemporaryDirectory() as root:
            output, summary = Path(root, "outputs"), Path(root, "summary")
            env = {**settings, "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary),
                   "TMPDIR": root, "LANG": "C.UTF-8"}
            result = subprocess.run([sys.executable, "-I", "-B", SCRIPT, mode], env=env,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, status, result.stderr)
            if status:
                self.assertFalse(output.exists())
                self.assertIn("::error", result.stderr)
                text = summary.read_text()
                self.assertIn("BLOCKED", text)
                self.assertNotIn("private-runner", result.stderr + text)
                return text
            self.assertFalse(summary.exists())
            if mode in ("distro", "upstream"):
                self.assertFalse(output.exists())
                return
            value = output.read_text()
            self.assertTrue(value.startswith("matrix="))
            self.assertNotIn("/reviewed", value)
            self.assertNotIn("/arm/", value)
            return json.loads(value.split("=", 1)[1])["include"]

    def test_required_settings_are_reported_together(self):
        message = self.invoke("full", {}, 1)
        for key in {**X86, **ARM}:
            self.assertIn(key, message)

    def test_missing_arm_cannot_silently_produce_a_primary_matrix(self):
        message = self.invoke("full", X86, 1)
        self.assertIn("ros-aarch64-cgroup64", message)
        self.assertNotIn("ros-x86_64-cgroup64", message)

    def test_real_jobs_receive_keys_and_architecture(self):
        self.assertEqual([row["machine"] for row in self.invoke("primary", X86, 0)], ["x86_64"])
        rows = self.invoke("full", {**X86, **ARM}, 0)
        self.assertEqual([row["machine"] for row in rows], ["x86_64", "aarch64"])
        for row, expected in zip(rows, (X86, ARM)):
            self.assertEqual({row["admission"], row["llvm"]}, set(expected))
            self.assertEqual(row["label"], "ros-" + row["machine"] + "-cgroup64")

    def test_unsafe_settings_do_not_emit_values(self):
        for bad in (" ", "/", "relative", "//private-runner", "/a/../private-runner", "/private-runner\n::error"):
            with self.subTest(bad=bad):
                self.invoke("primary", {**X86, "ROS_X86_64_ADMISSION": bad}, 1)

    def test_distro_validates_its_own_inputs(self):
        settings = {"ROS_X86_64_ADMISSION": X86["ROS_X86_64_ADMISSION"]}
        self.assertIn("PROFILE_LIST", self.invoke("distro", settings, 1))
        self.invoke("distro", dict(settings, PROFILE_LIST="/reviewed/profiles.json"), 0)

    def test_upstream_checks_both_inputs_before_queueing(self):
        self.invoke("upstream", X86, 0)
        self.assertIn("ROS_X86_64_LLVM23_PREFIX", self.invoke("upstream", dict(X86, ROS_X86_64_LLVM23_PREFIX=""), 1))


if __name__ == "__main__":
    unittest.main()
