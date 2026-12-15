"""Check a new signed deployment after an offline robot_state Rust rebuild."""
import argparse
import json
from pathlib import Path
import runpy
import sys

from verify_guest_sessions import verify
from verify_guest_storage import verify as storage
from verify_guest_toolchains import read_csv
from verify_industrial_deployment import HOSTS, sha, require


def check(lab, sdk, prior, matrix, batch="relocated", deployer=None):
    require(batch.isascii() and batch.replace("-", "").isalnum(), "expected a local batch name")
    sys.path.insert(0, str(sdk / "platform"))
    inspect = runpy.run_path(str(sdk / "src/compilers/cc/policy/imports.py"))["inspect"]
    kit = lab / "work/restored-robot-state"
    image = kit / "guest.wasm"
    original = json.loads(prior.read_bytes())
    previous = {r["host"]: r for r in original if r["language"] == "rust"}
    require(set(previous) == set(HOSTS), "missing original signed receipts")
    selected = [r for r in read_csv(matrix) if r["platform"] == "robot_state" and r["language"] == "rust"]
    producer = sha(kit / "robot_state/rust/binary/selection.json")
    require(len(selected) == 4 and all(r["compiler_selection_sha256"] == producer for r in selected),
            "restored producer selection")
    target, = (kit / "deployment").iterdir()
    require(sha(target / "bin/uwvm2-ros") == sha(lab / "work/host/armhf/uwvm2-ros"), "restored runtime")
    rows = []
    for host in HOSTS:
        disk = storage(lab / "work", Path(batch, host, "final-fleet-0", "signed.ext4"))
        row, = verify(lab, host, 0, batch, clients=("rust",), deployer=deployer or lab / "work/policy-deploy",
                      inspect=inspect, client_image=image)
        before = previous[host]
        require(row["wasm"] == sha(image) and row["observation"] == before["observation"] and
                row["deployer"] == (sha(deployer / host / "wros-deployer") if deployer else before["deployer"])
                and row["attempt"] != before["attempt"] and
                row["approval"] != before["approval"] and row["manifest"] != before["manifest"],
                "unexpected deployment after offline rebuild")
        row.update(compiler=producer, same_wasm=row["wasm"] == before["wasm"], disk_sha256=disk["sha256"])
        rows.append(row)
    require(len({r["attempt"] for r in rows}) == len(HOSTS), "duplicate deployment attempt")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    for key in ("sdk", "prior", "matrix", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--batch", default="relocated")
    parser.add_argument("--deployer", type=Path, help="new reviewed deployer directory per ABI")
    args = parser.parse_args()
    rows = check(args.lab, args.sdk, args.prior, args.matrix, args.batch, args.deployer)
    args.output.write_text(json.dumps(rows, indent=2) + "\n")
    print("Verified signed deployments after a clean offline installation", len(rows))
