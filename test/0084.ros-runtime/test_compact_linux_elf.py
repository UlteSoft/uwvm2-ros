"""Packaging controls for unsigned deployment files, using a disposable ELF."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "runtime"))
import compact_linux_elf as package
sys.path.pop(0)


@unittest.skipUnless(sys.platform == "linux" and shutil.which("cc") and shutil.which("objcopy"),
                     "needs Linux ELF tools")
class CompactElf(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tool = Path(shutil.which("objcopy"))
        self.image = self.root / "source"
        subprocess.run(["cc", "-g", "-x", "c", "-", "-o", self.image],
                       input=b"int main(void) { return 0; }\n", check=True)
        self.digest = package.sha(self.image)
        self.output = self.root / "output"

    def test_unchanged_loader_and_fresh_output(self):
        receipt = package.compact(self.image, self.digest, self.tool, self.output)
        artifact = self.output / "compact.elf"
        self.assertEqual(receipt["artifact"]["sha256"], package.sha(artifact))
        self.assertEqual(self.digest, package.sha(self.image))
        self.assertLess(artifact.stat().st_size, self.image.stat().st_size)
        self.assertEqual(package.fingerprint(self.image), package.fingerprint(artifact))
        subprocess.run([artifact], check=True)
        with self.assertRaises(FileExistsError):
            package.compact(self.image, self.digest, self.tool, self.output)

    def test_reject_wrong_input(self):
        with self.assertRaises(ValueError):
            package.compact(self.image, "0" * 64, self.tool, self.output)
        self.assertFalse((self.output / "compact-receipt.json").exists())

    def test_reject_signed_input(self):
        with self.image.open("ab") as stream:
            stream.write(package.LINUX_SIGNATURE)
        with self.assertRaisesRegex(ValueError, "before signing"):
            package.compact(self.image, package.sha(self.image), self.tool, self.output)

    def test_no_publication_on_changed_entry_point(self):
        real_run = subprocess.run

        def changed(command, **kw):
            real_run(command, **kw)
            with command[-1].open("r+b") as stream:
                stream.seek(24)  # ELF32 and ELF64 e_entry.
                byte = stream.read(1)[0]
                stream.seek(24)
                stream.write(bytes([byte ^ 1]))

        with patch.object(package.subprocess, "run", changed), self.assertRaisesRegex(ValueError, "loader-visible"):
            package.compact(self.image, self.digest, self.tool, self.output)
        self.assertFalse((self.output / "compact.elf").exists())
        self.assertFalse((self.output / "compact-receipt.json").exists())
