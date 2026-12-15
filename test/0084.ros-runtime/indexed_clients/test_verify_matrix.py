"""Negative controls for matrix accounting, using only private temporary fixtures."""

from pathlib import Path
import json
import tempfile
import unittest
from verify_hosts import guest_receipt

from verify_matrix import LANGUAGES, exact, generic, sha, verify_gate, verify_output


class ReconciliationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        verify_gate()
        verify_output(Path.cwd())

    def test_missing(self):
        with self.assertRaises(ValueError):
            exact(["go"], ["go", "ada"], "missing")

    def test_duplicate_with_all_distinct_keys_present(self):
        with self.assertRaises(ValueError):
            exact(["go", "go", "ada"], ["go", "ada"], "duplicate")

    def test_wrong_platform(self):
        with self.assertRaises(ValueError):
            exact([("go", "abb")], [("go", "unitree")], "platform")

    def test_guest_missing_and_duplicate(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            log = Path(tmp) / "guest"
            for data in ("PASS k 0", "PASS k 0\nPASS k 0\nMATRIX_DONE 2 0", "PASS k 0\nMATRIX_DONE 2 0"):
                log.write_text("LINUX aarch64 test\n" + data + "\n")
                with self.assertRaises(ValueError):
                    guest_receipt(log)

    def test_timeout_requires_verified_replay(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            log = Path(tmp) / "guest"

            def fail(status):
                log.write_text(f"LINUX aarch64 test\nFAIL go-example-aot {status} 0 \nMATRIX_DONE 0 1\n")

            fail(14)
            with self.assertRaises(ValueError):
                guest_receipt(log)
            self.assertEqual(guest_receipt(log, lambda key: 0), {"go-example-aot": 0})
            for status in (1, 11, 121, 122):
                fail(status)
                with self.assertRaises(ValueError):
                    guest_receipt(log, lambda key: 0)

    def test_reject_inconsistent_partial_failure(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            log = Path(tmp) / "guest"
            log.write_text("LINUX aarch64 test\nFAIL go-example-aot 14 0 \nMATRIX_DONE 0 0\n")
            with self.assertRaises(ValueError):
                guest_receipt(log, lambda key: 0)

    def test_generic_rejects_partial_or_mismatched_receipts(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as d:
            folder = Path(d) / "generic"
            folder.mkdir()
            rows = []
            for lang in LANGUAGES:
                direct = lang in ("c", "c++", "rust", "go", "wat", "zig", "as", "objc", "objcpp")
                guest = folder / lang / "abi.wasm" if direct else folder / "relay.wasm"
                guest.parent.mkdir(exist_ok=True)
                guest.write_bytes(b"negative control")
                outcomes = ["success", "guest rejected"] if direct else [2, 13]
                rows.append(
                    dict(
                        language=lang,
                        route="wasm" if direct else "carrier",
                        guest=sha(guest),
                        runs=dict(int=outcomes, aot=outcomes),
                    )
                )
            receipt = folder / "results.json"

            def store():
                receipt.write_text(json.dumps(dict(vm="control", rows=rows)))

            store()
            self.assertEqual(set(generic(folder.parent, "control")), set(LANGUAGES))
            with self.assertRaises(ValueError):
                generic(folder.parent, "other VM")
            rows[0]["runs"].pop("aot")
            store()
            with self.assertRaises(ValueError):
                generic(folder.parent, "control")
            rows[0]["runs"]["aot"] = ["success", "success"]
            store()
            with self.assertRaises(ValueError):
                generic(folder.parent, "control")
            rows[0]["runs"]["aot"] = rows[0]["runs"]["int"]
            store()
            (folder / "relay.wasm").write_bytes(b"stale")
            with self.assertRaises(ValueError):
                generic(folder.parent, "control")


if __name__ == "__main__":
    unittest.main()
