"""Negative controls for the offline indexed SDK audit, without an emulator."""
from pathlib import Path
import tempfile
import unittest

from replay_ros_indexed_sdk import check_memories, check_vm
from replay_robot_state_profiles import profile_layout
from robot_state_arm_matrix import SERIAL_TCG_HEADER, guest_lines
from run_ros_indexed_sdk import tag_fault
from run_ros_memory_types import Memory
from run_scene_memtag import uleb
from run_scene_vm import verify_gate


def section(number, payload):
    return bytes((number,)) + uleb(len(payload)) + payload


HEADER = b"\0asm\1\0\0\0"


def module(primary, shared=False, workspace=None):
    if workspace is None:
        workspace = Memory(64, ignored=16, tagged=True, custom=True, shared=shared)
    return HEADER + section(5, b"\2" + primary.binary() + workspace.binary())


class TestIndexedReplay(unittest.TestCase):
    def test_primary_and_secondary_types(self):
        primary = {"wasm32": Memory(32), "wasm64": Memory(64),
                   "wasm64_adm16": Memory(64, ignored=16, tagged=True)}
        for name, memory in primary.items():
            for shared in (False, True):
                data = module(memory, shared)
                check_memories(data, name, shared)
                with self.assertRaises(ValueError):
                    check_memories(data, name, not shared)
                for other in primary.keys() - {name}:
                    with self.assertRaises(ValueError):
                        check_memories(data, other, shared)

    def test_changed_tagging_and_page_size(self):
        for memory in (Memory(64, 16), Memory(64, 8, True), Memory(64, 16, True, True)):
            with self.assertRaises(ValueError):
                check_memories(module(memory), "wasm64_adm16", False)
        for workspace in (Memory(64, 16, True), Memory(64, 16, custom=True), Memory(32, 8, True, custom=True)):
            with self.assertRaises(ValueError):
                check_memories(module(Memory(32), workspace=workspace), "wasm32", False)

    def test_qemu_modes(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            log = Path(folder) / "serial.log"
            line = "LINUX aarch64 test\n"
            marker = SERIAL_TCG_HEADER + "\n"
            for enabled in (False, True):
                log.write_text((marker if enabled else "") + line)
                self.assertEqual(guest_lines(log, enabled), [line.rstrip()])
                with self.assertRaises(ValueError):
                    guest_lines(log, not enabled)
                for bad in (marker * 2 + line, line + marker, "QEMU_TCG other\n", "Kernel panic - oops\n"):
                    log.write_text(bad)
                    with self.assertRaises(ValueError):
                        guest_lines(log, enabled)

    def test_profile_layouts(self):
        primary = Memory(64, 16, tagged=True).binary()
        regions = bytes.fromhex("010102 050102 15100102 35100102")
        self.assertEqual(profile_layout(HEADER + section(5, b"\5" + primary + regions)), ("wasm64_adm16", "typed"))
        self.assertEqual(profile_layout(HEADER + section(5, b"\1" + primary)), ("wasm64_adm16", "primary"))
        self.assertEqual(profile_layout(module(Memory(32), True)), ("wasm32", "shared"))
        for body in (b"\4" + primary + regions, b"\5" + primary + regions[:-1] + b"\1",
                     b"\5" + primary + regions.replace(b"\x35", b"\x15"),
                     b"\1" + primary + regions, b"\1\x00" + uleb(65537),
                     b"\1\x00" + uleb((1 << 32) + 1), b"\1\x04" + uleb((1 << 64) + 1)):
            with self.assertRaises(ValueError):
                profile_layout(HEADER + section(5, body))

    def test_imported_memory_renumbers_workspaces(self):
        data = module(Memory(32))[8:]
        function = section(2, b"\1\1m\1f\0\0")
        imported_memory = section(2, b"\1\1m\1x\2\0\1")
        check_memories(HEADER + function + data, "wasm32", False)
        for body in (function + function + data, imported_memory + data, data + data,
                     data[:-1], section(5, b"\2\4"), section(2, b"\1\0\0\0") + data):
            with self.assertRaises(ValueError):
                check_memories(HEADER + body, "wasm32", False)

    def test_float_abi(self):
        header = bytearray(52)
        header[:6] = b"\x7fELF\1\1"
        header[18] = 40
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            vm = Path(folder) / "vm"
            for tag, flags in (("armhf", 4), ("arm", 2)):
                header[37] = flags
                vm.write_bytes(header)
                check_vm(vm, tag)
                for other in {"armhf", "arm", "i686", "aarch64", "x86_64"} - {tag}:
                    with self.assertRaises(ValueError):
                        check_vm(vm, other)

    def test_fault_location(self):
        fault = (b"Reason: memory tag mismatch\nExit status: 122\nMemory index: 1\nPointer: 251659273\n"
                 b"Granule: 1040\nPointer tag: 0\nAllocation tag: 1\n")
        self.assertTrue(tag_fault(fault, 32))
        self.assertFalse(tag_fault(fault, 64))
        for field in fault.splitlines():
            self.assertFalse(tag_fault(fault.replace(field, field + b"0"), 32))


if __name__ == "__main__":
    verify_gate()
    unittest.main()
