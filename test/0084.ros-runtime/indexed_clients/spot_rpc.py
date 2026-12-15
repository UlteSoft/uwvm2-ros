"""Exercise the pinned generated Spot stubs and the synchronous attachment adapter offline."""

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from importlib import import_module, metadata
from pathlib import Path

import bosdyn.api
from google.protobuf import message_factory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import verify_output
from run_scene_vm import verify_gate
from service_matrix import fails, require


def stubs():
    root = Path(next(iter(bosdyn.api.__path__)))
    for f in sorted(root.rglob("*_pb2.py")):
        module = "bosdyn.api." + ".".join(f.relative_to(root).with_suffix("").parts)
        for service in import_module(module).DESCRIPTOR.services_by_name.values():
            stub = getattr(import_module(module + "_grpc"), service.name + "Stub")
            yield stub, service


def message(desc, i):
    # Keep a valid unknown field even in empty messages. Discarding fields is a failure.
    obj = message_factory.GetMessageClass(desc).FromString(bytes.fromhex("c0a309") + bytes([i]))
    if "header" in desc.fields_by_name and hasattr(obj.header, "client_name"):
        obj.header.client_name = "offline-service-test-" + str(i)
    return obj


def test_channel(sdk):
    from attachment_channel import AttachmentChannel
    from grpc_backend import GrpcEndpoint
    from spot import Spot

    version = "spot-sdk@5.2.0"
    require(metadata.version("bosdyn-api") == "5.2.0", "version")
    routes = json.loads((sdk / "routes.json").read_bytes())
    by_path = {r["endpoint"]: r for r in routes.values() if r["version"] == version}
    typed = Spot(version)
    calls = {}
    output = []

    def make(route):
        def local(body, timeout):
            require(0 < timeout <= 30 and body[:1] == b"\0", route)
            flags = route["stream"]
            if not flags:
                require(body == b"\0" + bufs[0], path)
                calls[path].append(body)
                return b"\0" + answers[0]
            op = body[1]
            if op == 1:
                require(body[2:] == (b"" if flags & 1 else bufs[0]), path)
                return b"\0\0"
            if op == 2:
                require(body[2:] == bufs[len(calls[path])], path)
                if not session["busy"]:
                    session["busy"] = True
                    return b"\0\3"
                calls[path].append(body)
                return b"\0\0"
            if op == 4:
                session["finished"] = True
                return b"\0\0"
            if op == 5:
                session["cancelled"] = True
                return b"\0\0"
            require(op == 3, op)
            if flags & 1 and not session["finished"]:
                return b"\0\3"
            i = session["index"]
            session["index"] += 1
            if i == len(answers):
                return b"\0\2"
            return b"\0\1" + answers[i]

        return local

    channel = AttachmentChannel({path: make(r) for path, r in by_path.items() if r["policy"] != "operator"})
    unbound = AttachmentChannel({})
    for stub, service in stubs():
        client = stub(channel)
        denied = stub(unbound)
        for m in service.methods:
            path = "/" + service.full_name + "/" + m.name
            r = by_path[path]
            flags = int(m.client_streaming) + 2 * int(m.server_streaming)
            require(
                (m.input_type.full_name, m.output_type.full_name, flags)
                == (r["request"], r["response"], r["stream"]),
                path,
            )
            req = [message(m.input_type, i) for i in (1, 2)]
            res = [message(m.output_type, i) for i in ((3, 4) if flags & 2 else (3,))]
            bufs = [typed.encode(r["request"], a) for a in req]
            answers = [typed.encode(r["response"], a) for a in res]

            def argument():
                return iter(req) if flags & 1 else req[0]

            call = getattr(client, m.name)
            calls[path] = []
            fails(PermissionError, getattr(denied, m.name), argument())
            if r["policy"] == "operator":
                fails(PermissionError, AttachmentChannel, {path: make(r)})
                fails(PermissionError, GrpcEndpoint, r, object())
                fails(PermissionError, call, argument())
                result = "DENIED_OPERATOR"
            else:
                session = dict(finished=False, busy=False, index=0, cancelled=False)
                fails(ValueError, call, argument(), timeout=0)
                received = call(argument())
                actual = list(received) if flags & 2 else [received]
                require(actual == res and not session["cancelled"], path)
                if flags & 1:
                    require(len(calls[path]) == 2 and session["busy"] and session["finished"], path)
                if not flags:
                    require(len(calls[path]) == 1, path)
                if flags & 2:
                    calls[path].clear()
                    session = dict(finished=False, busy=False, index=0, cancelled=False)
                    streaming = call(argument())
                    require(next(streaming) == res[0], path)
                    streaming.close()
                    require(session["cancelled"], path)
                result = "STUB_ROUNDTRIP"
            output.append(
                dict(
                    path=path,
                    request=r["request"],
                    response=r["response"],
                    cardinality=flags,
                    policy=r["policy"],
                    status=result,
                    digest=sha256(b"".join(bufs + answers)).hexdigest(),
                )
            )
    require(len(output) == len(by_path) == 264 and set(calls) == set(by_path), "missing stubs")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    a = parser.parse_args()
    verify_gate()
    verify_output(a.output.resolve())
    folder = a.sdk / "platform/boston_dynamics"
    sys.path.insert(0, str(folder))
    rows = test_channel(folder)
    print(Counter(row["status"] for row in rows))
    a.output.write_text(json.dumps(rows, sort_keys=True, indent=1) + "\n")


if __name__ == "__main__":
    main()
