"""Compare original pymycobot calls with the SDK's actual site worker, stopping before IO."""

import ast
import asyncio
import copy
import importlib
import inspect
import io
import json
import logging
import os
import signal
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import RLock
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import disconnected
from elephant_contracts import RELEASE, declarations, local_broker, parameters
from evidence import SDK, SITE, check, digest, guard, names, output

PACKAGE = Path(os.environ["Z"]) / "vendor-deps/pymycobot"
PROFILE = json.loads((SITE / "elephant/native_api.json").read_bytes())[RELEASE]
with local_broker(SDK) as (_api, _broker):
    METHODS = {name: _api.native_method(name) for name in PROFILE["methods"]}
logging.disable(logging.CRITICAL)


def original():
    mod = ModuleType("pymycobot")
    mod.__path__ = [str(PACKAGE)]
    sys.modules["pymycobot"] = mod
    from pymycobot.common import DataProcessor
    from pymycobot.error import calibration_parameters
    from pymycobot.Interface import MyBuddyCommandGenerator
    from pymycobot.mycobot import MyCobot

    mod.MyCobot = MyCobot
    gpio = ModuleType("RPi.GPIO")
    gpio.BCM = 11
    gpio.OUT = 0
    gpio.IN = 1
    gpio.HIGH = 1
    gpio.LOW = 0
    rpi = ModuleType("RPi")
    rpi.GPIO = gpio
    sys.modules["RPi"] = rpi
    sys.modules["RPi.GPIO"] = gpio
    classes = {}
    for model, spec in PROFILE["models"].items():
        source = PACKAGE / (spec["module"].split(".")[-1] + ".py")
        check(digest(source.read_bytes().replace(b"\r\n", b"\n")) == spec["text_sha256"], model)
        # The process-wide semaphore in elephantrobot.py is replaced by a local lock.
        with patch("multiprocessing.Lock", RLock):
            impl = (
                disconnected.phoenix(source, spec["module"], crc16)
                if model == "Phoenix"
                else importlib.import_module(spec["module"])
            )
        check(Path(impl.__file__).resolve() == source, model)
        classes[model] = getattr(impl, model)

    # Advance the virtual motion timer deterministically with no wall delay.
    class Clock:
        now = 0

        def time(self):
            self.now += 1
            return self.now

        def sleep(self, _):
            pass

    sys.modules["pymycobot.myagv"].time = Clock()
    for module in list(sys.modules.values()):
        if getattr(module, "__name__", "").startswith("pymycobot.") and getattr(module, "time", None) is time:
            module.time = Clock()
    return classes, DataProcessor, MyBuddyCommandGenerator, calibration_parameters


def crc16(data):
    value = 65535
    for b in data:
        value ^= b
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return value.to_bytes(2, "big")


def validate(packet, opcode, buddy, crc):
    frame = bytes(packet)
    check(frame[:2] == b"\xfe\xfe", "preamble")
    if buddy:
        check(frame[4] == opcode and frame[3] == len(frame) - 4, "buddy length/opcode")
        check(frame[-1] == sum(frame[4:-1]) % 256, "buddy checksum")
    else:
        check(frame[3] == opcode and frame[2] == len(frame) - 3, "length/opcode")
        check(frame[-2:] == crc16(frame[:-2]) if crc else frame[-1] == 250, "trailer")
    return frame


def candidates(name, desc):
    yield from basic_candidates(name, desc)
    # Only try these if the generic shapes could not produce a valid call.
    model, method = name.split("/")
    six = [0] * 6
    seven = [0] * 7
    if model.startswith("Mercury"):
        additional = {
            "is_in_position": [seven, 0],
            "send_angles": [seven, 24],
            "sync_send_angles": [seven, 24],
            "solve_inv_kinematics": [six, seven],
            "set_servo_cw": [11, 1],
            "set_pro_gripper_torque": [10],
            "set_hand_gripper_torque": [1, 10],
        }
        if method in additional:
            yield additional[method]
    if model.startswith("UltraArmP1"):
        if method == "angle_correct_solution":
            yield [[0, 20, 110, 0]]
        if method == "set_angles":
            yield [[0, 20, 110, 0], 12]
        if method == "set_wifi_password":
            yield ["offline", "example_value"]
        if method == "set_robot_id":
            yield ["001"]
    if model == "ultraArmP340":
        if method == "set_coord":
            yield ["X", 100.0, 12]
        if method == "set_init_pose":
            yield [[100.0, 0.0, 10.0, 0.0]]
        if method == "set_radians":
            yield [[0.0, 0.1, 0.1], 20]
        if method == "set_system_value":
            yield [4, 1, 1]
        if method == "get_system_value":
            yield [4, 1]
    if model.startswith("Pro450"):
        extra = {
            "set_base_external_config": [1, 115200, 500],
            "set_motor_type": [0xA1C2],
            "base_external_can_control": [1, [3, 7]],
            "base_external_485_control": [[1, 2, 3]],
            "set_pro_gripper_protection_current": [180],
        }
        if method in extra:
            yield extra[method]
    if model == "ElephantRobot":
        extra = {
            "angles_equal": [six, six],
            "coords_equal": [six, six],
            "jog_angle": ["J1", 1, 24],
            "jog_coord": ["X", 1, 24],
            "set_carte_torque_limit": ["X", 1],
            "string_to_coords": ["[1,2,3,4,5,6]"],
        }
        if method in extra:
            yield extra[method]
    if method == "set_gpio_init_mode":
        yield [0]
    if method == "get_digital_input":
        yield [19]
    if method == "set_digital_output":
        yield [23, 1]
    if method == "set_basic_output":
        for pin in (2, 5, 26, 36):
            yield [pin, 1]
    if method == "set_pump_io":
        yield [2, 1]
    if method in ("set_gripper_value", "set_gripper_state"):
        yield [1, 20, 1, 0]
        yield [1, 20, 1]
    if method == "base_to_single_coords":
        yield [six, 1]
    if method == "collision":
        yield [six, six]
    if method == "crc16":
        yield [[1, 3, 0, 0, 0, 10]]
    if method == "set_pro_gripper":
        yield [11, 1]
    if method == "set_world_reference":
        yield [six]
    if method == "send_angles_sync":
        yield [six, 10]


def basic_candidates(name, desc):
    model, method = name.split("/")
    count = 4 if "Palletizer" in model else 7 if model in ("MyArm", "MyArmSocket", "MyArmC", "MyArmM") else 6
    for size, value in dict.fromkeys([(count, 1), (6, 0), (7, 1), (4, 1), (3, 1), (6, 2), (6, 10), (6, 11)]):
        vec = [i + 1 for i in range(size)]
        pairs = dict(
            speed=24,
            angles=vec,
            coords=vec,
            data=vec if "position" in method else value,
            degrees=vec,
            encoders=[2000 + i for i in vec],
            speeds=[11 + i for i in vec],
            radians=[0.1] * size,
            current_angles=vec,
            target_coords=vec,
            pin_no=value,
            port=1234,
            account="offline",
            password="example",
            txpacket=[0] * 16,
            command=1,
            timeout=0,
            duration=0,
        )
        if model.startswith("MyAGVPro"):
            pairs["speed"] = 0.2
        if method == "send_command":
            pairs["command"] = "offline"
        if method == "crc_check":
            pairs["command"] = [254, 254, 3, 32, 17]
        if method.startswith("set_hand_gripper"):
            pairs.update(angles=[1, 2, 3, 4, 5, 6], speed=3)
        if method == "solve_inv_kinematics":
            for p in desc["parameters"]:
                if "angle" in p["name"] or "coord" in p["name"]:
                    pairs[p["name"]] = vec
        if method == "bytes4_to_int":
            pairs.update(bytes4=[0, 0, 0, 9, 255, 255, 255, 255])
        if method == "writeTxRx":
            pairs.update(data=[12], length=1)
        pairs.update(
            transpoint=vec,
            endpoint=vec,
            pid=[10, 11, 12],
            tool_reference=vec,
            torque=180,
            address=22,
            data_id=22,
        )
        if value == 10:
            pairs.update(pin_no=23, pin=23)
        if value == 11:
            pairs.update(pin_no=5, pin=5)
        if method == "get_digital_input" and value == 10:
            pairs.update(pin_no=19)
        if method == "set_digital_output" and value == 10:
            pairs.update(pin_no=23, pin_signal=1)
        if model.startswith("UltraArmP1"):
            pairs.update(angles=[1, 2, 3, 4], baud_rate=115200, coord_id="X" if value != 2 else 1, pin_no=3)
        if model.startswith("Mercury"):
            pairs.update(base_coords=vec, base_coord=1)
            if method == "is_in_position":
                pairs.update(data=[1, 2, 3, 4, 5, 6, 7], mode=0)
        if model.startswith("MyAGVPlus"):
            pairs["speed"] = 0.2
        pairs.update(gripper_angles=[1, 2, 3, 4, 5, 6])
        if method == "set_led_color":
            pairs.update(color=(9, 33, 46))
        if model == "MyAGVProBluetooth" and method == "write":
            pairs.update(data=b"\x11\x03")
        disconnected.arguments(model, method, pairs, vec)
        vals = [
            pairs.get(p["name"], value)
            for p in desc["parameters"]
            if "default" not in p and "default_expression" not in p and not p["kind"].startswith("VAR_")
        ]
        yield vals
        if not vals:
            return


class Transport:
    def __init__(self, events):
        self.events = events
        self.is_open = True
        self.port = "offline"

    def write(self, data):
        raw = bytes(data)
        check(len(raw) > 0, "empty serial message")
        self.events.append(("serial", raw))
        return len(raw)

    send = sendall = write

    def read(self, n=1):
        self.events.append(("read", n))
        return b""

    def settimeout(self, seconds):
        self.events.append(("timeout", seconds))

    def recv(self, size):
        return b"offline:1"

    def flush(self):
        pass

    def close(self):
        self.is_open = False
        self.events.append(("port-close",))

    def open(self):
        self.is_open = True
        self.events.append(("port-open",))


class Bluetooth:
    def __init__(self, events):
        self.events = events
        self.is_connected = True
        self.services = SimpleNamespace(
            characteristics={9: SimpleNamespace(uuid="offline", properties=["notify", "read", "write"])}
        )

    async def connect(self):
        self.events.append(("ble-connect",))

    async def read_gatt_char(self, handle, size):
        self.events.append(("ble-read", handle, size))
        return bytes([16] * size)

    async def write_gatt_char(self, handle, data):
        self.events.append(("ble-write", handle, data))

    async def start_notify(self, char_specifier, callback):
        self.events.append(("ble-start", char_specifier, callback.__name__))

    async def stop_notify(self, handle):
        self.events.append(("ble-stop", handle))

    async def disconnect(self):
        self.events.append(("ble-disconnect",))


def install(obj, hooks, trace):
    processor, buddy, calibration = hooks
    obj.__dict__.clear()
    obj.calibration_parameters = calibration
    obj.lock = obj._lock = RLock()
    obj.scs_end = 0
    obj.unoq_bridge = None
    obj.slave = 45
    obj.log = logging.getLogger("offline")
    obj.debug = False
    if any(base.__name__ == "CloseLoop" for base in type(obj).__mro__):
        obj.sync_mode = True
        obj.read_command = []
    if type(obj).__name__ == "ElephantRobot":
        obj.ADDR = ("offline", 1234)
    if type(obj).__name__ == "MyAGVProSocket":
        obj._socket = Transport(trace)
    if type(obj).__name__.startswith("Pro450"):
        obj._system_version = 2.0
    obj._internal_mode = False
    obj._queue_blocked = obj._queue_invalid = False
    obj._serial = obj.client = obj.ser = obj._serial_port = obj.portHandler = obj.sock = obj._sock = (
        Transport(trace)
    )
    if type(obj).__name__.startswith("Mercury"):
        # Disconnected transport, with a valid dual-arm profile in the decorator.
        obj._serial_port.port = "/dev/left_arm"
    if type(obj).__name__ == "ConveyorAPI":
        obj._motor_model = obj.MotorModel.STEPPER_MOTOR_57
    obj.language = "en_US"
    obj.arm = "left"
    if type(obj).__name__ == "MyAGVProBluetooth":
        obj._bluetooth = Bluetooth(trace)
        obj._queue = asyncio.Queue()
        obj._access_handle_code = 9
        obj._characteristic = "offline"
    if type(obj).__name__ == "Pro320Modbus":
        from pymycobot.mycobot320 import MyCobot320

        obj.driver = install(object.__new__(MyCobot320), hooks, trace)
    if type(obj).__name__ == "MercuryArmsSocket":
        obj.crc_robot_class = [*obj.crc_robot_class, "MercuryArmsSocket"]

    def packet(code, *args, **kw):
        from pymycobot.common import ProtocolCode

        if code == ProtocolCode.SET_SSID_PWD and any(isinstance(x, str) for x in args):
            trace.append(("text-command", code, args, kw))
            return None
        is_buddy = isinstance(obj, buddy)
        assembler = buddy if is_buddy else processor
        parts = assembler._mesg(obj, code, *args, **kw)
        frame = validate(parts[0], code, is_buddy, type(obj).__name__ in obj.crc_robot_class)
        trace.append(("frame", frame, parts[1:]))
        if code == ProtocolCode.IS_IN_POSITION:
            return 1
        if code == ProtocolCode.GET_ANGLES:
            return [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
        return None

    def capture(label, reply=None):
        def send(*args, **kw):
            trace.append((label, copy.deepcopy(args), copy.deepcopy(kw)))
            return reply

        if inspect.iscoroutinefunction(getattr(type(obj), label, None)):

            async def asynchronous(*args, **kw):
                return send(*args, **kw)

            return asynchronous
        return send

    obj.gpio = sys.modules["RPi.GPIO"]
    obj.gpio.input = capture("gpio.input", 1)
    obj.pwm = SimpleNamespace(
        **{k: capture("pwm." + k) for k in ("ChangeFrequency", "ChangeDutyCycle", "start", "stop")}
    )
    obj.gpio.PWM = capture("gpio.PWM", obj.pwm)
    for key in ("setmode", "setup", "output", "cleanup"):
        setattr(obj.gpio, key, capture("gpio." + key))
    if issubclass(type(obj), processor):
        obj._mesg = packet
    for key, reply in [
        ("_merge", None),
        ("_send_command", None),
        ("_send_raw_command", None),
        ("_rpc_call", None),
        ("_send_can", None),
        ("_request", None),
        ("_response", None),
        ("_respone", None),
        ("txRxPacket", ([0] * 32, 0, 0)),
    ]:
        if hasattr(type(obj), key):
            setattr(obj, key, capture(key, reply))
    if type(obj).__name__ == "ElephantRobot":
        obj.tcp_client = Transport(trace)
        obj.BUFFSIZE = 256
    if type(obj).__name__ == "Phoenix":
        disconnected.controller(obj, trace, capture)
    if type(obj).__name__ == "MapNavigation":
        disconnected.navigation(obj, trace)
    return obj


class NoObservation(Exception):
    pass


class Limit(BaseException):
    pass


def alarm(*_):
    raise Limit("call time limit")


def permitted(fn, desc):
    if desc["kind"] != "call":
        return False
    if fn.name in ("vel_control", "moveToGoal", "initPosition") and "mercury_ros_api.py:" in desc["source"]:
        return True
    if fn.name == "connect" and "myagvpro_bluetooth.py:" in desc["source"]:
        return True
    calls = {ast.unparse(n.func) for n in ast.walk(fn) if isinstance(n, ast.Call)}
    if any(
        c.startswith(
            ("os.", "sys.", "subprocess.", "threading.", "serial.", "socket.", "open", "exec", "eval")
        )
        or c.endswith((".start", ".connect", ".bind", ".join_thread"))
        for c in calls
    ):
        return False
    if fn.name in ("sync_send_angles", "sync_send_coords", "bytes4_to_int"):
        return True
    if any(isinstance(n, ast.While) for n in ast.walk(fn)):
        return False
    return True


def direct(cls, hooks, desc, inputs, fixture=None):
    trace = []
    obj = install(object.__new__(cls), hooks, trace)
    disconnected.state(obj, desc["attribute"], trace)
    if fixture is not None:
        fixture.setup(obj, trace)
    target = getattr(obj, desc["attribute"])
    original_fn = inspect.unwrap(target)
    check(
        original_fn.__code__.co_filename == str(PACKAGE / Path(desc["source"].split(":")[0]).name),
        "source mismatch",
    )
    check(
        original_fn.__code__.co_firstlineno
        in (int(desc["source"].split(":")[1]), int(desc["source"].split(":")[1]) - 1),
        "line mismatch",
    )
    inputs = copy.deepcopy(inputs)
    inspect.signature(target).bind(*inputs)
    signal.setitimer(signal.ITIMER_PROF, 1.0)
    try:
        value = target(*inputs)
        if inspect.isawaitable(value):
            value = asyncio.run(value)
    finally:
        signal.setitimer(signal.ITIMER_PROF, 0)
    if value is obj:
        value = {"device": cls.__name__}
    if fixture is not None:
        fixture.observe(obj, trace, value)
    elif not trace and (value is None or desc["attribute"] in ("open", "close")):
        raise NoObservation("no observable result")
    if desc["attribute"] == "bytes4_to_int":
        check(value == [9, -1], value)
    return trace, value


class Pipe:
    """Run the actual worker with approved request digests and a disconnected driver."""

    def __init__(self, api, broker, model, cls, hooks, batch):
        self.api, self.broker = api, broker
        self.obj = object.__new__(cls)
        self.hooks = hooks
        self.batch = iter(batch)
        self.current = None
        self.events = []
        self.count = 0
        self.site = dict(profile=RELEASE, model=model, routes={})
        for name, route, body, *_ in batch:
            self.site["routes"][route] = dict(
                sha256=api._routes[route]["sha256"], request_sha256=[digest(body)]
            )

    def recv_bytes(self, size):
        try:
            self.current = next(self.batch)
        except StopIteration:
            raise EOFError
        name, route, body, *_ = self.current
        self.events.clear()
        install(self.obj, self.hooks, self.events)
        disconnected.state(self.obj, METHODS[name]["attribute"], self.events)
        return bytes.fromhex(self.api._routes[route]["sha256"]) + body

    def send_bytes(self, data):
        if self.current is None:
            check(data == b"\0", data)
            return
        check(data[:2] == b"\0\0", (self.current[0], data[:48]))
        name, route, body, expected, result, record = self.current
        b = self.broker
        check(b.pack(self.events) == b.pack(expected), (name, "transport differential"))
        value = b.unpack(self.api.decode(self.api._routes[route]["response"], data[2:])["value"])
        check(b.pack(value) == b.pack(result), (name, "response differential"))
        record.update(request=digest(body), response=digest(data), observation=digest(b.pack(expected)))
        self.count += 1

    def close(self):
        pass


def pro630_control(classes, hooks, desc, args, broker):
    # The alternative limit table is *only* used in this disconnected control.
    # No mutations to RobotLimit, to the driver or to production SDK policy.
    serial, client = classes["Pro630"], classes["Pro630Client"]
    attr = desc["attribute"]
    if getattr(serial, attr, None) is not getattr(client, attr):
        return {"outcome": "different implementation"}
    original = hooks[-1]
    observed = []

    def substitute(**kwargs):
        check(kwargs.get("class_name") == "Pro630Client", attr)
        observed.append(True)
        return original(**{**kwargs, "class_name": "Pro630"})

    try:
        reference = direct(serial, hooks, desc, args)
        experimental = direct(client, [*hooks[:-1], substitute], desc, args)
        check(observed, attr)
        a, b = map(broker.pack, (reference, experimental))
        return dict(outcome="match" if a == b else "different", serial=digest(a), test_only=digest(b))
    except AssertionError:
        raise
    except Exception as exc:
        return dict(outcome="unresolved", error=type(exc).__name__)


class FailurePipe(Pipe):
    expected_code = b"\1KeyError"
    observed = False

    def send_bytes(self, data):
        if self.current is None:
            return super().send_bytes(data)
        check(data == self.expected_code, ("unexpected rejection", data))
        self.observed = True


def run():
    guard()
    signal.signal(signal.SIGPROF, alarm)
    classes, *hooks = original()
    decls, _ = declarations(PACKAGE, {x["source"].split(":")[0] for x in METHODS.values()})
    results = {}
    todo = names("elephant")
    with local_broker(SDK) as (api, b), patch.object(time, "sleep", lambda _: None):
        for model in PROFILE["models"]:
            batch = []
            for name in [n for n in todo if n.startswith(model + "/")]:
                desc = METHODS[name]
                fn = decls[desc["source"], desc["declaring_class"], desc["attribute"]]
                check(list(parameters(fn)) == desc["parameters"], name)
                row = results[name] = dict(level="signature", source=desc["source"])
                if (
                    model not in classes
                    or desc["attribute"] in ("connect_by_name", "calibration_parameters")
                    or not permitted(fn, desc)
                ):
                    row["reason"] = "requires runtime or device"
                    continue
                errors = []
                for args in candidates(name, desc):
                    try:
                        trace, value = direct(classes[model], hooks, desc, args)
                        b.pack(trace)
                        b.pack(value)
                        break
                    except AssertionError:
                        raise
                    except Exception as e:
                        errors.append(type(e).__name__ + ": " + str(e)[:135])
                else:
                    row["reason"] = errors[0]
                    if all(msg.startswith("NotImplementedError:") for msg in errors):
                        args = next(iter(candidates(name, desc)))
                        key = RELEASE + ":call:" + desc["route"]
                        route = api._routes[key]
                        body = b"\0" + api.encode(route["request"], api.native_request(name, *args))
                        fail = FailurePipe(
                            api, b, model, classes[model], hooks, [(name, key, body, None, None, row)]
                        )
                        fail.expected_code = b"\1NotImplementedError"
                        b.run_worker(fail, fail.site, lambda *a: fail.obj)
                        check(fail.observed and not fail.events, (name, "unexpected implementation"))
                        row["rejection"] = dict(
                            type="NotImplementedError",
                            request=digest(body),
                            response=digest(fail.expected_code),
                        )
                        continue
                    missing = "KeyError: 'Pro630Client'"
                    if model == "Pro630Client" and missing in errors:
                        args = list(candidates(name, desc))[errors.index(missing)]
                        row["reason"] = missing
                        # A vendor-side calibration table is missing. Preserve this failure.
                        key = RELEASE + ":call:" + desc["route"]
                        route = api._routes[key]
                        body = b"\0" + api.encode(route["request"], api.native_request(name, *args))
                        fail = FailurePipe(
                            api, b, model, classes[model], hooks, [(name, key, body, None, None, row)]
                        )
                        b.run_worker(fail, fail.site, lambda *a: fail.obj)
                        check(fail.observed and not fail.events, (name, "expected vendor failure"))
                        row.update(
                            level="vendor_error",
                            isolated_control=pro630_control(classes, hooks, desc, args, b),
                            request=digest(body),
                            response=digest(b"\1KeyError"),
                            inputs=b.encode_value(args),
                        )
                    continue
                r = RELEASE + ":call:" + desc["route"]
                route = api._routes[r]
                check(route["native"]["model"] + "/" + route["native"]["method"] == name, name)
                body = b"\0" + api.encode(route["request"], api.native_request(name, *args))
                check(b.pack(b.unpack_call(api, route, body)) == b.pack((args, {})), name)
                row.update(
                    level="packet"
                    if trace and all(e[0] == "frame" for e in trace)
                    else "transport"
                    if trace
                    else "value",
                    inputs=b.encode_value(args),
                    events=[e[0] for e in trace],
                )
                batch.append((name, r, body, trace, value, row))
            if batch:
                p = Pipe(api, b, model, classes[model], hooks, batch)
                b.run_worker(p, p.site, lambda *a: p.obj)
                check(p.count == len(batch), (model, p.count, len(batch)))

    return results


if __name__ == "__main__":
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        results = run()
    output("elephant", results)
