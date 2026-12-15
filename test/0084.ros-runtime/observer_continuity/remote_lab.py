"""Isolated mTLS lab. Explicit empty disk directory only. All listeners and clients use loopback."""
import argparse
import base64
from datetime import datetime, timedelta, timezone
import http.server
import ipaddress
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7
from cryptography.x509.oid import ExtendedKeyUsageOID as EKU, NameOID
from robot_state.delivery import commit, decode
from robot_state.relay_https import Channel, digest, dispatch
from robot_state.renew_publisher import renew
from robot_state.unattended import DeploymentError, encode, ownership, private_read

EST = "/.well-known/est/simplereenroll"
DUTY = "/duty"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
HOST = "127.0.0.1"


def need(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def keypair():
    return ec.generate_private_key(ec.SECP384R1())


def cn(label):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])


def key_write(path, key):
    path.write_bytes(key.private_bytes(Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def issue(issuer, signer, subject, pub, usage=None, hours=72):
    ca = usage is None
    result = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(pub)
              .serial_number(x509.random_serial_number()).not_valid_before(NOW - timedelta(minutes=10))
              .not_valid_after(NOW + timedelta(hours=hours))
              .add_extension(x509.BasicConstraints(ca, 0 if ca else None), critical=True)
              .add_extension(x509.KeyUsage(not ca, False, False, False, False, ca, ca, False, False), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), critical=False)
              .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), critical=False))
    if not ca:
        result = result.add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
    if usage == EKU.SERVER_AUTH:
        san = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(HOST))])
        result = result.add_extension(san, critical=False)
    return result.sign(signer, hashes.SHA384())


def setup(root):
    root.mkdir(mode=0o700)
    for name in ("seen", "issued", "stage", "queue", "receipts"):
        (root / name).mkdir(mode=0o700)
    for label in ("transport", "issuer"):
        key = keypair()
        name = cn("Lab " + label)
        ca = issue(name, key, name, key.public_key())
        (root / (label + ".pem")).write_bytes(ca.public_bytes(Encoding.PEM))
        clients = [("old", EKU.CODE_SIGNING)] if label == "issuer" else [
            ("server", EKU.SERVER_AUTH), ("station", EKU.CLIENT_AUTH), ("inbox", EKU.CLIENT_AUTH)]
        for client, usage in clients:
            private = keypair()
            key_write(root / (client + ".key"), private)
            leaf = issue(name, key, cn(client), private.public_key(), usage, 8 if client == "old" else 24)
            (root / (client + ".pem")).write_bytes(leaf.public_bytes(Encoding.PEM))
        if label == "issuer":
            key_write(root / "issuer.key", key)
            for status in ("current", "revoked", "stale"):
                end = NOW + (timedelta(hours=-1) if status == "stale" else timedelta(hours=30))
                crl = (x509.CertificateRevocationListBuilder().issuer_name(name)
                       .last_update(NOW - timedelta(hours=2)).next_update(end)
                       .add_extension(x509.CRLNumber(1), critical=False))
                if status == "revoked":
                    crl = crl.add_revoked_certificate(x509.RevokedCertificateBuilder()
                        .serial_number(leaf.serial_number).revocation_date(NOW - timedelta(seconds=5)).build())
                (root / (status + ".crl")).write_bytes(crl.sign(key, hashes.SHA384()).public_bytes(Encoding.PEM))


class Receiver(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        root = self.server.root
        op = {EST: "station", DUTY: "inbox"}.get(self.path)
        if not op or self.connection.getpeercert(binary_form=True) != self.server.identities[op]:
            self.send_error(403)
            return
        data = self.rfile.read(int(self.headers["Content-Length"]))
        key = self.headers["Idempotency-Key"]
        fault = private_read(root / "fault").decode()
        if self.path == EST:
            request = base64.b64decode(data, validate=True)
            csr = x509.load_der_x509_csr(request)
            need(key == digest(request) and csr.is_signature_valid and csr.subject == cn("old")
                 and self.headers.get_content_type() == "application/pkcs10"
                 and self.headers["Content-Transfer-Encoding"] == "base64", "bad renewal request")
            ca = self.server.ca
            mode = "bad-" + fault if fault.startswith("bad-") else "normal"
            archive = root / "issued" / (key + "-" + mode)
            if not archive.is_file():
                pub = keypair().public_key() if fault == "bad-key" else csr.public_key()
                identity = cn("wrong") if fault == "bad-subject" else csr.subject
                eku = EKU.CLIENT_AUTH if fault == "bad-role" else EKU.CODE_SIGNING
                cert = issue(ca.subject, self.server.ca_key, identity, pub, eku, 3 if fault == "bad-expiry" else 24)
                if fault == "bad-ca":
                    cert = issue(ca.subject, keypair(), identity, pub, eku, 24)
                with ownership(archive.parent) as fd:
                    commit(archive.parent, fd, archive.name, pkcs7.serialize_certificates([cert, ca], Encoding.DER))
            reply = base64.b64encode(private_read(archive))
            mime = "application/pkcs7-mime; smime-type=certs-only"
        else:
            event = decode(data)
            need(event["event"] == "FAIL" and key == event["event_id"] and encode(event) == data,
                 "wrong delivery request")
            with ownership(root / "seen") as fd:
                commit(root / "seen", fd, key + ".json", data)
            reply = encode(dict(schema="wros-duty-ack/1", event_id=key,
                                sha256="0"*64 if fault == "wrong-ack" else digest(data)))
            mime = "application/json"
        with (root / "requests").open("ab") as stream:
            stream.write(encode(dict(op=op, key=key, fault=fault)) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        if fault == "lost-ack":
            self.close_connection = True
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        if self.path == EST:
            self.send_header("Content-Transfer-Encoding", "base64")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


def serve(root):
    with http.server.HTTPServer((HOST, 0), Receiver) as server:
        server.root = root
        server.ca = x509.load_pem_x509_certificate(private_read(root / "issuer.pem"))
        server.ca_key = serialization.load_pem_private_key(private_read(root / "issuer.key"), None)
        server.identities = {name: x509.load_pem_x509_certificate(private_read(root / (name + ".pem")))
                             .public_bytes(Encoding.DER) for name in ("station", "inbox")}
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(root / "server.pem", root / "server.key")
        ctx.load_verify_locations(root / "transport.pem")
        ctx.verify_mode = ssl.CERT_REQUIRED
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        print(server.server_port, flush=True)
        server.serve_forever()


def exercise(root, url, records):
    errors = []

    def channel(path, client, trust="transport", host=HOST):
        return Channel(url.replace(HOST, host) + path, root / (trust + ".pem"), root / (client + ".pem"),
                       root / (client + ".key"))

    def mode(value):
        (root / "fault").write_text(value)

    def reject(name, operation):
        try:
            operation()
        except (InvalidSignature, OSError, ValueError, DeploymentError, http.client.HTTPException):
            errors.append(name)
            return
        raise RuntimeError("accepted " + name)

    station, inbox = channel(EST, "station"), channel(DUTY, "inbox")
    stage = root / "stage"

    def enroll(signer=station, folder=stage, crl="current", before=36000):
        return renew(signer, folder, root / "old.pem", root / "issuer.pem", root / (crl + ".crl"), before)

    mode("normal")
    need(enroll(before=1)["status"] == "not_due" and not list(stage.iterdir()), "early renewal")
    for name in ("stale", "revoked"):
        reject(name, lambda: enroll(crl=name))
    for name in ("bad-key", "bad-subject", "bad-role", "bad-expiry", "bad-ca", "untrusted", "wrong-peer",
                 "wrong-host"):
        folder = root / name
        folder.mkdir()
        mode(name)
        test = {"untrusted": lambda: channel(EST, "station", trust="issuer"),
                "wrong-peer": lambda: channel(EST, "inbox"),
                "wrong-host": lambda: channel(EST, "station", host="localhost")}.get(name, lambda: station)
        reject(name, lambda: enroll(test(), folder))
        need(not list(folder.glob("*/ready.json")), "untrusted certificate became ready")
    mode("lost-ack")
    reject("lost-renewal-response", enroll)
    need(not list(stage.glob("*/ready.json")), "unacknowledged release")
    mode("normal")
    result = enroll()
    ready = result["candidate"]
    need(result == enroll() and result["status"] == "staged", "duplicate publisher")
    job = stage / ready["previous"]
    need(private_read(job / "ready.json") == encode(ready), "incomplete renewal")
    need(digest(private_read(job / "publisher.pem")) == ready["certificate_pem"], "wrong staged certificate")
    queue, receipts = root / "queue", root / "receipts"

    def send(client=inbox):
        return dispatch(client, queue, receipts)

    with ownership(queue) as fd:
        commit(queue, fd, records[0].name, private_read(records[0]))
    reject("wrong-recipient", lambda: send(channel(DUTY, "station")))
    for name in ("lost-ack", "wrong-ack"):
        mode(name)
        reject(name, send)
        need(not list(receipts.iterdir()) and len(list((root / "seen").iterdir())) == 1, "duplicate or false ACK")
    mode("normal")
    with ownership(queue) as fd:
        for path in records[1:]:
            commit(queue, fd, path.name, private_read(path))
    sent = send()
    need(sent["acknowledged"] == len(records) == len(list((root / "seen").iterdir())), "missing delivery")
    need(send()["previously_acknowledged"] == len(records), "missing receipt")
    reject("changed-destination", lambda: send(channel("/another", "inbox")))
    for path in records:
        need(private_read(path) == private_read(queue / path.name) == private_read(root / "seen" / path.name),
             "message changed")
    requests = [json.loads(line) for line in private_read(root / "requests").splitlines()]
    need([r["fault"] for r in requests if r["key"] == ready["csr"]] == ["lost-ack", "normal"], "CSR retry")
    need(sum(r["op"] == "inbox" for r in requests) == len(records) + 2, "unexpected retry count")
    return dict(renewal=result, refused=errors, receipts=[json.loads(private_read(receipts / path.name))
                for path in records], requests=requests)


def run(root, records):
    os.umask(0o077)
    setup(root)
    with subprocess.Popen([sys.executable, "-B", __file__, str(root), "--server"], stdout=subprocess.PIPE) as job:
        try:
            port = int(job.stdout.readline())
            result = exercise(root, f"https://{HOST}:{port}", records)
        finally:
            job.terminate()
            job.wait()
    (root / "report.json").write_bytes(encode(result))
    print("PASS", len(result["receipts"]), "alerts", len(result["refused"]), "rejections", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("--server", action="store_true")
    parser.add_argument("--records", type=Path, nargs="+")
    args = parser.parse_args()
    with ownership(args.lab.parent, inspect_only=True):
        if args.server:
            serve(args.lab)
        elif args.records:
            run(args.lab, args.records)
        else:
            parser.error("need --records")
