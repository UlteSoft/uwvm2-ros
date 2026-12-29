"""Reject incomplete runner settings before queuing any self-hosted work."""
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import sys


PRIMARY = dict(name="Linux x86_64 release candidate", machine="x86_64",
               label="ros-x86_64-cgroup64", admission="ROS_X86_64_ADMISSION",
               llvm="ROS_X86_64_LLVM23_PREFIX")
ARM = dict(name="Linux AArch64 qualification candidate", machine="aarch64",
           label="ros-aarch64-cgroup64", admission="ROS_AARCH64_ADMISSION",
           llvm="ROS_AARCH64_LLVM23_PREFIX")


def path_issue(value):
    if not value or not value.strip():
        return "missing"
    path = PurePosixPath(value)
    if (path.anchor != "/" or not path.name or ".." in path.parts or
            value != value.strip() or not value.isprintable()):
        return "expected an absolute Linux path without traversal or control characters"
    return None


def select(mode, settings):
    """Validate only the requested targets. Never export runner paths to job outputs."""
    rows = [PRIMARY, ARM] if mode == "full" else [PRIMARY]
    errors = []
    for row in rows:
        if mode == "distro":
            label, keys = "ros-sdk / ros-cgroup64", [row["admission"], "PROFILE_LIST"]
        else:
            label, keys = row["label"], [row["admission"], row["llvm"]]
        for key in keys:
            error = path_issue(settings.get(key))
            if error:
                errors.append(f"{label} / {key} — {error}")
    if errors:
        raise ValueError("\n".join(errors))
    return {"include": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("primary", "full", "upstream", "distro"))
    args = parser.parse_args()
    try:
        matrix = select(args.mode, os.environ)
    except ValueError as error:
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            print("## BLOCKED — self-hosted runner configuration\n", file=summary)
            for reason in str(error).splitlines():
                print(f"- {reason}", file=summary)
                print(f"::error title=Runner admission blocked::{reason}", file=sys.stderr)
            print("\nRegister the matching Linux runner and configure the reviewed paths. "
                  "The runner must still pass toolchain, lease and live cgroup checks.", file=summary)
        return 1
    if args.mode in ("primary", "full"):
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            print("matrix=" + json.dumps(matrix, separators=(",", ":")), file=output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
