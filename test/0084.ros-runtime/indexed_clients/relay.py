"""Exercise SDK carriers with a real Wasm caller and real VM status replies."""

import os
import selectors
import struct
import subprocess
from pathlib import Path

from run_ros_memory_types import CHECK, Memory, compile_guest
from run_ros_sdk_matrix import flags


def verify_output(out):
    if not __debug__:
        raise RuntimeError("these tests require assertions")
    scratch = (Path(__file__).resolve().parents[3] / ".tmp").resolve()
    if not out.is_relative_to(scratch) or not Path(os.environ["TMPDIR"]).resolve().is_relative_to(scratch):
        raise RuntimeError("output and TMPDIR must be inside the VM project's .tmp")
    if subprocess.check_output(["stat", "-fc", "%T", scratch], text=True).strip() in ("tmpfs", "ramfs"):
        raise RuntimeError("disk-backed storage required")


MODULE = "uwvm_ros_v2.platform_extension.abb.v1"
OP = "abb.wire.encode"
HI = 1 << 48
CASES = [
    (1, 0, 256, 12, 1024, 256, 2048),
    (1, 1, HI + 256, 12, HI + 1024, 256, HI + 2048),
    (1, 2, 256, 12, 1024, 256, 2048),
    (1, 3, 256, 12, 1024, 256, 2048),
    (1, 2, HI + 256, 12, 1024, 256, 2048),
    (1, 2, 65530, 12, 1024, 256, 2048),
    (1, 1, HI + 256, 12, HI + 1024, 256, HI + 65532),
    (1, 1, HI + 256, 12, HI + 65530, 256, HI + 2048),
]
EXPECTED = [0, 0, 0, 22, 22, 22, 22, 22]
assert len(EXPECTED) == len(CASES)
WASI = [
    "--wasip1-single-create",
    "main",
    "--wasip1-single-enable",
    "main",
    "--wasip1-single-noinherit-system-environment",
    "main",
    "--wasip1-single-interface",
    "main",
    "fd_read",
    "allow",
    "--wasip1-single-interface",
    "main",
    "fd_write",
    "allow",
    "--wasip1-single-grant",
    "main",
    "stdin.read",
    "--wasip1-single-grant",
    "main",
    "stdout.write",
]


def platform_cases(entry):
    if entry is None:
        return CASES
    sample = entry["wire_sample"]
    n = len(bytes.fromhex(sample["guest_hex"]))
    return [
        (
            sample["type_id"],
            m,
            src if (src & 65535) != 65530 else 65536,
            n,
            dst if (dst & 65535) != 65530 else HI + 65536,
            512,
            written,
        )
        for _, m, src, _, dst, _, written in CASES
    ]


def operation(entry):
    return entry["ident"] + "." + entry["encode_fn"] if entry else OP


def chunks(payload, start):
    for width in (8, 4, 2, 1):
        while len(payload) >= width:
            yield width, start, int.from_bytes(payload[:width], "little")
            start += width
            payload = payload[width:]


def generate(sdk, folder, repeats=1, entry=None, *, captured=None):
    folder.mkdir(parents=True, exist_ok=True)
    memories = [Memory(32), Memory(64, 16, True, True, True), Memory(32, custom=True)]
    name = entry["platform"] if entry else "abb"
    module = entry["extension_module"] if entry else MODULE
    op = entry["encode_fn"] if entry else "wire.encode"
    inp = (sdk / "include/u2rosv2/platform" / name / "wat/robot.wat").read_text()
    (enc,) = [s for s in inp.splitlines() if f'(import "{module}" "{op}"' in s]
    contents, checks = [], []
    for i, m in enumerate(memories):
        ptr = lambda off, m=m: f"(i{m.width}.const {off})"
        if entry:
            sample = entry["wire_sample"]
            row, wire = (bytes.fromhex(sample[k + "_hex"]) for k in ("guest", "wire"))
            if not (0 < len(row) <= 512 and 0 < len(wire) <= 512):
                raise ValueError("sample exceeds staging area")
        else:
            row = wire = struct.pack("<fff", 1 + i, 2 + i, 3 + i)
        selected = f"(i32.eq (local.get $index) (i32.const {i}))"
        ok = f"(i32.and {selected} (i32.eqz (local.get $status)))"
        # Poison all other inputs. Check the exact result in the selected
        # memory and unchanged output in the two other memories.
        for size, off, v in chunks(row, 256):
            tp = "i64" if size == 8 else "i32"
            end = "" if size >= 4 else str(8 * size)
            contents.append(
                f"({tp}.store{end} {i} {ptr(off)} (select ({tp}.const {v}) ({tp}.const -1) {selected}))"
            )
        for size, off, v in [*chunks(wire, 1024), (8, 2048, len(wire))]:
            tp = "i64" if size == 8 else "i32"
            end = "" if size >= 4 else str(8 * size)
            load = end + "_u" if end else ""
            contents.append(f"({tp}.store{end} {i} {ptr(off)} ({tp}.const 0))")
            checks.append(
                f"(call $check ({tp}.eq ({tp}.load{load} {i} {ptr(off)}) (select ({tp}.const {v}) ({tp}.const 0) {ok})))"
            )
        for off in (1016, 1024 + len(wire), 2056, 65528):
            contents.append(f"(i64.store {i} {ptr(off)} (i64.const -1))")
            checks.append(f"(call $check (i64.eq (i64.load {i} {ptr(off)}) (i64.const -1)))")
    # Live callers use WASI streams. Cross-architecture replay embeds the
    # captured words outside all I/O spans, retaining the exact same checks.
    imports = """    (import "wasi_snapshot_preview1" "fd_read" (func $read (param i32 i32 i32 i32) (result i32)))
    (import "wasi_snapshot_preview1" "fd_write" (func $write (param i32 i32 i32 i32) (result i32)))"""
    read = """      (i32.store (i32.const 0)(i32.const 32))
      (i32.store (i32.const 4)(i32.const 52))
      (call $check (i32.eqz (call $read (i32.const 0)(i32.const 0)(i32.const 1)(i32.const 8))))
      (call $check (i32.eq (i32.load (i32.const 8))(i32.const 52)))"""
    write = """      (i32.store (i32.const 16) (local.get $status))
      (i32.store (i32.const 0)(i32.const 16))
      (i32.store (i32.const 4)(i32.const 4))
      (call $check (i32.eqz (call $write (i32.const 1)(i32.const 0)(i32.const 1)(i32.const 8))))
      (call $check (i32.eq (i32.load (i32.const 8))(i32.const 4)))"""
    data = ""
    if captured is not None:
        if not captured or len(captured) * 56 > 65528 - 8192:
            raise ValueError("carrier table size")
        payload = b"".join(struct.pack("<QI5QI", *args, code) for args, code in captured)
        escaped = "".join(f"\\{b:02x}" for b in payload)
        imports = ""
        repeats = len(captured)
        data = f"""(global $cursor (mut i32) (i32.const 8192))
        (data (i32.const 8192) "{escaped}")"""
        read = """(memory.copy (i32.const 32) (global.get $cursor) (i32.const 52))"""
        write = """(call $check (i32.eq (local.get $status) (i32.load offset=52 (global.get $cursor))))
        (global.set $cursor (i32.add (global.get $cursor) (i32.const 56)))"""
    wat = f"""(module
    {enc}
{imports}
    {" ".join(m.wat(i) for i, m in enumerate(memories))}
    {CHECK}{data}
    (func (export "_start") (local $n i32)
      (local.set $n (i32.const {repeats}))
      (loop $next (call $record)
        (br_if $next (local.tee $n (i32.sub (local.get $n) (i32.const 1))))))
    (func $record (local $index i32) (local $status i32)
{read}
      (local.set $index (i32.load (i32.const 40)))
      {" ".join(contents)}
      (local.set $status (call $ext_encode (i64.load (i32.const 32))(local.get $index)
        (i64.load (i32.const 44))(i64.load (i32.const 52))(i64.load (i32.const 60))
        (i64.load (i32.const 68))(i64.load (i32.const 76))))
      {" ".join(checks)}
{write}))"""
    binary = folder / "relay.wasm"
    compile_guest(binary, wat, memories)
    return binary


def invoke(vm, binary, engine, words, module=MODULE):
    args = flags(module, str(binary), engine)
    result = subprocess.run(
        [vm, *args[:-2], *WASI, *args[-2:]],
        check=False,
        capture_output=True,
        input=struct.pack("<QI5Q", *words),
        timeout=60,
    )
    if result.returncode or len(result.stdout) != 4:
        raise RuntimeError((words, result.returncode, result.stdout, result.stderr[-1200:]))
    return struct.unpack("<I", result.stdout)[0]


def serve(argv, env, folder, vm, binary, engine, dispatch=invoke, logdir=None, entry=None):
    output = []
    with (
        ((logdir or folder) / (engine + ".stderr")).open("wb") as log,
        subprocess.Popen(
            argv, cwd=folder, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log
        ) as proc,
    ):
        try:
            for want, rc in zip(platform_cases(entry), EXPECTED):
                with selectors.DefaultSelector() as s:
                    s.register(proc.stdout, selectors.EVENT_READ)
                    if not s.select(45):
                        raise TimeoutError(argv)
                line = proc.stdout.readline(300).decode().strip().split()
                if not line or line[0] != operation(entry):
                    raise ValueError((argv, line))
                actual = tuple(map(int, line[1:]))
                if want != actual:
                    raise ValueError((argv, actual, want))
                code = (
                    dispatch(vm, binary, engine, actual, entry["extension_module"])
                    if entry
                    else dispatch(vm, binary, engine, actual)
                )
                if code != rc:
                    raise ValueError((argv, actual, code, rc))
                output.append({"args": actual, "code": code})
                proc.stdin.write(f"{code}\n".encode())
                proc.stdin.flush()
            proc.stdin.close()
            if proc.wait(timeout=45) != 0 or proc.stdout.read():
                raise RuntimeError(argv)
        finally:
            if proc.poll() is None:
                proc.kill()
    return output


def serve_streamed(clients, vm, binary, engine, entry):
    """Feed one platform and engine. Each client still waits for the VM's actual response."""
    if not clients:
        raise ValueError("no clients")
    module = entry["extension_module"]
    args = flags(module, str(binary), engine)
    command = [vm, *args[:-2], *WASI, *args[-2:]]
    logdir = clients[0][2] if len(clients) == 1 else binary.parent
    with (logdir / (engine + ".vm.stderr")).open("wb") as errors, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, bufsize=0
    ) as child, selectors.DefaultSelector() as ready:
        ready.register(child.stdout, selectors.EVENT_READ)

        def exchange(runtime, guest, mode, words, target):
            if (runtime, guest, mode, target) != (vm, binary, engine, module):
                raise ValueError("stream is bound to a different runtime or platform")
            request = struct.pack("<QI5Q", *words)
            if child.stdin.write(request) != len(request):
                raise RuntimeError("short relay request")
            if not ready.select(120):
                raise TimeoutError((module, engine, words))
            reply = child.stdout.read(4)
            if len(reply) != 4:
                raise RuntimeError((module, engine, "short response", reply))
            return struct.unpack("<I", reply)[0]

        try:
            outputs = [serve(argv, env, folder, vm, binary, engine, dispatch=exchange, entry=entry)
                       for argv, env, folder in clients]
            child.stdin.close()
            if child.wait(timeout=60) or child.stdout.read():
                raise RuntimeError((module, engine, "incomplete or extra VM output"))
            return outputs
        finally:
            if child.poll() is None:
                child.kill()
