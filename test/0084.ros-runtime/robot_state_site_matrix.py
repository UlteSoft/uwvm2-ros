"""Exercise prebuilt one-shot SDK clients with a fresh observation and no deadline.

Use --frontends with LANG-PROFILE-TARGET.wasm builds of examples/site_probe.c
and --rust with PROFILE-TARGET.wasm builds of examples/site_probe.rs. The
profile token is the uppercase SDK constant without WROS_STATE_. No external
robot or ROS network is connected. Set PYTHONPATH to SDK/platform.
"""
import argparse
import hashlib
import json
from pathlib import Path

from check_robot_release import Peer, changed, TEST_MARKERS
from robot_state import RobotState
from robot_state_abi import attach
from robot_state_digit_stream import trajectory
from verify_industrial_deployment import PROFILES, TARGETS, sha


def run(args):
    for profile in PROFILES:
        api = RobotState(profile + "@1.0.0")
        token = profile.replace("-", "_").upper()
        if profile == "agility-digit-site-full":
            sample = trajectory(args.digit, api)[-1]
        else:
            sample = changed(api, (args.samples / (profile + ".bin")).read_bytes())
        for target in TARGETS:
            name = token + "-" + target + ".wasm"
            guest = args.rust / name if args.language == "rust" else args.frontends / (args.language + "-" + name)
            data = guest.read_bytes()
            if any(marker in data for marker in TEST_MARKERS):
                raise ValueError("test marker in one-shot guest")
            for mode in ("int", "aot"):
                peer = Peer(sample)
                attach(args.host, guest, api, mode, peer)
                if peer.reads != 1:
                    raise ValueError("expected exactly one successful observation")
                print(json.dumps(dict(host=args.host.name, language=args.language, profile=profile, target=target,
                                      engine=mode, packet=hashlib.sha256(sample).hexdigest(),
                                      guest=sha(guest))), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("frontends", "rust", "digit", "samples", "host"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--language", choices=("c", "c++", "objective-c", "objective-c++", "rust"), required=True)
    run(parser.parse_args())
