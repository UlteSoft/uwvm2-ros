"""Create a regular disk-backed ext4 guest root with root-owned fixture files."""

import os
import stat
import subprocess
import tarfile
from pathlib import Path


def make(image, files, directories, *, file_modes=None):
    file_modes = file_modes or {}
    modes = {"work": 0o1777}
    names = set(directories) | {"dev", "work"}
    for name in files:
        names.update(p.as_posix() for p in Path(name).parents if p.as_posix() != ".")
    total = sum(p.lstat().st_size for p in files.values())
    size = (total + max(80 << 20, total // 3) + (4 << 20) - 1) // (4 << 20) * (4 << 20)
    partial = image.with_suffix(".partial-ext4")
    with partial.open("wb") as f:
        f.truncate(size)
    proc = subprocess.Popen(
        [
            "/usr/sbin/mke2fs",
            "-q",
            "-F",
            "-t",
            "ext4",
            "-m",
            "0",
            "-E",
            "root_owner=0:0,lazy_itable_init=0,lazy_journal_init=0",
            "-d",
            "-",
            str(partial),
        ],
        stdin=subprocess.PIPE,
    )
    try:
        with tarfile.open(fileobj=proc.stdin, mode="w|") as tar:

            def entry(name, kind, mode):
                obj = tarfile.TarInfo(name)
                obj.type = kind
                obj.uid = obj.gid = 0
                obj.mode = mode
                obj.mtime = 0
                return obj

            for d in sorted(names, key=lambda d: (d.count("/"), d)):
                tar.addfile(entry(d, tarfile.DIRTYPE, modes.get(d, 0o755)))
            for name, path in sorted(files.items()):
                st = path.lstat()
                if path.is_symlink():
                    ent = entry(name, tarfile.SYMTYPE, 0o777)
                    ent.linkname = os.readlink(path)
                    tar.addfile(ent)
                else:
                    assert stat.S_ISREG(st.st_mode)
                    ent = entry(name, tarfile.REGTYPE, file_modes.get(name, stat.S_IMODE(st.st_mode)))
                    ent.size = st.st_size
                    with path.open("rb") as src:
                        tar.addfile(ent, src)
            for name, major, minor in [
                ("console", 5, 1),
                ("null", 1, 3),
                ("zero", 1, 5),
                ("full", 1, 7),
                ("random", 1, 8),
                ("urandom", 1, 9),
                ("tty", 5, 0),
            ]:
                ent = entry("dev/" + name, tarfile.CHRTYPE, 0o600 if name == "console" else 0o666)
                ent.devmajor = major
                ent.devminor = minor
                tar.addfile(ent)
    finally:
        proc.stdin.close()
    if proc.wait():
        raise RuntimeError("mke2fs could not create the guest root disk")
    subprocess.run(
        ["/usr/sbin/e2fsck", "-fn", partial],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    os.replace(partial, image)


def disk_drive(image, abi, *, direct_io=False):
    # Use a fresh raw ext4 file for each test.
    assert Path(os.environ["TMPDIR"]).stat().st_dev == image.stat().st_dev
    # QEMU cache=none uses direct I/O while retaining guest flushes.
    # Preserve the default storage path for unrelated guests.
    cache = ",cache=none" if direct_io else ""
    return [
        "-drive",
        "file=" + str(image) + ",if=none,id=root,format=raw" + cache,
        "-device",
        ("virtio-blk-pci" if abi == "x86_64" else "virtio-blk-device") + ",drive=root",
    ]
