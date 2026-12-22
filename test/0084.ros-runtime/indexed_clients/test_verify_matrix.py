"""Negative controls for matrix accounting, using only private temporary fixtures."""

from pathlib import Path
import json
import tempfile
import unittest
from verify_hosts import arm_elf, catalog, check_shard, guest_receipt, linux_commands, reconcile, sdk_commands
from as_toolchain import stage_compiler

from verify_matrix import LANGUAGES, exact, generic, sha, verify_gate, verify_output


class ReconciliationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        verify_gate()
        verify_output(Path.cwd())

    def test_compiler_bytes_before_import(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            src = Path(tmp)
            (src / "compile.mjs").write_text("export {};")
            files = {}
            for name in ("binaryen/index.js", "assemblyscript/package.json"):
                path = src / "compiler" / name
                path.parent.mkdir(parents=True)
                path.write_text("{}")
                files[name] = sha(path)
            (src / "compiler.json").write_text(json.dumps({"files": files}))
            good, changed = src / "good", src / "changed"
            good.mkdir()
            changed.mkdir()
            stage_compiler(src, good)
            for name, digest in files.items():
                self.assertEqual(sha(good / "node_modules" / name), digest)
            (src / "compiler/binaryen/index.js").write_text("{]")
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                stage_compiler(src, changed)
            self.assertFalse((changed / "compile.mjs").exists())

    def test_explicit_linux_policy_preserves_interpreter(self):
        lines = ["probe-int 0 --runtime-int --run probe.wasm", "probe-aot 0 --runtime-aot --run probe.wasm"]
        changed, digest = linux_commands(lines, "debug")
        self.assertEqual(changed[0], lines[0])
        self.assertEqual(changed[1], "probe-aot 0 --runtime-aot --wasm-policy-global runtime.llvm.policy debug "
                                     "--run probe.wasm")
        self.assertNotEqual(linux_commands(lines, "balanced")[1], digest)
        for invalid in (changed, [lines[0].replace("--runtime-int", "--runtime-aot")]):
            with self.assertRaises(ValueError):
                linux_commands(invalid, "debug")
        with self.assertRaises(ValueError):
            linux_commands(lines, "unknown")

    def test_user_mode_abi_and_receipts(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            root = Path(tmp)
            for host, bits, machine, flags in (("arm", 1, 40, 0x200), ("armhf", 1, 40, 0x400),
                                                 ("aarch64", 2, 183, 0)):
                dst = root / "vm" / host
                dst.mkdir(parents=True)
                vm = dst / "uwvm2-ros"
                header = bytearray(52)
                header[:6] = b"\x7fELF" + bytes((bits, 1))
                header[18:20] = machine.to_bytes(2, "little")
                header[36:40] = flags.to_bytes(4, "little")
                vm.write_bytes(header)
                for other in {"arm", "armhf", "aarch64"} - {host}:
                    with self.assertRaises(ValueError):
                        arm_elf(vm, other)
                result = dst / "frames.linux-user.json"
                row = dict(runtime=sha(vm), manifest="input", host=host, cases=[["ok", 0, True]],
                           emulator=dict(mode="linux-user", cpu="max", binary="a" * 64, loader="b" * 64))

                def validate(**changes):
                    result.write_text(json.dumps({**row, **changes}))
                    return reconcile(root, root, host, "frames", {"ok": (0, "guest")},
                                     "input", sha(vm), [], {}, user_mode=True)

                self.assertEqual(validate(), {result.name: sha(result)})
                argv = root / "frames-input" / "argv"
                argv.parent.mkdir(exist_ok=True)
                argv.write_text("ok-aot 0 --runtime-aot --run example.wasm\n")
                _, digest = linux_commands(argv.read_text().splitlines(), "debug")
                validate(aot_policy="debug", commands_sha256=digest)
                for change in (dict(aot_policy="debug"), dict(commands_sha256=digest),
                               dict(aot_policy="balanced", commands_sha256=digest)):
                    with self.assertRaises(ValueError):
                        validate(**change)
                for change in (dict(cases=[]), dict(cases=row["cases"] * 2), dict(host="x86_64"),
                               dict(runtime="stale"), dict(manifest="different"),
                               dict(cases=[["ok", 1, True]]), dict(cases=[["ok", 0, False]]),
                               dict(emulator={**row["emulator"], "mode": "system-guest"})):
                    with self.assertRaises(ValueError):
                        validate(**change)

    def test_command_set_is_independent_of_manifest(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            b = Path(tmp)
            registry = {"abb": {"extension_module": "test"}}
            contracts = b / "src/platform/platform_contracts.json"
            contracts.parent.mkdir(parents=True)
            contracts.write_text(json.dumps({"platforms": registry}))
            directory = b / "frames-input"
            directory.mkdir()
            commands = sdk_commands(directory.name, directory, b, registry)
            rows = [" ".join([key, *args]) for key, args in commands.items()]
            for lines in ([], rows[1:], rows + rows[:1], [rows[0].replace("--runtime-int", "--runtime-aot"), *rows[1:]]):
                argv = directory / "argv"
                argv.write_text("\n".join(lines))
                (directory / "manifest.json").write_text(json.dumps({"argv": sha(argv)}))
                with self.assertRaises(ValueError):
                    catalog(b, directory.name, b)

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

    def test_guest_shard_binds_command_and_abi(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            root = Path(tmp)
            for folder, host, group in (("set64", "aarch64", "vm"), ("set32", "armhf", "vm"),
                                        ("core-input", "arm", "core")):
                source = root / folder
                source.mkdir()
                shard = root / (host + "-0-of-1-1")
                shard.mkdir()
                wasm = source / "test.wasm"
                wasm.write_bytes(host.encode())
                expected = {"first": (0, sha(wasm))}
                line = "first 0 --runtime-int --run test.wasm"
                if group == "core":
                    (source / "expected.json").write_text(json.dumps(
                        {"first": {"expected": 0, "args": line.split()[2:]}}))
                else:
                    (source / "argv").write_text(line + "\n")
                for text in ("", line.replace("int", "aot"), line + "\n" + line, line.replace("0", "1")):
                    (shard / "index").write_text(text)
                    with self.assertRaises(ValueError):
                        check_shard(root, shard, host, group, expected)
                (shard / "index").write_text(line + "\n")
                self.assertEqual(check_shard(root, shard, host, group, expected), {"first"})
                wasm.write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    check_shard(root, shard, host, group, expected)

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
