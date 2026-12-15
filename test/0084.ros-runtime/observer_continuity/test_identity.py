"""Guest-only UID transition for a root user manager with no system manager.

The site units use User and Group directly with systemd in system mode.
This adapter is staged only in the isolated test guest. Never run on a host.
"""
import os
from pathlib import Path
import sys


def main():
    if not Path("/work/test_identity.py").samefile(__file__) or not Path("/work/rotation.pin").is_file():
        raise RuntimeError("isolated guest required")
    identity = int(sys.argv[1])
    if identity not in (24004, 24005) or sys.argv[2:5] != ["/usr/bin/python3", "-IBS",
                                                          "/opt/wros/sdk/platform/robot_state/delivery_service.py"]:
        raise RuntimeError("unexpected test identity or command")
    target = os.environ["NOTIFY_SOCKET"]
    if not target.startswith("@"):
        address = Path(target)
        if not address.is_relative_to("/run/u") or not address.is_socket():
            raise RuntimeError("unexpected guest notify socket")
        for directory in [Path("/run/u"), address.parent]:
            os.chown(directory, 0, 24004)
            directory.chmod(0o710)
        os.chown(address, 0, 24004)
        address.chmod(0o620)
    os.setgroups([])
    os.setgid(24004)
    os.setuid(identity)
    os.execv(sys.argv[2], sys.argv[2:])


if __name__ == "__main__":
    main()
