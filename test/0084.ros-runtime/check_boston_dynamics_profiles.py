"""Exercise the real Boston Dynamics extension and driver via local Orbit and Spot servers.

Run under wrosvendor.slice with an output directory in the project's .tmp.
The two loopback servers replace a physical robot and a licensed Orbit instance.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import threading
from unittest.mock import patch

from platform_attachment_guest import guest

NS = "uwvm_ros_v2.platform_extension.boston_dynamics.v1"
FAN = "/bosdyn.api.PowerService/GetFanInformation"
ROBOT = {"id": "robot 1", "nickname": "Spot"}
WALK = {"id": "walk-1", "name": "巡检"}
PAGE = {"limit": 1, "count": 2, "offset": 1}
FANS = {"fan_information": {"body_fan_0": {"frequency": 21.5}}}


@contextmanager
def orbit_server(work):
    cert, key = work / "test.crt", work / "test.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=IP:127.0.0.1"], check=True, stderr=subprocess.PIPE)
    token = work / "orbit.token"
    token.write_text("loopback-only")
    pages = {
        "/api/fleet/v1/robots?limit=1&offset=1": {"items": [ROBOT], "page": PAGE},
        "/api/fleet/v1/robots/robot%201": ROBOT,
        "/api/facilities/v1/site-walks?limit=1&offset=1": {"items": [WALK], "page": PAGE},
    }
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.headers.get("Authorization") != "Bearer loopback-only" or self.path not in pages:
                self.send_error(403)
                return
            hits.append(self.path)
            data = json.dumps(pages[self.path]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with patch.dict(os.environ, ORBIT_URL=f"https://127.0.0.1:{server.server_port}",
                            ORBIT_TOKEN_FILE=str(token), ORBIT_CA_FILE=str(cert)):
                yield hits
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def spot_server():
    import grpc
    import grpc_backend
    from spot import Spot
    service, method = FAN[1:].split("/")
    api = Spot("spot-sdk@5.2.0")
    req, res = api.services[FAN]
    hits = []

    def fan(body, context):
        hits.append(api.decode(req, body))
        return api.encode(res, FANS)

    with ThreadPoolExecutor(max_workers=2) as pool:
        server = grpc.server(pool)
        server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(
            service, {method: grpc.unary_unary_rpc_method_handler(fan)}),))
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        try:
            # Only replace the physical device discovery step. Invoke a real local gRPC server.
            with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                endpoint = grpc_backend.GrpcEndpoint
                with patch.object(grpc_backend, "GrpcEndpoint", lambda route: endpoint(route, channel)):
                    yield hits
        finally:
            server.stop(0).wait()


def round_trip(args, engine, version, method, request, response):
    from spot import Spot
    from ros_peer import serve
    key = version + ":call:" + method
    api = Spot(version)
    req, res = api.services[method]
    wat = guest(NS, "boston-dynamics-endpoint", b"\0" + api.encode(req, request), b"\0" + api.encode(res, response))
    wasm = args.output / (method.split("/")[-1] + ".wasm")
    subprocess.run(["wat2wasm", "--enable-multi-memory", "-", "-o", wasm], input=wat.encode(), check=True)
    client, peer = socket.socketpair()
    with ThreadPoolExecutor(max_workers=1) as pool, peer, client:
        future = pool.submit(serve, peer, key, os.getuid(), 2097152)
        fd = client.fileno()
        try:
            result = subprocess.run([args.provisioner, args.vm, args.driver, wasm, "success",
                                     "--runtime-" + engine, key], pass_fds=(fd,), timeout=75,
                                    env=dict(os.environ, WROS_TEST_AIMDK_PEER_FD=str(fd)))
        finally:
            client.close()
            future.result(timeout=10)
        result.check_returncode()
    print(engine, key, "passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("vm", "sdk", "driver", "provisioner", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(args.sdk / "platform/boston_dynamics"))
    from orbit_backend import GET_ROBOT, LIST_ROBOTS, LIST_WALKS, PROFILE
    page = {"limit": 1, "offset": 1}
    with orbit_server(args.output) as reads, spot_server() as calls:
        for engine in ("int", "aot"):
            round_trip(args, engine, PROFILE, LIST_ROBOTS, page, {"items": [ROBOT], "page": PAGE})
            round_trip(args, engine, PROFILE, GET_ROBOT, {"id": ROBOT["id"]}, ROBOT)
            round_trip(args, engine, PROFILE, LIST_WALKS, page, {"items": [WALK], "page": PAGE})
            round_trip(args, engine, "spot-sdk@5.2.0", FAN, {"header": {"client_name": "wros"}}, FANS)
        assert len(reads) == 6 and calls == [{"header": {"client_name": "wros"}}] * 2


if __name__ == "__main__":
    main()
