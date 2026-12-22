"""Materialise the exact offline vendor libraries in the test workspace only."""

import json
import os
import tarfile
from pathlib import Path

from evidence import ROOT, check, digest, guard

DRFL = "drfl-v3@1.33.5"
JACO = "jaco-v1.2.1@1.2.1"
SRC = json.loads(Path(__file__).with_name("sources.json").read_bytes())["archives"]
VENDOR = ROOT / "objects"
LAYERS = {"usbcomm": "USBComm", "usbcommand": "USBCommand", "ethcommand": "EthCommand", "ethcomm": "EthComm"}
NAMES = {
    DRFL: {
        "library/Linux/64bits/amd64/26.04/" + s: s
        for s in ("libDRFL.a", "libPocoNet.so.112", "libPocoFoundation.so.112")
    },
    JACO: {f"kinova_driver/lib/x86_64-linux-gnu/{s}LayerUbuntu.so": f"{key}.so" for key, s in LAYERS.items()},
}


def stage():
    guard()
    VENDOR.mkdir(exist_ok=True)
    pins = {}
    for tag, wanted in NAMES.items():
        archive = Path(
            os.environ.get("VENDOR_PACKAGES", Path(os.environ["Z"]) / "native-plus/pinned-libraries")
        ) / (tag + ".tgz")
        check(digest(archive.read_bytes()) == SRC[tag]["sha256"], tag)
        with tarfile.open(archive, "r:gz") as stream:
            for entry in stream:
                name = entry.name.split("/", 1)[-1]
                if name not in wanted:
                    continue
                out = VENDOR / wanted[name]
                check(entry.isfile() and not out.is_symlink() and out.name not in pins, name)
                out.write_bytes(stream.extractfile(entry).read())
                pins[out.name] = digest(out.read_bytes())
    check(
        set(pins) == set(n for names in NAMES.values() for n in names.values()), "vendor objects incomplete"
    )
    # The command layer resolves the original communications library by name.
    for key, name in LAYERS.items():
        alias = VENDOR / (name + "LayerUbuntu.so")
        if not alias.exists():
            alias.symlink_to(key + ".so")
        check(alias.resolve() == VENDOR / (key + ".so"), alias)
    (ROOT / "objects.json").write_text(json.dumps(pins, sort_keys=True) + "\n")


if __name__ == "__main__":
    stage()
