"""Independent cursor for expected observation edits, without calling a generated SDK."""

from dataclasses import dataclass
import struct

TYPES = {
    "u8": "B",
    "u16": "H",
    "u32": "I",
    "u64": "Q",
    "i8": "b",
    "i16": "h",
    "i32": "i",
    "i64": "q",
    "bool": "?",
    "f32": "f",
    "f64": "d",
}


@dataclass(frozen=True)
class Edit:
    name: str
    index: int
    bits: int
    value: int
    start: int
    width: int
    expected: bytes


def spans(obs, frame):
    mode = obs["mode"]
    cdr = mode == 1 or (mode == 3 and len(frame) != 32)
    prefix = 4 if cdr else 8 if mode == 2 else 0
    order = "big" if mode == 2 or (cdr and frame[1] == 0) else "little"
    at = prefix
    saved = 0
    fields = []

    def aligned(width):
        return at + (prefix - at) % width if cdr else at

    def size():
        nonlocal at
        at = aligned(4)
        n = int.from_bytes(frame[at : at + 4], order)
        at += 4
        if n > len(frame):
            raise ValueError("unexpected fixture size")
        return n

    for f in obs["fields"]:
        width, count = f["width"], f["repeat"]
        if count == 0:
            count = size()
        elif count == -1:
            count = saved
        elif count < -1:
            count = (len(frame) - at) // width
        if width and count:
            at = aligned(width)
        fields.append((at, count, width))
        if width:
            if f["kind"] == 2:
                saved = int.from_bytes(frame[at : at + 4], order)
            at += count * width
        else:
            for _ in range(count):
                n = size()
                at += n
    if at + (frame[3] if cdr else 0) != len(frame):
        raise ValueError("fixture layout mismatch")
    for r in obs["readings"]:
        start, count, width = fields[r["number"]]
        i = r["example_index"] * r["step"] + r["base"]
        if not 0 <= i < count or not width:
            raise ValueError(r)
        yield start + i * width, width, order


def edits(obs, frame):
    for i, (r, (at, width, order)) in enumerate(zip(obs["readings"], spans(obs, frame), strict=True)):
        # 0 and 1 are valid even for boolean and unsigned fields.
        value = int(not any(frame[at : at + width]))
        b = struct.pack("<" + TYPES[r["field_type"]], value)
        changed = frame[:at] + (b[::-1] if order == "big" else b) + frame[at + width :]
        if changed == frame or len(changed) != len(frame):
            raise ValueError(r)
        yield Edit(r["name"], i, int.from_bytes(b, "little"), value, at, width, changed)
