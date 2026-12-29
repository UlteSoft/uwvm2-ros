"""Run SDK domain calls offline, separately from OEM implementation checks.

Use the published schema for expected integer fields. Capture the final SDK
transport arguments. No command sent by this test reaches a driver or a device.
"""

import argparse
import json
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from upstream_matrix import sdk_binding, checked
from relay import verify_output
from run_scene_vm import verify_gate, sha

EINVALID = (22, b"", 0)
MAX_SEQ = (1 << 64) - 1


def test_record(cls, record):
    fields = record["fields"]
    expected = [f["sample"] for f in fields]

    def raw(values):
        return struct.pack("<6i", record["magic"], *values)

    b = raw(expected)
    checked(len(b) == cls.WIRE_BYTES == 24 and cls.sample().encode() == b, cls)
    test = cls.decode(b)
    checked(test and [getattr(test, f["name"]) for f in fields] == expected, cls)
    checked(test.encode() == b, cls)
    for bad in [None, b[:-1], b + b"\0", bytes(4) + b[4:]]:
        checked(cls.decode(bad) is None, (cls, "invalid frame"))
    for size in [0, 23, 24, 25]:
        dst = bytearray(b"~" * size)
        n = test.encode(dst)
        checked(n == (24 if size >= 24 else -1), (cls, "capacity", size))
        checked(dst == (b + b"~" * (size - 24) if size >= 24 else b"~" * size), (cls, "tail", size))
    n = 0
    for i, f in enumerate(fields):
        for x in [f["min"], f["max"], f["min"] - 1, f["max"] + 1, True, 1.25, None]:
            v = cls.sample()
            setattr(v, f["name"], x)
            ok = type(x) is int and f["min"] <= x <= f["max"]
            checked(v.validate() == ok, (cls, f["name"], x))
            vals = expected.copy()
            vals[i] = x
            if ok:
                packet = raw(vals)
                checked(v.encode() == packet and cls.decode(packet).encode() == packet, (cls, x))
            else:
                buf = bytearray(b"~" * 24)
                checked(v.encode() is None and v.encode(buf) == -1 and buf == b"~" * 24, (cls, x))
                if type(x) is int:
                    checked(cls.decode(raw(vals)) is None, (cls, x))
            n += 1
    return b, n


def evaluate(entry, sdk):
    p = entry["platform"]
    calls = []

    class Capture(sdk.RobotClient):
        def _call_io(self, op_name, key, src, capacity):
            calls.append((op_name, key, src, capacity))
            return self.reply

    api = entry["domain_sdk"]
    records = {r["name"]: r for r in api["records"]}
    client = Capture(memory_index=0, capability=0x567890123456789A)
    rows = []
    for sub in api["subsystems"]:
        cls = getattr(sdk, sub["record_name"])
        record = records[sub["record_name"]]
        payload, values = test_record(cls, record)
        obj = getattr(sdk, sub["class_name"])(client)
        method = getattr(obj, sub["method_snake"])
        path = sub["route_kind"]
        checked(path in ("command", "feedback"), sub)
        op = f"{entry['ident']}.{path}.submit"
        calls.clear()
        invalid = cls.sample()
        setattr(invalid, record["fields"][0]["name"], record["fields"][0]["invalid"])
        other = next(getattr(sdk, k).sample() for k in records if k != sub["record_name"])
        for arg in [None, invalid, other]:
            checked(
                method(arg) == EINVALID and not calls and obj.next_seq == 1,
                (p, sub["class_name"], "invalid argument"),
            )
        for seq, ret in [(1, (0, b"ack", 3)), (2, (34, b"", 888)), (MAX_SEQ, (5, b"", 0))]:
            if seq == MAX_SEQ:
                obj.next_seq = seq
            client.reply = ret
            cap = 27 + len(calls)
            checked(method(cls.sample(), capacity=cap) == ret, (p, "result"))
            checked(
                calls[-1] == (op, client.capability, struct.pack("<Q", seq) + payload, cap),
                (p, "dispatch", calls[-1]),
            )
            checked(obj.next_seq == seq + 1, (p, "sequence"))
        checked(method(cls.sample()) == EINVALID and len(calls) == 3, (p, "overflow"))
        rows.append(
            dict(
                platform=p,
                method=sub["class_name"] + "." + sub["method_snake"],
                record=sub["record_name"],
                schema_values=values,
                route=op,
                upstream_reference=sub["upstream_api"],
                sdk_dispatch="PASS",
                vendor_method="UNVERIFIED",
            )
        )
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ["sdk", "output"]:
        parser.add_argument("--" + k, type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output)
    args.output.mkdir(parents=True, exist_ok=False)

    def unexpected(*a):
        raise AssertionError("offline codec attempted external transport")

    sys.modules["_uwros_runtime"] = SimpleNamespace(raw=unexpected, address=unexpected)
    sys.path.insert(0, str(args.sdk / "include/u2rosv2/universal/py"))
    path = args.sdk / "src/platform/platform_contracts.json"
    data = json.loads(path.read_text())["platforms"]
    rows = []
    for name, entry in data.items():
        sdk = sdk_binding(args, entry)
        tested = evaluate(entry, sdk)
        for row in tested:
            row["binding"] = sha(Path(sdk.__file__))
        print(name, len(tested), flush=True)
        rows += tested
    (args.output / "methods.json").write_text(
        json.dumps(dict(contracts=sha(path), rows=rows), indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
