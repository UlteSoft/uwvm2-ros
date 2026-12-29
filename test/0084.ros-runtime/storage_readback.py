"""Linux paired readback of closed files on a private local test disk.

Sample the buffered view first for each aligned block. Preserve the first
difference before rereading or advising the kernel about cache residency.
No cache flush, block device access, repair or mount operation is used.
"""
import argparse
import ctypes
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import time

BLOCK = 4 << 20


def identity(fd):
    s = os.fstat(fd)
    if not stat.S_ISREG(s.st_mode):
        raise ValueError("expected a regular file")
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def aligned(length):
    page = os.sysconf("SC_PAGESIZE")
    buf = bytearray(length + page)
    start = -ctypes.addressof(ctypes.c_char.from_buffer(buf)) % page
    return memoryview(buf)[start:start+length]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def difference(offset, first, second):
    changes = []
    flips = unequal = 0
    for index, (left, right) in enumerate(zip(first, second)):
        if left != right:
            unequal += 1
            flips += (left ^ right).bit_count()
            if len(changes) < 32:
                changes.append(dict(offset=offset + index, buffered=left, direct=right, xor=left ^ right))
    first_byte = changes[0]["offset"] if changes else offset + min(len(first), len(second))
    return dict(first_byte=first_byte, block_offset=offset, buffered_length=len(first),
                direct_length=len(second), buffered_sha256=sha(first), direct_sha256=sha(second),
                unequal_bytes=unequal + abs(len(first)-len(second)), changed_bits_in_common_range=flips,
                changes=changes)


def save(path, body):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as out:
        out.write(body)
        out.flush()
        os.fsync(out.fileno())


def _preserve(archive, report, *, buffered=None, direct=None):
    if archive is None:
        return
    archive.mkdir(mode=0o700, exist_ok=False)
    save(archive / "first-read.json", json.dumps(report, indent=2).encode())
    if buffered is not None:
        save(archive / "buffered.block", buffered)
        save(archive / "direct.block", direct)
    for directory in (archive, archive.parent):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def compare(path, archive=None, *, expected_sha256=None):
    """Report metadata and digest, or stop at the first difference.

    --archive is opt-in because saved block contents may be sensitive.
    """
    if expected_sha256 is not None and not re.fullmatch("[0-9a-f]{64}", expected_sha256):
        raise ValueError("expected a lowercase SHA-256 digest")
    if archive is not None and os.path.lexists(archive):
        raise ValueError(f"previous readback incident, preserve evidence and use a fresh image: {archive}")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb", buffering=0) as a, \
            os.fdopen(os.open(path, flags | os.O_DIRECT), "rb", buffering=0) as b:
        start = identity(a.fileno())
        if start != identity(b.fileno()):
            raise ValueError("file changed at open")
        target = aligned(BLOCK)
        digest = hashlib.sha256()
        for offset in range(0, start[2], BLOCK):
            expect = min(start[2]-offset, BLOCK)
            cached = os.pread(a.fileno(), expect, offset)
            n = os.preadv(b.fileno(), [target], offset)
            if len(cached) != expect or n != expect or cached != target[:n].tobytes():
                report = difference(offset, cached, target[:n])
                report.update(file=path.name, before=start, after=identity(a.fileno()), unix_ns=time.time_ns())
                _preserve(archive, report, buffered=cached, direct=target[:n])
                raise ValueError(f"storage readback failed: {report}")
            digest.update(cached)
        with os.fdopen(os.open(path, flags), "rb", buffering=0) as c:
            if any(start != identity(f.fileno()) for f in (a,b,c)):
                raise ValueError("file changed during readback")
        result = {"path": path.name, "identity": start, "sha256": digest.hexdigest()}
        if expected_sha256 is not None and expected_sha256 != result["sha256"]:
            report = dict(result, expected_sha256=expected_sha256, unix_ns=time.time_ns())
            _preserve(archive, report)
            raise ValueError(f"independent SHA-256 mismatch: {report}")
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--archive", type=Path, help="new private output directory, only created on failure")
    parser.add_argument("--expected-sha256", help="also require a previously authenticated SHA-256")
    args = parser.parse_args()
    print(json.dumps(compare(args.file, args.archive, expected_sha256=args.expected_sha256)))
