import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from storage_readback import BLOCK, compare, difference, sha


class StorageTests(unittest.TestCase):
    def test_identical_views_still_require_the_pin(self):
        with TemporaryDirectory() as folder:
            source = Path(folder)/"closed"
            archive = Path(folder)/"evidence"
            source.write_bytes(b"replacement")
            with self.assertRaisesRegex(ValueError, "independent SHA-256 mismatch"):
                compare(source, archive, expected_sha256=sha(b"original"))
            incident = json.loads((archive/"first-read.json").read_bytes())
            self.assertEqual(incident["sha256"], sha(b"replacement"))
            self.assertFalse((archive/"direct.block").exists())
            with self.assertRaisesRegex(ValueError, "previous readback"):
                compare(source, archive, expected_sha256=sha(b"replacement"))

    def test_digest_and_empty_files(self):
        with TemporaryDirectory() as folder:
            source = Path(folder)/"empty"
            source.touch()
            self.assertEqual(compare(source, expected_sha256=sha(b""))["sha256"], sha(b""))
            for wrong in ("", "A"*64, "0"*63, sha(b"")+"\n"):
                with self.assertRaisesRegex(ValueError, "lowercase SHA-256"):
                    compare(source, expected_sha256=wrong)

    def test_sealed_image_and_first_difference(self):
        with TemporaryDirectory() as folder:
            source = Path(folder)/"sample"
            source.write_bytes(b"x" * BLOCK + b"xyz")
            archive = Path(folder)/"evidence"
            self.assertEqual(compare(source, archive)["sha256"], sha(source.read_bytes()))
            self.assertFalse(archive.exists())
            read = os.pread
            def alternate(fd, n, offset):
                return b"xAz" if offset == BLOCK else read(fd, n, offset)
            with patch.object(os, "pread", side_effect=alternate), self.assertRaisesRegex(ValueError, str(BLOCK+1)):
                compare(source, archive)
            self.assertEqual((archive/"buffered.block").read_bytes(), b"xAz")
            self.assertEqual((archive/"direct.block").read_bytes(), b"xyz")
            self.assertEqual((archive/"direct.block").stat().st_mode & 0o777, 0o600)
            report = json.loads((archive/"first-read.json").read_bytes())
            self.assertEqual(report["changes"][0]["offset"], BLOCK + 1)
            with self.assertRaisesRegex(ValueError, "previous readback incident"):
                compare(source, archive)
            self.assertEqual(compare(source)["sha256"], sha(source.read_bytes()))


    def test_same_line_preserves_byte_and_bit_counts(self):
        cached, direct = bytearray(4096), bytearray(4096)
        cached[224], cached[252] = 0x87, 0x0b
        direct[224], direct[252] = 0x8f, 0x0f
        row = difference(131461*4096, cached, direct)
        self.assertEqual([c["offset"] for c in row["changes"]], [538464480, 538464508])
        self.assertEqual([c["xor"] for c in row["changes"]], [8, 4])
        self.assertEqual((row["unequal_bytes"], row["changed_bits_in_common_range"]), (2, 2))


if __name__ == "__main__":
    unittest.main()
