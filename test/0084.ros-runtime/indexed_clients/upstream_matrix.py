"""Audit SDK observation wrappers against separately pinned upstream inputs.

This does not accept the vendor API as a whole. Count a registry name separately
from a callable method, and a decoded projection separately from a lossless frame.
"""

from observation_cases import edits
import argparse
import ast
from copy import deepcopy
from dataclasses import fields, is_dataclass
import hashlib
import importlib
import json
from pathlib import Path

import struct
import subprocess
import sys
import traceback
from types import SimpleNamespace
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import verify_output
from run_scene_vm import verify_gate, sha


def digest(b):
    return hashlib.sha256(b).hexdigest()


def checked(condition, context):
    if not condition:
        raise ValueError(context)


def inputs(args, name):
    spec = json.loads((args.sdk / "platform" / name / "platform.json").read_text())
    if name == "unitree":
        meta = json.loads((args.sdk / "src/platform/unitree/UPSTREAM.json").read_text())["ros2"]
        path = meta["source_root"] + "/unitree_go/msg/BmsState.msg"
        sources = [
            dict(
                url=f"{meta['url']}/blob/{meta['commit']}/{path}",
                revision=meta["commit"],
                path=path,
                sha256=sha(args.sdk / "src/platform/unitree/upstream/ros2/unitree_go/msg/BmsState.msg"),
            )
        ]
    else:
        sources = spec["observation"]["sources"]
    source_files = {}
    for item in sources:
        rel = item["path"]
        if name == "agibot":
            checked(sha(args.aimdk) == item["revision"], "AIMDK archive digest")
            with ZipFile(args.aimdk) as archive:
                (path,) = [p for p in archive.namelist() if p.endswith("/" + rel)]
                body = archive.read(path)
        else:
            owner, repo = item["url"].split("/")[3:5]
            base = args.interfaces / (owner + "--" + repo)
            receipt = json.loads((base / "receipt.json").read_text())
            checked(
                receipt["repository"] == owner + "/" + repo and receipt["commit"] == item["revision"],
                item["url"],
            )
            (rec,) = [r for r in receipt["files"] if r["path"] == rel]
            body = (base / "source" / rel).read_bytes()
            git_hash = hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest()
            checked(rec["blob"] == git_hash and rec["sha256"] == digest(body), rel)
        checked(digest(body) == item["sha256"], (name, rel))
        source_files[rel] = body
    return sources, source_files


def sdk_binding(args, entry):
    ident = entry["ident"]
    package = args.sdk / "include/u2rosv2/platform" / entry["platform"] / "py"
    sys.path.insert(0, str(package))
    try:
        return importlib.import_module(ident + "_robot")
    finally:
        sys.path.pop(0)


def mutations(obj, store, prefix="", grow=False):
    """Vary each populated scalar or element in a separately decoded ROS message."""
    import numpy as np

    for field in fields(obj):
        if field.name not in {key for key, _ in store.fielddefs[obj.__msgtype__][1]}:
            continue
        value = getattr(obj, field.name)
        key = prefix + field.name
        if is_dataclass(value):
            for leaf, nested in mutations(value, store, key + ".", grow):
                alt = deepcopy(obj)
                setattr(alt, field.name, nested)
                yield leaf, alt
            continue
        array = isinstance(value, (list, np.ndarray))
        for j, x in enumerate(value if array else [value]):
            alt = deepcopy(obj)
            if grow and not isinstance(x, str):
                continue
            if isinstance(x, str):
                y = x + "-longer-utf8-测试" if grow else ("X" if x[:1] != "X" else "Y") + x[1:]
            elif isinstance(x, (bool, np.bool_)):
                y = not x
            elif isinstance(x, (float, np.floating)):
                y = 1.5 if x != 1.5 else 0.5
            elif isinstance(x, (int, np.integer)):
                y = 1 if x != 1 else 0
            else:
                raise TypeError((key, type(x)))
            if array:
                getattr(alt, field.name)[j] = y
            else:
                setattr(alt, field.name, y)
            yield key + (f"[{j}]" if array else ""), alt


def ros_store(obs, files):
    from rosbags.typesys import get_typestore, get_types_from_msg, Stores

    name = obs["type"].split(" / ")[-1].replace("/", "/msg/")
    pkg = name.split("/")[0]
    store = get_typestore(Stores.EMPTY)
    std = {
        "Time": "builtin_interfaces",
        "Header": "std_msgs",
        "Pose": "geometry_msgs",
        "PoseStamped": "geometry_msgs",
        "Point": "geometry_msgs",
        "Quaternion": "geometry_msgs",
    }
    types = {}
    for path, body in files.items():
        if not path.endswith(".msg"):
            continue
        base = Path(path).stem
        key = name if base == name.split("/")[-1] else std.get(base, pkg) + "/msg/" + base
        defs = get_types_from_msg(body.decode("utf-8-sig").replace("\r\n", "\n"), key)
        if key in types:
            checked(types[key] == defs[key], key)
        types.update(defs)
    store.register(types)
    return name, store


def ros_inputs(obs, files, raw, extra):
    name, store = ros_store(obs, files)
    ros1 = obs["format"] == "ros1"
    if ros1:
        read = lambda x: store.deserialize_ros1(x, name)
        encode = lambda x: bytes(store.serialize_ros1(x, name))
    else:
        read = lambda x: store.deserialize_cdr(x, name)
        encode = lambda x: bytes(store.serialize_cdr(x, name, little_endian=True))
    record = read(raw)
    checked(encode(record) == raw, ("roundtrip", name))
    if obs.get("example_be_hex"):
        be = bytes.fromhex(obs["example_be_hex"])
        checked(
            bytes(store.serialize_cdr(record, name, little_endian=False)) == be and encode(read(be)) == raw,
            ("big endian", name),
        )
    for path, alt in mutations(record, store, grow=True):
        other = encode(alt)
        checked(len(other) > len(raw) and encode(read(other)) == other, path)
        extra.append(other)
        break
    for path, alt in mutations(record, store):
        data = encode(alt)
        checked(data != raw and encode(read(data)) == data, ("invalid variant", path))
        yield path, data


def alternate(raw, offset, fmt="f"):
    b = bytearray(raw)
    (x,) = struct.unpack_from("<" + fmt, b, offset)
    struct.pack_into("<" + fmt, b, offset, 1 if x != 1 else 0)
    return bytes(b)


def special(name, files, raw, sources, args):
    """Use upstream codecs where supplied, or verify a defined subset explicitly."""
    by_name = {Path(path).name: body for path, body in files.items()}
    if name == "fourier":
        env = {}
        exec(compile(by_name["simulator_pub_msg.py"], "simulator_pub_msg.py", "exec"), env)
        cls = env["simulator_pub_msg"]
        record = cls.decode(raw)
        checked(record.encode() == raw, "LCM fingerprint or encoding mismatch")
        for field in cls.__slots__:
            if field == "motorNum":
                continue
            x = getattr(record, field)
            if isinstance(x, (tuple, list)):
                for i in range(len(x)):
                    alt = deepcopy(record)
                    a = list(x)
                    a[i] = 1.25 if x[i] != 1.25 else 0.0
                    setattr(alt, field, a)
                    yield f"{field}[{i}]", alt.encode()
            else:
                alt = deepcopy(record)
                setattr(alt, field, 1 if x != 1 else 0)
                yield field, alt.encode()
    elif name == "wasi":
        text = by_name["wasip1.h"].decode()
        checked("sizeof(__wasi_fdstat_t) == 24" in text and len(raw) == 24, "sizeof(fdstat)")
        for field, off, fmt in [
            ("fs_filetype", 0, "B"),
            ("fs_flags", 2, "H"),
            ("fs_rights_base", 8, "Q"),
            ("fs_rights_inheriting", 16, "Q"),
        ]:
            checked(f"offsetof(__wasi_fdstat_t, {field}) == {off}" in text, field)
            yield field, alternate(raw, off, fmt)
    elif name == "nvidia-groot":
        features = json.loads(by_name["info.json"])["features"]["observation.state"]
        mappings = json.loads(by_name["modality.json"])["state"]
        checked(features["dtype"] == "float32" and 4 * features["shape"][0] == len(raw), "DROID shape")
        for field, segment in mappings.items():
            for i in range(segment["start"], segment["end"]):
                yield f"{field}[{i - segment['start']}]", alternate(raw, 4 * i)
    elif name == "hello_robot":
        # Extract just the upstream decoder and its scalar helpers, without
        # initializing any serial driver, thread or wall-clock conversion.
        functions = [
            n
            for n in ast.parse(by_name["transport.py"]).body
            if isinstance(n, ast.FunctionDef) and n.name.startswith("unpack_")
        ]
        (cls,) = [
            n
            for n in ast.parse(by_name["wacc.py"]).body
            if isinstance(n, ast.ClassDef) and n.name == "Wacc_Protocol_P0"
        ]
        (unpack,) = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "unpack_status"]
        env = {"struct": struct}
        exec(compile(ast.Module(body=[*functions, unpack], type_ignores=[]), "wacc.py", "exec"), env)
        fake = SimpleNamespace(ext_status_cb=None, timestamp=SimpleNamespace(set=lambda x: x))
        original = {}
        checked(env["unpack_status"](fake, raw, original) == len(raw), "WACC length")
        at = 0
        for field, fmt in zip(original, "fffhBBBBIIII", strict=True):
            alt = alternate(raw, at, fmt)
            result = {}
            env["unpack_status"](fake, alt, result)
            checked(result[field] != original[field], field)
            yield field, alt
            at += struct.calcsize("<" + fmt)
    elif name == "limx":
        header = args.limx / "limxsdk/msg/std_msgs/Header.h"
        checked(sha(header) == "cd3b39390ef24ec237d66cf862ea6c87ec3f3d87d015223ce952fa9c6e23bf35", "Header.h")
        base = args.interfaces / "limxdynamics--limxsdk-lowlevel/source/include"
        exe = args.output / "limx"
        code = """#include <limxsdk/msg/perception_msgs/HeightEstimateResult.h>
#include <cstdio>
#include <vector>
int main(){
 unsigned char b[2048];
 auto n=fread(b,1,sizeof(b),stdin);
 limxsdk::codec::Reader r(b,n);
 limxsdk::msg::perception_msgs::HeightEstimateResult v;
 if(!v.decode(r)||v.encodedSize()!=n)return 1;
 for(int k=0;k<3;++k){
    auto alt=v;
    if(k==1)alt.estimate_height=2.75;
    if(k==2)alt.desc=std::string(v.desc.size(),'a');
    limxsdk::codec::Writer w(b,n);
    if(!alt.encode(w)||fwrite(b,1,n,stdout)!=n)return 2;
 }
}"""
        subprocess.run(
            ["c++", "-std=c++17", "-I", base, "-I", args.limx, "-x", "c++", "-", "-o", exe],
            input=code,
            text=True,
            check=True,
        )
        result = subprocess.run([exe], input=raw, capture_output=True, check=True).stdout
        n = len(raw)
        checked(len(result) == 3 * n and result[:n] == raw, "LimX codec")
        yield "estimate_height", result[n : 2 * n]
        yield "desc", result[2 * n :]
    elif name == "boston_dynamics":
        import grpc_tools
        from grpc_tools import protoc

        rel = "bosdyn/api/point_cloud.proto"
        base = args.interfaces / "boston-dynamics--spot-sdk/source/protos"
        hashes = {
            "header": "443c6b36be9af9d546d1666e24269ba773f7fd795d07a116387e6c5fabe9cc8b",
            "geometry": "68c67dae74ed5bc2ec2e9c7207783e3edeb93fcd0e1f1050c105f445983c7e02",
        }
        for k, h in hashes.items():
            checked(sha(base / f"bosdyn/api/{k}.proto") == h, k)
        protos = [*(f"bosdyn/api/{k}.proto" for k in hashes), rel]
        checked(
            protoc.main(
                [
                    "grpc_tools.protoc",
                    f"-I{base}",
                    "-I" + str(Path(grpc_tools.__file__).parent / "_proto"),
                    "--python_out=" + str(args.output),
                    *protos,
                ]
            )
            == 0,
            "protoc",
        )
        sys.path.insert(0, str(args.output))
        from bosdyn.api.point_cloud_pb2 import PointCloud

        checked(len(raw) % 12 == 0, "XYZ_32F")
        for i in range(len(raw) // 4 + 1):
            body = alternate(raw, i * 4) if i < len(raw) // 4 else raw
            msg = PointCloud(encoding=PointCloud.ENCODING_XYZ_32F, data=body, num_points=len(raw) // 12)
            checked(PointCloud.FromString(msg.SerializeToString()).data == body, "Spot PointCloud.data")
            if body != raw:
                yield f"xyz[{i}]", body
    else:
        raise ValueError(name)


REFERENCE = {
    "boston_dynamics": "Spot PointCloud.data, generated Protobuf, XYZ_32F",
    "limx": "LimX HeightEstimateResult C++ codec",
    "hello_robot": "WACC P0 unpack_status, raw timestamp",
    "nvidia-groot": "DROID state metadata and float32 shape",
    "wasi": "wasi-libc fdstat size and offsets",
    "fourier": "upstream Python LCM simulator_pub_msg",
}


def audit(args, entry):
    name = entry["platform"]
    o = entry["observation"]
    sources, files = inputs(args, name)
    sdk = sdk_binding(args, entry)
    raw = bytes.fromhex(o["example_hex"])
    checked(sdk.EXTENSION_MODULE == entry["extension_module"], "module")
    checked(sdk.SAMPLE_FRAME == raw and sdk.ObservationRecord.sample().encode() == raw, "SDK sample")
    value = sdk.ObservationRecord.decode(raw)
    checked(value is not None and value.encode() == raw, "sample projection")
    env = sdk.DriverEnvelope
    packed = env.encode_command(0xFFFFFFFFFFFFFFFF, raw)
    checked(packed == bytes([255]) * 8 + raw and env.decode_feedback(packed) == (2**64 - 1, raw), "envelope")
    checked(env.decode_feedback(raw[:7]) is None and env.encode_command(-1, raw) is None, "envelope rejects")
    meta = entry["official_api"]
    checked(sdk.WIRE_TYPE_COUNT == len(entry["wire_types"]), "wire types")
    checked(sdk.PROFILE_COUNT == len(entry["profiles"]), "profiles")
    checked(sdk.OFFICIAL_RECORD_COUNT == meta["total_records"], "record count")
    names = {v["name"] for v in meta["records"]}
    named = {s for s in names if sdk.has_official_record(s)}
    methods = {m for m in meta["native_methods"] if "::" in m}
    wrappers = [
        sdk.RobotClient,
        *[t for t in vars(sdk).values() if isinstance(t, type) and t.__module__ == sdk.__name__],
    ]
    exact = [m for m in methods if any(callable(getattr(w, m.rsplit("::", 1)[1], None)) for w in wrappers)]
    additional = []
    variants = (
        special(name, files, raw, sources, args)
        if name in REFERENCE
        else ros_inputs(o, files, raw, additional)
    )
    results = []
    corpus = [raw.hex()]
    for field, other in variants:
        corpus.append(other.hex())
        checked(other != raw, (name, field, "no change"))
        projected = sdk.ObservationRecord.decode(other)
        encoded = None if projected is None else projected.encode()
        result = "preserved" if encoded == other else "rejected" if projected is None else "changed"
        results.append(
            dict(field=field, input=digest(other), result=result, output=digest(encoded) if encoded else None)
        )
    (args.output / (name + ".vectors.json")).write_text(json.dumps(corpus) + "\n")
    checked(len(results) > 0, "no independent cases")
    # Measure edits against the independent layout, including CDR byte order.
    extra = [bytes.fromhex(corpus[-1])]
    if o.get("example_be_hex"):
        extra.append(bytes.fromhex(o["example_be_hex"]))
    if o["mode"] == 3:
        extra.append(raw[4:])
    extra += additional
    edit_count = 0
    for frame in extra:
        original = bytearray(frame)
        rec = sdk.ObservationRecord.decode(original)
        original[:] = bytes(len(original))
        checked(rec is not None and rec.encode() == frame, (name, "copy ownership"))
        short = bytearray([0x7F] * (len(frame) - 1))
        checked(rec.encode(short) == -1 and all(b == 0x7F for b in short), (name, "short output"))
        for e in edits(o, frame):
            rec = sdk.ObservationRecord.decode(frame)
            setattr(rec, e.name, e.value)
            checked(rec.encode() == e.expected, (name, e.name, "edited frame"))
            edit_count += 1
    return dict(
        platform=name,
        topic=o["type"],
        sources=sources,
        reference=REFERENCE.get(name, "rosbags " + o["format"]),
        sample=digest(raw),
        big_endian=bool(o.get("example_be_hex")),
        profiles=sdk.PROFILE_COUNT,
        wire_types=sdk.WIRE_TYPE_COUNT,
        declared_records=meta["total_records"],
        listed_records=len(names),
        recognized=len(named),
        declared_native=meta["native_method_count"],
        scoped_names=len(methods),
        exact_method_names=len(exact),
        sdk_fields=list(vars(value)),
        edits=edit_count,
        extra_frames=[x.hex() for x in extra[1:]],
        fields=results,
        preserved=sum(r["result"] == "preserved" for r in results),
        full_vendor_acceptance="UNTESTED",
        reason="No exhaustive upstream API, simulator and installation acceptance",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sdk", "interfaces", "output", "aimdk", "limx"):
        parser.add_argument("--" + name, type=lambda v: Path(v).resolve(), required=True)
    parser.add_argument("--require-lossless", action="store_true")
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output)
    args.output.mkdir(parents=True, exist_ok=False)

    # The independent check is pure host-side codec work. Fail on any attempted
    # transport, so this test cannot be counted as a successful driver call.
    def unexpected(*args):
        raise RuntimeError("an offline codec attempted a host call")

    sys.modules["_uwros_runtime"] = SimpleNamespace(raw=unexpected, address=unexpected)
    sys.path.insert(0, str(args.sdk / "include/u2rosv2/universal/py"))
    contracts = args.sdk / "src/platform/platform_contracts.json"
    data = json.loads(contracts.read_text())["platforms"]
    rows = []
    failed = []
    for name, entry in data.items():
        try:
            row = audit(args, entry)
            print(
                name,
                row["preserved"],
                len(row["fields"]),
                row["recognized"],
                row["listed_records"],
                flush=True,
            )
            rows.append(row)
        except Exception:
            failed.append(name)
            (args.output / (name + ".log")).write_text(traceback.format_exc())
            print("FAIL", name, flush=True)
    (args.output / "report.json").write_text(
        json.dumps(dict(contracts=sha(contracts), rows=rows, failed=failed), ensure_ascii=False, indent=2)
        + "\n"
    )
    return bool(failed or (args.require_lossless and any(r["preserved"] != len(r["fields"]) for r in rows)))


if __name__ == "__main__":
    sys.exit(main())
