"""Check real selector values, slot lifecycle, and transport contracts without a robot."""
from concurrent.futures import ThreadPoolExecutor
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import unittest

from verify_matrix import LANGUAGES, verify_gate, verify_output

SDK = Path(os.environ.get("SDK", Path(__file__).resolve().parents[4] / "uwvm2-ros-sdk-v2-new")).resolve()
sys.path.insert(0, str(SDK / "include/u2rosv2/platform/shared"))
from service_bindings import CombinedCatalog, PreparedCalls, VendorMethods, describe, emit


class PreparedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        verify_gate()
        verify_output(Path.cwd())
        cls.catalog = CombinedCatalog(allow_leju_compat=True)
        cls.entries = describe(cls.catalog)
        cls.calls = PreparedCalls(cls.catalog)
        cls.vendors = {k: (v["platform"], v["name"]) for k, v in cls.entries.items() if "protocol" in v}

    def test_installed_language_and_catalog_filters(self):
        self.assertEqual(emit("cpp", self.entries), emit("c++", self.entries))
        bases = {item["base_platform"] for item in self.entries.values()}
        self.assertEqual(len(bases), 36)
        for name in bases | set(self.catalog.platforms):
            subset = describe(self.catalog, platforms={name})
            self.assertEqual(subset, {k: v for k, v in self.entries.items()
                                      if name in (v["platform"], v["base_platform"])})
        strict = describe(CombinedCatalog())
        self.assertEqual(len(strict), 1708)
        # The 32 default binding digests in ros-lossless-1215/audit.json.
        # Changing Leju's revision metadata must not renumber an existing call.
        pairs = sorted((lang, sha256(emit(lang, strict).encode()).hexdigest()) for lang in LANGUAGES)
        self.assertEqual(sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest(),
                         "72de4441b9686550b9b410e0242c262c3ace4bdff2875d8189747e0e74624bb3")
        self.assertEqual(len(self.entries), 1710)
        self.assertTrue(all(self.entries[k] == v for k, v in strict.items()))
        self.assertEqual({v["platform"] for k, v in self.entries.items() if k not in strict}, {"leju"})

    def test_all_binary_routes(self):
        self.assertEqual(len(self.vendors), 654)
        self.assertEqual(len({p for p, _ in self.vendors.values()}), 16)
        caller = self.calls.for_caller()
        for selector, identity in self.vendors.items():
            with self.subTest(identity=identity):
                sent = []
                def exchange(method, request):
                    sent.append(((method.platform, method.name), request))
                    return memoryview(b"\xff\x00ok")
                with self.assertRaises(TypeError):
                    caller.prepare(*identity, exchange, json_field=3)
                with self.assertRaises(TypeError):
                    caller.prepare(*identity, exchange, payload="string")
                data = bytearray(b"\0\x80\xff")
                slot = caller.prepare(*identity, exchange, payload=data)
                data.clear()
                for key, wrong in ((selector ^ 1, slot), (selector, -1), (selector, slot + 2**32)):
                    with self.assertRaises(ValueError):
                        caller.invoke(key, wrong)
                with self.assertRaises(TypeError):
                    caller.invoke(selector, True)
                with self.assertRaises(ValueError):
                    self.calls.invoke(selector, slot)
                self.assertEqual(caller.invoke(selector, slot), b"\xff\x00ok")
                with self.assertRaises(ValueError):
                    caller.invoke(selector, slot)
                self.assertEqual(sent, [(identity, b"\0\x80\xff")])

    def test_custom_codec_and_failures(self):
        key, identity = next(iter(self.vendors.items()))
        def encode(fields):
            return fields["value"].to_bytes(2, "little")
        def decode(raw):
            return int.from_bytes(raw, "big")
        with self.assertRaises(KeyError):
            VendorMethods(codecs={("unknown", "invalid"): (encode, decode)})
        with self.assertRaises(TypeError):
            VendorMethods(codecs={identity: (encode, None)})
        codecs = {identity: (encode, decode)}
        caller = PreparedCalls(CombinedCatalog(codecs=codecs))
        codecs.clear()
        sent, received = [], []
        def peer(method, payload):
            sent.append(payload)
            if len(sent) == 1:
                raise TimeoutError()
            return payload
        dispatch = caller.dispatcher(lambda *args: received.append(args))
        slot = caller.prepare(*identity, peer, value=257)
        self.assertEqual(dispatch(key, slot), errno.ETIMEDOUT)
        self.assertEqual(dispatch(key, slot), errno.EINVAL)
        self.assertEqual(received, [])
        slot = caller.prepare(*identity, peer, value=513)
        self.assertEqual(dispatch(key, slot), 0)
        self.assertEqual(received, [(slot, 258)])
        self.assertEqual(sent, [b"\x01\x01", b"\x01\x02"])
        slot = caller.prepare(*identity, peer, value=0)
        caller.cancel(slot)
        self.assertEqual(dispatch(key, slot), errno.EINVAL)
        self.assertEqual(len(sent), 2)

    def test_callers_do_not_share_requests(self):
        key, identity = next(iter(self.vendors.items()))
        def echo(method, data):
            return data
        def work(i):
            caller = self.calls.for_caller()
            data = bytes([i])
            slot = caller.prepare(*identity, echo, payload=data)
            return slot, caller.invoke(key, slot)
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(list(pool.map(work, range(64))), [(1, bytes([i])) for i in range(64)])

    def test_only_one_consumer(self):
        key, identity = next(iter(self.vendors.items()))
        caller = self.calls.for_caller()
        sent = []
        def peer(method, data):
            sent.append(data)
            with self.assertRaises(ValueError):
                caller.invoke(key, slot)
            return data
        slot = caller.prepare(*identity, peer, payload=b"one")
        dispatch = caller.dispatcher(lambda *_: None)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: dispatch(key, slot), range(64)))
        self.assertEqual(sorted(results), [0] + [errno.EINVAL] * 63)
        self.assertEqual(sent, [b"one"])


if __name__ == "__main__":
    unittest.main()
