"""Load the OEM TCP client with a disconnected socket and inert read thread."""

import ast
import copy
import json
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch

import elephant_run as raw
from elephant_contracts import RELEASE, local_broker
from evidence import OUT, SDK, check, digest, guard
from pro630_run import MODEL, VECTORS


def exercise():
    guard()
    classes, *hooks = raw.original()
    original = hooks[-1]
    module = sys.modules[classes[MODEL].__module__]
    root = sys.modules["pymycobot"]
    (version,) = [
        ast.literal_eval(n.value)
        for n in ast.parse((raw.PACKAGE / "__init__.py").read_bytes()).body
        if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "__version__"
    ]
    root.__version__ = version
    check(RELEASE == "pymycobot@" + version, "pymycobot release")
    limits = original.__globals__["RobotLimit"].robot_limit
    table = {k: list(limits["Pro630"][k]) for k in VECTORS}
    narrowed = copy.deepcopy(table)
    narrowed["angles_max"][0] = 0.5
    method = MODEL + "/send_angles"
    receipts = {}
    with local_broker(SDK) as (api, b):
        key = RELEASE + ":call:" + raw.METHODS[method]["route"]
        route = api._routes[key]
        args = ([1, 2, 3, 4, 5, 6], 24)
        body = b"\0" + api.encode(route["request"], api.native_request(method, *args))
        for label, config, expected in (
            ("default", None, b"\1KeyError"),
            ("restricted", narrowed, b"\1ValueError"),
            ("accepted", table, None),
        ):
            site = dict(
                model=MODEL,
                profile=RELEASE,
                args=["offline"],
                routes={key: dict(sha256=route["sha256"], request_sha256=[digest(body)])},
            )
            if config is not None:
                site["pro630_client_limits"] = config
            connected = []
            sent = []
            replies = []
            closed = []
            devices = []

            def disconnected(host, port):
                connected.append((host, port))
                return SimpleNamespace(close=lambda: closed.append(True))

            def launch(*params):
                device = b.load_device(*params)
                check(device.calibration_parameters is original, "constructor validator")
                devices.append(device)
                return device

            def record(device, code, values, speed, **kw):
                sent.append((code, values, speed, kw))
                return 87

            batch = [bytes.fromhex(route["sha256"]) + body]

            def read(_):
                if not batch:
                    raise EOFError
                return batch.pop()

            pipe = SimpleNamespace(send_bytes=replies.append, recv_bytes=read, close=lambda: None)
            with (
                patch.object(module, "connect_socket", disconnected),
                patch.object(threading.Thread, "start", autospec=True) as start,
                patch.object(classes[MODEL], "_mesg", record),
            ):
                b.run_worker(pipe, site, launch)
            check(
                connected == [("offline", 9000)] and len(devices) == 1 and start.call_count == 1,
                (label, connected, replies),
            )
            devices[0].close()
            check(
                closed == [True]
                and MODEL not in limits
                and not batch
                and len(replies) == 2
                and replies[0] == b"\0",
                label,
            )
            if expected is None:
                from pymycobot.common import ProtocolCode

                check(
                    sent
                    == [
                        (
                            ProtocolCode.SEND_ANGLES,
                            [100, 200, 300, 400, 500, 600],
                            24,
                            dict(has_reply=True, _async=False),
                        )
                    ],
                    sent,
                )
                expected = b"\0\0" + api.encode(route["response"], {"value": b.pack(87)})
            else:
                check(not sent, (label, sent))
            check(replies[1] == expected, (label, replies))
            receipts[label] = dict(
                request=digest(body),
                response=digest(replies[1]),
                messages=len(sent),
                constructor=len(connected),
                reader=start.call_count,
                closed=len(closed),
            )
    return receipts


if __name__ == "__main__":
    results = exercise()
    (OUT / "factory.json").write_text(json.dumps(results, sort_keys=True) + "\n")
    print("Pro630Client factory", len(results))
