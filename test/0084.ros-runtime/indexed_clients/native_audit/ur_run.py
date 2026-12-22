"""Check ur_rtde Python signatures and execute selected C++ overloads offline."""

import importlib
import importlib.metadata
import os
import subprocess
from pathlib import Path

from evidence import ROOT, SOURCE, check, digest, guard, names, output


def offline():
    root = SOURCE / "ur_rtde@1.6.6"
    out = ROOT / "cpp/ur"
    (out / "ur_rtde").mkdir(parents=True, exist_ok=True)
    (out / "ur_rtde/rtde_export.h").write_text("#define RTDE_EXPORT\n")
    parts = {}
    for name in [*names("universal_robots"), "RTDEControlInterface::verifyValueIsWithin"]:
        owner, fn = name.split("::")
        relative = "src/rtde_" + owner[4:-9].lower() + "_interface.cpp"
        src = (root / relative).read_text()
        token = name + "(" + ("const std::vector<double> &" if fn in ("moveJ", "moveL") else "")
        check(src.count(token) == 1, name)
        pos = src.index(token)
        body = src[src.rindex("\n", 0, pos) + 1 : src.index("\n}", pos) + 2]
        parts[name] = (relative, body)
    (out / "bodies.inc").write_text("\n".join(b for _, b in parts.values()))
    subprocess.run(
        [
            os.environ["CXX"],
            "-O1",
            "-std=c++17",
            "-pthread",
            "-I",
            out,
            "-I",
            ROOT / "tools/usr/include",
            "-I",
            root / "include",
            root / "src/robot_state.cpp",
            Path(__file__).with_name("ur_offline.cpp"),
            "-o",
            out / "probe",
        ],
        check=True,
    )
    marks = subprocess.check_output([out / "probe"], text=True).strip()
    check(marks == "RTDE 54 sends 7 invalid 3 reads 3 missing", marks)
    return {
        n: dict(implementation=f, body_sha256=digest(b.encode()), trace=marks) for n, (f, b) in parts.items()
    }


def run():
    guard()
    version = importlib.metadata.version("ur_rtde")
    check(version == "1.6.6", version)
    modules = {
        "RTDEControlInterface": "rtde_control",
        "RTDEReceiveInterface": "rtde_receive",
        "RTDEIOInterface": "rtde_io",
    }
    results = {}
    cases = offline()
    for name in names("universal_robots"):
        cls, attr = name.split("::")
        mod = importlib.import_module(modules[cls])
        owner = getattr(mod, cls)
        fn = vars(owner)[attr]
        signatures = [
            s.strip() for s in fn.__doc__.splitlines() if attr + "(self: " + mod.__name__ + "." + cls in s
        ]
        check(signatures and fn.__name__ == attr, name)
        results[name] = dict(
            level="rtde",
            **cases[name],
            version=version,
            source=Path(mod.__file__).name,
            module_sha256=digest(Path(mod.__file__).read_bytes()),
            signatures=signatures,
        )
    output("universal_robots", results)


if __name__ == "__main__":
    run()
