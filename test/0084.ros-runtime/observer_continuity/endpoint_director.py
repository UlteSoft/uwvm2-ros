"""PID 1 test guest only. Emulate two sites with separate identities on loopback."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

sys.path[:0] = ["/work", "/opt/wros/sdk/platform"]
from system_manager import B, validate_boot, check, ready


def provision(config, directory, uid, gid, copies, environment):
    config.mkdir(mode=0o700, parents=True)
    for name, source in copies.items():
        (config/name).write_bytes(source.read_bytes())
        os.chown(config/name, uid, gid)
    (config/"endpoint.env").write_text(environment)
    os.chown(config, uid, gid)
    directory.mkdir(mode=0o700, parents=True)
    os.chown(directory, uid, gid)


def exercise():
    from robot_state.tests import remote_lab
    os.umask(0o077)
    lab = Path("/run/staging/receiver")
    remote_lab.setup(lab)
    (lab/"fault").write_text("lost-ack")
    with subprocess.Popen([sys.executable, "-IB", "-c",
                           "import sys;sys.path.insert(0,'/opt/wros/sdk/platform');"
                           "from robot_state.tests.remote_lab import serve,Path;serve(Path('/run/staging/receiver'))"],
                          stdout=subprocess.PIPE) as job:
        try:
            url = "https://127.0.0.1:" + str(int(job.stdout.readline()))
            stage = Path("/var/lib/wros/publisher")
            inbox = Path("/var/lib/wros/inbox")
            def client(name):
                return {"client.key": lab/(name+".key"), "client.pem": lab/(name+".pem"),
                        "transport.pem": lab/"transport.pem"}

            provision(Path("/etc/wros/publisher"), stage, 24006, 24006,
                      dict(client("station"), **{"current.pem": lab/"old.pem", "issuer.pem": lab/"issuer.pem",
                                                "issuer.crl": lab/"current.crl"}),
                      "WROS_EST_URL=" + url + remote_lab.EST + "\nWROS_RENEW_BEFORE=36000\n")
            provision(Path("/etc/wros/duty"), inbox, 24005, 24004, client("inbox"),
                      "WROS_DUTY_URL=" + url + remote_lab.DUTY + "\n")
            for folder in ("queue", "receipts"):
                (inbox/folder).mkdir(mode=0o700)
                os.chown(inbox/folder, 24005, 24004)
            records = sorted(Path("/work/records").iterdir())
            check(records, "missing real inbox events")
            for record in records:
                path = inbox/"queue"/record.name
                path.write_bytes(record.read_bytes())
                os.chown(path, 24005, 24004)
            ready()
            resumed = False
            for _ in range(3600):  # PID 1 fixture budget only
                time.sleep(.25)
                check(job.poll() is None, "test server exited")
                if not (lab/"requests").exists():
                    continue
                rows = [json.loads(line) for line in (lab/"requests").read_text().splitlines()]
                if not resumed:
                    if len(list((lab/"seen").iterdir())) < len(records) or not any(r["op"] == "station" for r in rows):
                        continue
                    check(not list((inbox/"receipts").iterdir()) and not list(stage.glob("*/ready.json")),
                          "receipt before confirmation")
                    (lab/"next").write_text("normal")
                    os.replace(lab/"next", lab/"fault")
                    resumed = True
                    continue
                candidates = list(stage.glob("*/ready.json"))
                if not candidates or len(list((inbox/"receipts").iterdir())) < len(records):
                    continue
                candidate, = candidates
                body = json.loads(candidate.read_bytes())
                check(candidate.stat().st_uid == 24006 and
                      body["certificate_pem"] == sha256((candidate.parent/"publisher.pem").read_bytes()).hexdigest(),
                      "wrong issuer output or identity")
                hashes = {}
                for record in records:
                    ack_path = inbox/"receipts"/record.name
                    ack = json.loads(ack_path.read_bytes())["ack"]
                    hashes[record.stem] = sha256(record.read_bytes()).hexdigest()
                    check(ack_path.stat().st_uid == 24005 and (lab/"seen"/record.name).read_bytes() == record.read_bytes()
                          and ack == dict(schema="wros-duty-ack/1", event_id=record.stem, sha256=hashes[record.stem]),
                          "delivery mismatch")
                for key in [*hashes, body["csr"]]:
                    attempts = [row["fault"] for row in rows if row["key"] == key]
                    check(attempts[0] == "lost-ack" and attempts[-1] == "normal", "missing automatic retry")
                check(len(list((lab/"issued").iterdir())) == 1 and len(list((lab/"seen").iterdir())) == len(records),
                      "retry duplicated the operation")
                # Let both oneshot units report success before powering down the guest.
                for _ in range(120):
                    if all('"'+k+'"' in Path("/run/results.log").read_text() for k in ("staged", "acknowledged")):
                        print("TIMERS_PASS", json.dumps(dict(candidate=body, events=hashes, attempts=rows)), flush=True)
                        return
                    time.sleep(.25)
                raise RuntimeError("missing unit completion")
            raise RuntimeError("test timer budget exhausted")
        finally:
            job.terminate()
            job.wait()


if __name__ == "__main__":
    validate_boot(startup=True)
    try:
        exercise()
        validate_boot()
        os.sync()
        print("CONTINUITY_PASS 7", flush=True)
    except Exception:
        traceback.print_exc()
        print("CONTINUITY_FAILED", flush=True)
    os.execl(B, B, "poweroff", "-f")
