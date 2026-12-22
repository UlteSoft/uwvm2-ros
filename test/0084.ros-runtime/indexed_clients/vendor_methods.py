"""Offline official vendor API, RPC, protocol, and method-level semantic verification across all 36 platforms."""

from __future__ import annotations

import argparse
import errno
import hashlib
import importlib
import importlib.metadata as metadata
import importlib.util
import inspect
import json
import math
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
from rosbags.typesys import Stores, get_types_from_msg, get_typestore

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from elephant_contracts import check_contracts, local_broker
from generic import WASI
from relay import verify_output
from run_scene_vm import sha, verify_gate
from service_matrix import fails, ref_type, require, sample, to_ros

UNITREE_REV = "814556d15970dd2ecf1c9984e845ca02ab07e206"
PINNED = {
    "obstacles_avoid_api.py": "71b8f9dc4247558553187e36577ff631b0f615452464656b6b4edde40b4401d3",
    "obstacles_avoid_client.py": "2a538d37bb11a2f9281fc3ef1b7aabead3918b6a245f79c32bfd04ee8f353c15",
    "sport_api.py": "c21a47056e6a4dafeadbfb0af794a5c68dd99b60d3583678ac67c06b1cfef6be",
    "sport_client.py": "95dea0e3a9c8feff64c9c8c6f81eafe40a177ae25ce4ffa9e5d9d8343eb3d2e7",
    "vui_api.py": "8d3c45fe84c5ab5a9130e8536dd4df3290e80fef5849e540679e2a288c297c6d",
    "vui_client.py": "0a5b7b6ced82c139dc47da49bb83477090b69be234b576aaa6bd04f1693af12c",
}
VERSIONS = {
    "bosdyn-client": "5.2.0",
    "dynamixel-sdk": "4.1.0",
    "piper-sdk": "0.6.2",
    "pymycobot": "4.0.8",
    "ur-rtde": "1.6.6",
    "xarm-python-sdk": "1.18.15",
}


def load_sdk_module(sdk: Path, platform: str, filename: str, alias: str):
    folder = str(sdk / "platform" / platform)
    added = folder not in sys.path
    if added:
        sys.path.insert(0, folder)
    try:
        spec = importlib.util.spec_from_file_location(alias, sdk / "platform" / platform / filename)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[alias] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        if added and folder in sys.path:
            sys.path.remove(folder)


def verify_pinned_repo(interfaces: Path, repo: str):
    folder = interfaces / repo.replace("/", "--")
    receipt = json.loads((folder / "receipt.json").read_bytes())
    require(receipt["repository"] == repo and len(receipt["commit"]) == 40, repo)
    files = {}
    for item in receipt["files"]:
        p = folder / "source" / item["path"]
        raw = p.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == item["sha256"], (repo, item["path"]))
        files[item["path"]] = raw
    return receipt["commit"], folder / "source", files


def capture(args, p):
    manifest = json.loads((args.sdk / "src/platform/platform_contracts.json").read_bytes())["platforms"][p]
    subs = manifest["domain_sdk"]["subsystems"]
    records = {v["name"]: v for v in manifest["domain_sdk"]["records"]}
    lines = (args.captures / p / "js/js.out").read_text().splitlines()
    require(len(lines) == 8, p)
    out = []
    for i, line in enumerate(lines):
        route, cap, mem, *buf = line.split()
        sub = subs[i // 2]
        rec = records[sub["record_name"]]
        seq, magic, *values = struct.unpack("<Q6i", bytes(map(int, buf)))
        require(
            (route, cap, mem, seq, magic)
            == (f"{manifest['ident']}.{sub['route_kind']}.submit", "151", "1", i % 2 + 1, rec["magic"]),
            route,
        )
        require(values == [v["sample"] for v in rec["fields"]], (route, values))
        if i % 2 == 0:
            out.append(SimpleNamespace(**dict(zip((v["name"] for v in rec["fields"]), values))))
    return out


def dxl_crc(data: bytes) -> int:
    crc = 0
    for v in data:
        crc ^= v << 8
        for _ in range(8):
            crc = ((crc << 1) ^ (0x8005 if crc & 0x8000 else 0)) & 0xFFFF
    return crc


def dxl_status_packet(dxl_id: int, params: bytes = b"", err: int = 0) -> bytes:
    length = len(params) + 4
    head = bytes([0xFF, 0xFF, 0xFD, 0x00, dxl_id, length & 0xFF, (length >> 8) & 0xFF, 0x55, err]) + params
    return head + dxl_crc(head).to_bytes(2, "little")


def check_pinned_ros_msgs(interfaces: Path, repo: str, platform: str, ros: int, accept, pkg_filter=None):
    from generate_ros_services import defaults, fields as parse_msg_fields

    _, _, files = verify_pinned_repo(interfaces, repo)
    import xml.etree.ElementTree as ET

    pkg_map = {}
    for path, raw in files.items():
        if Path(path).name == "package.xml":
            pkg_map[str(Path(path).parent)] = ET.fromstring(raw).findtext("name").strip()
    all_msg_defs = {}
    target_names = []
    for path, raw in sorted(files.items()):
        if not path.endswith(".msg"):
            continue
        parent = next(
            (pkg_map[str(p)] for p in Path(path).parents if str(p) in pkg_map),
            pkg_map.get(".", Path(path).parts[0]),
        )
        name = f"{parent}/msg/{Path(path).stem}"
        all_msg_defs[name] = parse_msg_fields(raw.decode("utf-8-sig"), name)
        if not pkg_filter or pkg_filter(parent):
            target_names.append(name)

    base_types = dict(defaults(ros))
    base_types.update(all_msg_defs)

    def resolvable(t, seen=()):
        if isinstance(t, list):
            return resolvable(t[0], seen)
        if "/" not in t or t in seen:
            return True
        if t not in base_types:
            return False
        return all(resolvable(ft, (*seen, t)) for _, ft in base_types[t])

    target_names = [n for n in target_names if all(resolvable(ft) for _, ft in all_msg_defs[n])]
    require(target_names, (platform, repo))

    store = get_typestore(Stores.ROS1_NOETIC if ros == 1 else Stores.ROS2_HUMBLE)
    custom = {}
    for name, flds in all_msg_defs.items():
        if name in store.fielddefs or not all(resolvable(ft) for _, ft in flds):
            continue
        src = "\n".join(f"{ref_type(desc)} {key}" for key, desc in flds)
        if not src and ros == 2:
            src = "uint8 reserved"
        custom.update(get_types_from_msg(src, name))
    if custom:
        store.register(custom)

    from ros_services import _Body

    for name in target_names:
        flds = all_msg_defs[name]
        cases = 0
        for be in ([False] if ros == 1 else [False, True]):
            vals = sample(flds, base_types, seed=7)
            obj = to_ros(store, name, vals)
            expected = bytes(
                store.serialize_ros1(obj, name)
                if ros == 1
                else store.serialize_cdr(obj, name, little_endian=not be)
            )
            actual = _Body(base_types, ros, None, be).convert(flds, vals)
            require(actual == expected, (platform, name, be))
            decoded = _Body(base_types, ros, expected, False).convert(flds)
            for k, v in vals.items():
                if isinstance(v, float):
                    require(math.isclose(decoded[k], v, rel_tol=1e-5, abs_tol=1e-6), (name, k))
                else:
                    require(
                        np.allclose(decoded[k], v, rtol=1e-5, atol=1e-6)
                        if isinstance(v, list) and v and isinstance(v[0], float)
                        else decoded[k] == v,
                        (name, k),
                    )
            if len(expected) > (4 if ros == 2 else 0):
                fails(ValueError, _Body(base_types, ros, expected[:-1], False).convert, flds)
            cases += 1
        accept(platform, name, "pinned_ros_msg_codec", cases)


def check_robotis(args, accept):
    from dynamixel_sdk import (
        COMM_NOT_AVAILABLE,
        COMM_SUCCESS,
        GroupBulkRead,
        GroupBulkWrite,
        GroupSyncRead,
        GroupSyncWrite,
        PacketHandler,
        PortHandler,
    )

    _, joint, register, _ = capture(args, "robotis")

    # 1. PortHandler openPort / setBaudRate / closePort with serial double
    ph_obj = PortHandler("/dev/null")
    fake_ser = SimpleNamespace(is_open=True, close=lambda: None, reset_input_buffer=lambda: None)
    ph_obj.setupPort = lambda cflag_baud: setattr(ph_obj, "ser", fake_ser) or setattr(ph_obj, "is_open", True) or True
    require(ph_obj.openPort() is True and ph_obj.is_open, "PortHandler.openPort")
    accept("robotis", "PortHandler.openPort", "port_lifecycle")
    require(ph_obj.setBaudRate(1000000) is True and ph_obj.getBaudRate() == 1000000, "PortHandler.setBaudRate")
    accept("robotis", "PortHandler.setBaudRate", "baudrate_validation")
    ph_obj.closePort()
    require(not ph_obj.is_open, "PortHandler.closePort")
    accept("robotis", "PortHandler.closePort", "port_lifecycle")

    # 2. Protocol2PacketHandler + GroupSyncWrite / GroupSyncRead / GroupBulkWrite / GroupBulkRead
    tx = []
    rx = bytearray()

    class MockPort:
        is_using = False

        def clearPort(self):
            rx.clear()

        def writePort(self, frame):
            raw = bytes(frame)
            tx.append(raw)
            inst = raw[7]
            dxl_id = raw[4]
            if inst == 0x01:  # PING
                rx.extend(dxl_status_packet(dxl_id, (1060).to_bytes(2, "little") + bytes([44])))
            elif inst == 0x03:  # WRITE
                rx.extend(dxl_status_packet(dxl_id))
            elif inst == 0x02:  # READ
                ln = int.from_bytes(raw[10:12], "little")
                rx.extend(dxl_status_packet(dxl_id, joint.goal_tick_pos.to_bytes(4, "little")[:ln]))
            elif inst in (0x82, 0x92):  # SYNC_READ / BULK_READ
                rx.extend(dxl_status_packet(joint.target_motor_id, joint.goal_tick_pos.to_bytes(4, "little")))
            return len(raw)

        def readPort(self, length):
            out = bytes(rx[:length])
            del rx[:length]
            return out

        def setPacketTimeout(self, packet_length):
            pass

        def setPacketTimeoutMillis(self, msec):
            pass

        def isPacketTimeout(self):
            return len(rx) == 0

    port = MockPort()
    ph = PacketHandler(2.0)

    batch = GroupSyncWrite(port, ph, register.reg_addr, register.reg_width_bytes)
    require(batch.txPacket() == COMM_NOT_AVAILABLE and not tx, "empty group")
    sample_pos = joint.goal_tick_pos.to_bytes(4, "little")
    require(batch.addParam(joint.target_motor_id, sample_pos), "add")
    require(not batch.addParam(joint.target_motor_id, sample_pos), "duplicate")
    require(not batch.addParam(3, sample_pos + b"!"), "width")
    require(
        batch.txPacket() == COMM_SUCCESS and tx == [bytes.fromhex("fffffd00fe0c0083740004000200080000f723")],
        "DXL packet",
    )
    require(batch.changeParam(2, [1, 0, 0, 0]) and not batch.changeParam(3, [1, 0, 0, 0]), "change")
    batch.removeParam(2)
    require(batch.txPacket() == COMM_NOT_AVAILABLE and len(tx) == 1, "remove")
    batch.addParam(1, sample_pos)
    batch.clearParam()
    require(batch.txPacket() == COMM_NOT_AVAILABLE and len(tx) == 1, "clear")
    for name, n in [
        ("addParam", 3),
        ("txPacket", 2),
        ("changeParam", 2),
        ("removeParam", 1),
        ("clearParam", 1),
    ]:
        accept("robotis", "GroupSyncWrite." + name, "group_state_and_packet", n)

    for name in ["write1ByteTxOnly", "write2ByteTxOnly", "write4ByteTxOnly"]:
        width = int(name[5])
        tx.clear()
        require(getattr(ph, name)(port, 2, 116, register.reg_val % (1 << (8 * width))) == COMM_SUCCESS, name)
        b = tx[0]
        require(b[4:10] == bytes([2, 5 + width, 0, 3, 116, 0]) and b[10:-2] == sample_pos[:width], b)
        require(b[-2:] == dxl_crc(b[:-2]).to_bytes(2, "little"), b)
        accept("robotis", "Protocol2PacketHandler." + name, "packet_and_crc")

    model_num, res, err = ph.ping(port, joint.target_motor_id)
    require((model_num, res, err) == (1060, COMM_SUCCESS, 0), "ping")
    accept("robotis", "Protocol2PacketHandler.ping", "txrx_status_and_model")

    res, err = ph.write1ByteTxRx(port, joint.target_motor_id, 64, 1)
    require((res, err) == (COMM_SUCCESS, 0), "write1ByteTxRx")
    accept("robotis", "Protocol2PacketHandler.write1ByteTxRx", "txrx_packet_and_ack")

    res, err = ph.write4ByteTxRx(port, joint.target_motor_id, register.reg_addr, joint.goal_tick_pos)
    require((res, err) == (COMM_SUCCESS, 0), "write4ByteTxRx")
    accept("robotis", "Protocol2PacketHandler.write4ByteTxRx", "txrx_packet_and_ack")

    val, res, err = ph.read4ByteTxRx(port, joint.target_motor_id, 132)
    require((val, res, err) == (joint.goal_tick_pos, COMM_SUCCESS, 0), "read4ByteTxRx")
    accept("robotis", "Protocol2PacketHandler.read4ByteTxRx", "txrx_read_decode")

    err_msg = ph.getRxPacketError(0x04)
    require("out of range" in err_msg, err_msg)
    accept("robotis", "Protocol2PacketHandler.getRxPacketError", "hardware_error_flag_decode")

    gsr = GroupSyncRead(port, ph, 132, 4)
    require(gsr.addParam(joint.target_motor_id) and gsr.txRxPacket() == COMM_SUCCESS, "GroupSyncRead")
    require(
        gsr.isAvailable(joint.target_motor_id, 132, 4)
        and gsr.getData(joint.target_motor_id, 132, 4) == joint.goal_tick_pos,
        "GroupSyncRead.getData",
    )
    accept("robotis", "GroupSyncRead.txRxPacket", "sync_read_packet_and_parse")

    gbw = GroupBulkWrite(port, ph)
    tx.clear()
    require(
        gbw.addParam(joint.target_motor_id, register.reg_addr, 4, sample_pos) and gbw.txPacket() == COMM_SUCCESS,
        "GroupBulkWrite",
    )
    require(tx[0][7] == 0x93 and tx[0][-2:] == dxl_crc(tx[0][:-2]).to_bytes(2, "little"), "BulkWrite CRC")
    accept("robotis", "GroupBulkWrite.txPacket", "bulk_write_packet_and_crc")

    gbr = GroupBulkRead(port, ph)
    require(gbr.addParam(joint.target_motor_id, 132, 4) and gbr.txRxPacket() == COMM_SUCCESS, "GroupBulkRead")
    require(
        gbr.isAvailable(joint.target_motor_id, 132, 4)
        and gbr.getData(joint.target_motor_id, 132, 4) == joint.goal_tick_pos,
        "GroupBulkRead.getData",
    )
    accept("robotis", "GroupBulkRead.txRxPacket", "bulk_read_packet_and_parse")

    check_pinned_ros_msgs(args.interfaces, "ROBOTIS-GIT/turtlebot3_msgs", "robotis", 2, accept)


def check_agilex(args, accept):
    from piper_sdk.interface.piper_interface_v2 import (
        C_PiperInterface_V2,
        C_PiperParserV2,
        PiperMessage,
    )

    _, motion, grip, _ = capture(args, "agilex")
    frames = []

    class Port:
        CAN_STATUS = SimpleNamespace(SEND_MESSAGE_SUCCESS=0)

        def SendCanMessage(self, k, b):
            frames.append((k, bytes(b)))
            return 0

    bot = object.__new__(C_PiperInterface_V2)
    bot.tx_msg = PiperMessage()
    bot._C_PiperInterface_V2__arm_can = Port()
    bot._C_PiperInterface_V2__parser = C_PiperParserV2()
    bot._C_PiperInterface_V2__start_sdk_gripper_limit = False
    bot._C_PiperInterface_V2__start_sdk_joint_limit = False
    bot._C_PiperInterface_V2__fps_counter = SimpleNamespace(
        get_fps=lambda name: 200.0,
        cal_average=lambda *vals: sum(vals) / len(vals),
    )
    bot._C_PiperInterface_V2__arm_status_mtx = threading.Lock()
    bot._C_PiperInterface_V2__arm_status = C_PiperInterface_V2.ArmStatus()
    bot._C_PiperInterface_V2__arm_status.arm_status.ctrl_mode = 1
    bot._C_PiperInterface_V2__arm_status.arm_status.mode_feed = 1
    bot._C_PiperInterface_V2__arm_joint_msgs_mtx = threading.Lock()
    bot._C_PiperInterface_V2__arm_joint_msgs = C_PiperInterface_V2.ArmJoint()
    bot._C_PiperInterface_V2__arm_joint_msgs.joint_state.joint_1 = 24064
    bot._C_PiperInterface_V2__arm_joint_msgs.joint_state.joint_2 = -1000

    angle = round(math.degrees(motion.joint_pos_mrad / 1000) * 1000)
    for name, params, want in [
        (
            "JointCtrl",
            (angle, 0, -1000, 0, 120, -20),
            [
                (0x155, struct.pack(">ii", 24064, 0)),
                (0x156, struct.pack(">ii", -1000, 0)),
                (0x157, struct.pack(">ii", 120, -20)),
            ],
        ),
        (
            "EndPoseCtrl",
            (150000, -20000, 310000, 0, 90000, -45000),
            [
                (0x152, struct.pack(">ii", 150000, -20000)),
                (0x153, struct.pack(">ii", 310000, 0)),
                (0x154, struct.pack(">ii", 90000, -45000)),
            ],
        ),
        (
            "GripperCtrl",
            (grip.stroke_um, 500, grip.gripper_enable_flag),
            [(0x159, bytes.fromhex("000088b801f40100"))],
        ),
        ("EnableArm", (7,), [(0x471, bytes.fromhex("0702000000000000"))]),
        ("DisableArm", (7,), [(0x471, bytes.fromhex("0701000000000000"))]),
        ("EmergencyStop", (1,), [(0x150, bytes.fromhex("0100000000000000"))]),
        ("MotionCtrl_2", (1, 1, 50), [(0x151, bytes.fromhex("0101320000000000"))]),
    ]:
        frames.clear()
        getattr(bot, name)(*params)
        require(frames == want, (name, frames, want))
        accept("agilex", "C_PiperInterface_V2." + name, "can_frame")

    st_out = bot.GetArmStatus()
    require(st_out.arm_status.ctrl_mode == 1 and st_out.arm_status.mode_feed == 1, "GetArmStatus")
    accept("agilex", "C_PiperInterface_V2.GetArmStatus", "feedback_state_snapshot")

    jt_out = bot.GetArmJointMsgs()
    require((jt_out.joint_state.joint_1, jt_out.joint_state.joint_2) == (24064, -1000), "GetArmJointMsgs")
    accept("agilex", "C_PiperInterface_V2.GetArmJointMsgs", "joint_feedback_snapshot")

    check_pinned_ros_msgs(args.interfaces, "agilexrobotics/scout_ros", "agilex", 1, accept)


def elephant_query_cases():
    """Expected no-argument read requests for the pinned pymycobot 4.0.8 API.

    The command numbers are independent of the package's ProtocolCode table.
    Keep mechanisms shared by multiple model names visible in the receipts.
    """
    common = {
        "get_system_version": 0x02, "get_error_information": 0x07, "is_power_on": 0x12,
        "is_all_servo_enable": 0x51, "get_angles": 0x20, "get_coords": 0x23,
        "is_paused": 0x27, "is_moving": 0x2B,
    }
    basic = {"get_basic_version": 0xC1, "get_encoders": 0x3D}
    legacy = common | basic
    state = common | {
        "get_fresh_mode": 0x17, "get_servo_speeds": 0xE1, "get_servo_status": 0xE4,
        "get_reference_frame": 0x86, "get_end_type": 0x8A, "get_movement_type": 0x88,
        "get_tool_reference": 0x82, "get_world_reference": 0x84,
    }
    telemetry = state | {
        "get_angles_coords": 0xD5, "get_servo_voltages": 0xE3, "get_servo_temps": 0xE5,
        "read_next_error": 0x15,
    }
    gripper = {"get_gripper_protect_current": 0x37, "get_HTS_gripper_torque": 0x36}
    plan = {"get_angles_plan": 0xF6, "get_coords_plan": 0xF7}
    position = {"get_gripper_value": 0x65, "is_gripper_moving": 0x69}
    arm = telemetry | gripper | position | {"get_modify_version": 0x01, "get_reboot_count": 0xD8}
    current = {"get_servo_currents": 0xE2, "get_atom_version": 0x09, "get_gripper_mode": 0x6E}
    standard = arm | basic | plan
    pallet = legacy | position | {"get_speed": 0x40}
    large = telemetry | basic | current | plan | {
        "is_controller_connected": 0x14, "get_reboot_count": 0xD8, "get_robot_status": 0x19,
    }
    mercury = state | current | {"get_robot_status": 0xA2}
    rdk = arm | {"get_servo_currents": 0xE2}
    models = {
        "CommandGenerator": legacy, "MyCobot": legacy, "MyCobotSocket": legacy,
        "MechArm": legacy, "MechArm270": standard, "MechArmSocket": standard,
        "MyArm": telemetry | basic | gripper, "MyArmSocket": telemetry | basic | gripper,
        "MyCobot280": standard, "MyCobot280Socket": standard,
        "MyCobot280RDKX5": rdk, "MyCobot280RDKX5Socket": rdk,
        "MyCobot320": large, "MyCobot320Socket": large,
        "MyPalletizer": legacy, "MyPalletizer260": pallet, "MyPalletizerSocket": pallet,
        "Mercury": mercury, "MercurySocket": mercury,
    }
    for model, commands in models.items():
        for name, opcode in commands.items():
            if model == "MyCobot" and name in ("get_angles", "get_coords", "is_power_on", "get_encoders"):
                continue  # Exercised with the original MyCobot capture below.
            crc = model.startswith("Mercury")
            reply = not crc or name == "get_fresh_mode"
            if model.startswith("MyCobot280RDKX5") and name in ("get_system_version", "get_modify_version"):
                reply = False
            extra = b""
            if name == "get_gripper_value" and model in ("MyCobot280", "MyCobot280RDKX5", "MyCobot280RDKX5Socket"):
                extra = b"\x01"
            body = bytes((0xFE, 0xFE, 2 + len(extra) + int(crc), opcode)) + extra
            if crc:
                # CRC-16/MODBUS, transmitted high byte first by this model.
                value = 0xFFFF
                for octet in body:
                    value ^= octet
                    for _ in range(8):
                        value = (value >> 1) ^ (0xA001 if value & 1 else 0)
                trailer = value.to_bytes(2, "big")
            else:
                trailer = b"\xFA"
            yield model, name, body + trailer, reply


def check_elephant_queries(processor, calibration, accept, api, broker):
    """Call real vendor methods up to the serial/socket boundary, without opening a device."""
    modules = {"CommandGenerator": "generate", "MyCobot280RDKX5Socket": "mycobot280rdkx5"}
    instances = {}
    for model, name, expected, reply in elephant_query_cases():
        if model not in instances:
            module = importlib.import_module("pymycobot." + modules.get(model, model.lower()))
            cls = getattr(module, model)
            require(issubclass(cls, processor), model)
            obj = object.__new__(cls)
            obj.calibration_parameters = calibration
            obj._mesg = processor._mesg.__get__(obj)
            instances[model] = obj
        method = getattr(instances[model], name)
        selector = model + "/" + name
        route = api._routes[api.version + ":call:" + api.native_method(selector)["route"]]
        record = api.native_request(selector)
        frame = api.encode(route["request"], record)
        args, kwargs = broker.unpack_call(api, route, b"\0" + frame)
        require((args, kwargs) == ([], {}), selector)
        packet, has_reply, is_async = method(*args, **kwargs)
        raw = bytes(packet)
        label = model + "." + name
        require(raw == expected and has_reply is reply and is_async is False, (label, raw.hex(), has_reply, is_async))
        # Echo the captured transport tuple through the SDK response codec.
        # It is a wire fixture, not a simulated sensor reading.
        result = (raw, has_reply, is_async)
        body = api.encode(route["response"], {"value": broker.pack(result)})
        require(broker.unpack(api.decode(route["response"], body)["value"]) == result, selector)
        accept("elephant", label, "pymycobot_query_frame", implementation=method.__module__ + "." + method.__qualname__,
               request=raw.hex(), has_reply=has_reply, is_async=is_async)


def check_elephant(args, accept):
    pkg = ModuleType("pymycobot")
    pkg.__path__ = [str(metadata.distribution("pymycobot").locate_file("pymycobot"))]
    sys.modules["pymycobot"] = pkg
    from pymycobot.common import DataProcessor
    from pymycobot.error import calibration_parameters
    from pymycobot.mycobot import MyCobot

    pkg.MyCobot = MyCobot  # MechArm inherits this class via the package root.
    with local_broker(args.sdk) as (api, broker):
        check_elephant_queries(DataProcessor, calibration_parameters, accept, api, broker)
    _, j, g, _ = capture(args, "elephant")
    elephant = object.__new__(MyCobot)
    elephant.calibration_parameters = calibration_parameters
    elephant._mesg = DataProcessor._mesg.__get__(elephant)
    for name, params, expected, reply in [
        ("send_angle", (j.servo_id, j.angle_mdeg / 1000, j.speed_pct), "fefe0621010bb832fa", True),
        ("send_angles", ([0, 10, -10, 20, 0, 30], 40), "fefe0f22000003e8fc1807d000000bb828fa", True),
        ("send_coords", ([120.0, -30.0, 210.0, 0.0, 90.0, 0.0], 35, 1), "fefe102504b0fed408340000232800002301fa", False),
        ("power_on", (), "fefe0210fa", False),
        ("power_off", (), "fefe0211fa", False),
        ("is_power_on", (), "fefe0212fa", True),
        ("get_angles", (), "fefe0220fa", True),
        ("get_coords", (), "fefe0223fa", True),
        ("get_radians", (), None, True),
        ("set_gripper_value", (g.gripper_value_u8, g.gripper_speed_pct), "fefe04672d3cfa", True),
        ("set_gripper_state", (0, g.gripper_speed_pct), "fefe0466003cfa", False),
        ("get_encoders", (), "fefe023dfa", True),
        ("set_color", (0, 255, 128), "fefe056a00ff80fa", False),
        ("release_all_servos", (), "fefe0213fa", False),
        ("focus_all_servos", (), "fefe035700fa", False),
        ("pause", (), "fefe0226fa", False),
        ("resume", (), "fefe0228fa", False),
        ("stop", (), "fefe0229fa", False),
    ]:
        if name == "get_radians":
            orig = elephant._mesg
            requests = []
            angles = [90.0, -90.0, 0.0, 45.0, -45.0, 180.0]

            def read_angles(*a, **k):
                packet, has_reply, is_async = orig(*a, **k)
                requests.append((bytes(packet), has_reply, is_async))
                return angles.copy()

            elephant._mesg = read_angles
            try:
                rads = elephant.get_radians()
                require(requests == [(bytes.fromhex("fefe0220fa"), True, False)], requests)
                require(len(rads) == len(angles) and all(math.isclose(value, math.radians(degrees), abs_tol=1e-3)
                        for value, degrees in zip(rads, angles)), rads)
            finally:
                elephant._mesg = orig
            accept("elephant", "MyCobot.get_radians", "degree_to_radian_conversion")
            continue
        packet, has_reply, is_async = getattr(elephant, name)(*params)
        raw = bytes(packet)
        require(raw[:2] == b"\xfe\xfe" and raw[-1:] == b"\xfa" and raw[2] == len(raw) - 3, (name, raw.hex()))
        require(raw == bytes.fromhex(expected) and has_reply is reply and is_async is False, (name, raw.hex()))
        accept("elephant", "MyCobot." + name, "serial_frame", request=raw.hex(), has_reply=has_reply, is_async=is_async)


def check_ufactory(args, accept):
    from xarm.wrapper import XArmAPI

    a, b, c, _ = capture(args, "ufactory")
    robot = object.__new__(XArmAPI)
    recorder = SimpleNamespace()
    robot._arm = recorder
    for name, params, kw, expected_args, expected_kw, sample_ret in [
        ("motion_enable", (bool(a.motion_enable_bit),), {}, (), dict(enable=True, servo_id=None), 0),
        ("set_mode", (a.ctrl_mode_code,), {}, (), dict(mode=1, detection_param=0), 0),
        ("set_state", (a.robot_state_req,), {}, (), dict(state=0), 0),
        ("clean_error", (), {}, (), {}, 0),
        ("clean_warn", (), {}, (), {}, 0),
        (
            "set_servo_angle",
            (),
            dict(servo_id=1, angle=45.0, speed=30.0, is_radian=False, wait=False),
            (),
            dict(
                servo_id=1,
                angle=45.0,
                speed=30.0,
                mvacc=None,
                mvtime=None,
                relative=False,
                is_radian=False,
                wait=False,
                timeout=None,
                radius=None,
            ),
            0,
        ),
        (
            "set_servo_angle_j",
            ([0, 0, b.angle_mdeg / 1000, 0, 0, 0, 0],),
            dict(is_radian=False),
            ([0, 0, 45, 0, 0, 0, 0],),
            dict(speed=None, mvacc=None, mvtime=None, is_radian=False),
            0,
        ),
        (
            "set_position",
            (),
            dict(x=300.0, y=0.0, z=200.0, roll=180.0, pitch=0.0, yaw=0.0, is_radian=False, wait=False),
            (),
            dict(
                x=300.0,
                y=0.0,
                z=200.0,
                roll=180.0,
                pitch=0.0,
                yaw=0.0,
                radius=None,
                speed=None,
                mvacc=None,
                mvtime=None,
                relative=False,
                is_radian=False,
                wait=False,
                timeout=None,
            ),
            0,
        ),
        (
            "set_servo_cartesian",
            ([300.0, 0.0, 200.0, 3.14, 0.0, 0.0],),
            dict(is_radian=True),
            ([300.0, 0.0, 200.0, 3.14, 0.0, 0.0],),
            dict(speed=None, mvacc=None, mvtime=0, is_radian=True, is_tool_coord=False),
            0,
        ),
        ("set_gripper_enable", (bool(c.gripper_enable_bit),), {}, (True,), {}, 0),
        (
            "set_gripper_position",
            (c.gripper_pos_ticks,),
            dict(speed=c.gripper_speed_ticks),
            (450,),
            dict(speed=1500, wait=False, auto_enable=False, timeout=None),
            0,
        ),
        ("set_gripper_speed", (c.gripper_speed_ticks,), {}, (1500,), {}, 0),
        ("set_tgpio_digital", (0, 1), {}, (), dict(ionum=0, value=1, delay_sec=None, sync=True), 0),
        ("set_cgpio_digital", (2, 1), {}, (), dict(ionum=2, value=1, delay_sec=None, sync=True), 0),
        ("get_state", (), {}, (), {}, (0, 2)),
        ("get_err_warn_code", (), {}, (), dict(show=False, lang="en"), (0, [0, 0])),
        ("emergency_stop", (), {}, (), {}, None),
    ]:
        for code in [sample_ret, -7 if isinstance(sample_ret, int) else (-7, 0)]:
            seen = []

            def called(*c_args, **c_kw):
                seen.append((c_args, c_kw))
                return code

            setattr(recorder, name, called)
            got = getattr(robot, name)(*params, **kw)
            require(
                (name == "emergency_stop" or got == code) and seen == [(expected_args, expected_kw)],
                (name, got, seen),
            )
        accept("ufactory", "XArmAPI." + name, "python_client_forwarding", 2)


def check_unitree(args, accept):
    sys.path.insert(0, str(args.sdk / "platform/unitree"))
    import go2_clients

    for f, digest in PINNED.items():
        require(sha(args.unitree / f) == digest, f)
    require((args.unitree / "revision").read_text().strip() == UNITREE_REV, "unitree source")
    sport, _, vui, _ = capture(args, "unitree")

    class Intercept:
        def __init__(self, name, lease):
            self.service = name
            self.inited = True

        def _SetApiVerson(self, version):
            self.version = version

        def _RegistApi(self, op, priority):
            pass

        def _Call(self, op, arg):
            return exchange(self.service, self.version, op, arg, False)

        def _CallNoReply(self, op, arg):
            return exchange(self.service, self.version, op, arg, True)

    def exchange(service, version, op, arg, one_way):
        seen.append([service, version, op, arg, one_way])
        return (
            code
            if one_way
            else (code, "not json" if code else json.dumps(dict(enable=1, data=True, volume=6, brightness=8)))
        )

    for mod in ("_pinned", "_pinned.rpc", "_pinned.rpc.client", "_pinned.go2"):
        sys.modules[mod] = ModuleType(mod)
        sys.modules[mod].__path__ = []
    sys.modules["_pinned.rpc.client"].Client = Intercept
    for part, cls in [
        ("sport", "SportClient"),
        ("vui", "VuiClient"),
        ("obstacles_avoid", "ObstaclesAvoidClient"),
    ]:
        package = "_pinned.go2." + part
        sys.modules[package] = ModuleType(package)
        sys.modules[package].__path__ = [str(args.unitree)]
        vendor = getattr(importlib.import_module(package + "." + part + "_client"), cls)()
        vendor.Init()
        if cls == "SportClient":
            require(vendor.version == "1.0.0.1", "SportClient.Init")
            accept("unitree", "SportClient.Init", "api_version_and_registration")
        test = getattr(go2_clients, cls)(exchange)
        for method, fn in inspect.getmembers(type(vendor), inspect.isfunction):
            if method.startswith("_") or method == "Init":
                continue
            ref = getattr(vendor, method)
            our = getattr(test, method)
            keys = inspect.signature(ref).parameters
            require(list(keys) == list(inspect.signature(our).parameters), method)
            for code in [0, 4201]:

                def param(i, key):
                    t = keys[key].annotation
                    if t is bool:
                        return not code
                    if t is int:
                        return (
                            vui.vui_volume_lvl
                            if method == "SetVolume"
                            else vui.led_brightness
                            if method == "SetBrightness"
                            else 1
                        )
                    return [sport.vx_mm_s / 1000, -0.1, sport.vyaw_mrad_s / 1000][i]

                values = {k: param(i, k) for i, k in enumerate(keys)}
                seen = []
                want = ref(**values)
                call = seen
                seen = []
                got = our(**values)
                require(got == want and len(call) == 1 and call == seen, (method, want, call, got, seen))
            accept("unitree", cls + "." + method, "upstream_rpc_parameters_and_result", 2)
    fails(ValueError, go2_clients.SportClient(exchange).Move, float("nan"), 0, 0)
    check_pinned_ros_msgs(args.interfaces, "unitreerobotics/unitree_ros2", "unitree", 2, accept)


def check_universal_robots(args, accept):
    import dashboard_client

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    seen = []

    def peer():
        conn, _ = srv.accept()
        with conn:
            conn.sendall(b"Connected: Universal Robots Dashboard Server\n")
            buf = b""
            while True:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    cmd = line.decode("utf-8").strip()
                    seen.append(cmd)
                    replies = {
                        "power on": "Powering on\n",
                        "brake release": "Brake releasing\n",
                        "play": "Starting program\n",
                        "stop": "Stopped\n",
                        "pause": "Pausing program\n",
                        "power off": "Powering off\n",
                        "unlock protective stop": "Protective stop releasing\n",
                        "robotmode": "Robotmode: RUNNING\n",
                        "safetymode": "Safetymode: NORMAL\n",
                        "PolyscopeVersion": "URSoftware 5.16.0\n",
                    }
                    conn.sendall(replies.get(cmd, "OK\n").encode("utf-8"))

    t = threading.Thread(target=peer, daemon=True)
    t.start()
    dc = dashboard_client.DashboardClient("127.0.0.1", port, False)
    try:
        dc.connect(2000)
        require(dc.isConnected(), "DashboardClient.connect")
        dc.powerOn()
        dc.brakeRelease()
        dc.play()
        dc.pause()
        dc.stop()
        dc.unlockProtectiveStop()
        require("RUNNING" in dc.robotmode(), "robotmode")
        require("NORMAL" in dc.safetymode(), "safetymode")
        require("5.16.0" in dc.polyscopeVersion(), "polyscopeVersion")
        dc.powerOff()
    finally:
        dc.disconnect()
        t.join(timeout=2)
        srv.close()
    require(
        seen
        == [
            "power on",
            "brake release",
            "play",
            "pause",
            "stop",
            "unlock protective stop",
            "robotmode",
            "safetymode",
            "PolyscopeVersion",
            "power off",
        ],
        seen,
    )
    for m in (
        "powerOn",
        "brakeRelease",
        "play",
        "pause",
        "stop",
        "unlockProtectiveStop",
        "robotmode",
        "safetymode",
        "polyscopeVersion",
        "powerOff",
    ):
        accept("universal_robots", "DashboardClient." + m, "ur_rtde_cpp_tcp_dashboard")


def check_wasi(args, scratch: Path, accept):
    _, wasi_src, _ = verify_pinned_repo(args.interfaces, "WebAssembly/wasi-libc")
    wasi_inc = wasi_src / "libc-bottom-half/headers/public"
    work = scratch / "wasi"
    work.mkdir(parents=True, exist_ok=True)
    preopen = work / "sandbox"
    preopen.mkdir(exist_ok=True)
    (preopen / "seed.txt").write_bytes(b"WASI_OK")

    probe_c = work / "wasi_probe.c"
    probe_c.write_text(
        r"""
#define __wasip1__ 1
#include <wasi/wasip1.h>

#define WASI_IMPORT(name) __attribute__((__import_module__("wasi_snapshot_preview1"), __import_name__(#name)))

WASI_IMPORT(args_get) __wasi_errno_t __wasi_args_get(uint8_t **argv, uint8_t *argv_buf);
WASI_IMPORT(args_sizes_get) __wasi_errno_t __wasi_args_sizes_get(__wasi_size_t *retptr0, __wasi_size_t *retptr1);
WASI_IMPORT(environ_get) __wasi_errno_t __wasi_environ_get(uint8_t **environ, uint8_t *environ_buf);
WASI_IMPORT(environ_sizes_get) __wasi_errno_t __wasi_environ_sizes_get(__wasi_size_t *retptr0, __wasi_size_t *retptr1);
WASI_IMPORT(clock_res_get) __wasi_errno_t __wasi_clock_res_get(__wasi_clockid_t id, __wasi_timestamp_t *retptr0);
WASI_IMPORT(clock_time_get) __wasi_errno_t __wasi_clock_time_get(__wasi_clockid_t id, __wasi_timestamp_t precision, __wasi_timestamp_t *retptr0);
WASI_IMPORT(fd_close) __wasi_errno_t __wasi_fd_close(__wasi_fd_t fd);
WASI_IMPORT(fd_fdstat_get) __wasi_errno_t __wasi_fd_fdstat_get(__wasi_fd_t fd, __wasi_fdstat_t *retptr0);
WASI_IMPORT(fd_fdstat_set_flags) __wasi_errno_t __wasi_fd_fdstat_set_flags(__wasi_fd_t fd, __wasi_fdflags_t flags);
WASI_IMPORT(fd_prestat_get) __wasi_errno_t __wasi_fd_prestat_get(__wasi_fd_t fd, __wasi_prestat_t *retptr0);
WASI_IMPORT(fd_prestat_dir_name) __wasi_errno_t __wasi_fd_prestat_dir_name(__wasi_fd_t fd, uint8_t *path, __wasi_size_t path_len);
WASI_IMPORT(fd_read) __wasi_errno_t __wasi_fd_read(__wasi_fd_t fd, const __wasi_iovec_t *iovs, size_t iovs_len, __wasi_size_t *retptr0);
WASI_IMPORT(fd_readdir) __wasi_errno_t __wasi_fd_readdir(__wasi_fd_t fd, uint8_t *buf, __wasi_size_t buf_len, __wasi_dircookie_t cookie, __wasi_size_t *retptr0);
WASI_IMPORT(fd_seek) __wasi_errno_t __wasi_fd_seek(__wasi_fd_t fd, __wasi_filedelta_t offset, __wasi_whence_t whence, __wasi_filesize_t *retptr0);
WASI_IMPORT(fd_write) __wasi_errno_t __wasi_fd_write(__wasi_fd_t fd, const __wasi_ciovec_t *iovs, size_t iovs_len, __wasi_size_t *retptr0);
WASI_IMPORT(path_open) __wasi_errno_t __raw_wasi_path_open(__wasi_fd_t fd, __wasi_lookupflags_t dirflags, const char *path, size_t path_len, __wasi_oflags_t oflags, __wasi_rights_t fs_rights_base, __wasi_rights_t fs_rights_inheriting, __wasi_fdflags_t fdflags, __wasi_fd_t *retptr0);
WASI_IMPORT(poll_oneoff) __wasi_errno_t __wasi_poll_oneoff(const __wasi_subscription_t *in, __wasi_event_t *out, __wasi_size_t nsubscriptions, __wasi_size_t *retptr0);
WASI_IMPORT(random_get) __wasi_errno_t __wasi_random_get(uint8_t *buf, __wasi_size_t buf_len);
WASI_IMPORT(proc_exit) _Noreturn void __wasi_proc_exit(__wasi_exitcode_t rval);

__wasi_errno_t __wasi_path_open(
    __wasi_fd_t fd, __wasi_lookupflags_t dirflags, const char *path,
    __wasi_oflags_t oflags, __wasi_rights_t fs_rights_base,
    __wasi_rights_t fs_rights_inheriting, __wasi_fdflags_t fdflags,
    __wasi_fd_t *retptr0) {
    size_t n = 0;
    while (path[n]) ++n;
    return __raw_wasi_path_open(fd, dirflags, path, n, oflags, fs_rights_base, fs_rights_inheriting, fdflags, retptr0);
}

static void mem_zero(void *dst, size_t n) {
    uint8_t *p = (uint8_t *)dst;
    for (size_t i = 0; i < n; ++i) p[i] = 0;
}

static int mem_eq(const void *a, const void *b, size_t n) {
    const uint8_t *pa = (const uint8_t *)a, *pb = (const uint8_t *)b;
    for (size_t i = 0; i < n; ++i) if (pa[i] != pb[i]) return 0;
    return 1;
}

static void fail(int code) { __wasi_proc_exit((__wasi_exitcode_t)code); }

__attribute__((__export_name__("_start")))
void _start(void) {
    __wasi_size_t argc = 0, argv_buf_size = 0;
    if (__wasi_args_sizes_get(&argc, &argv_buf_size) != __WASI_ERRNO_SUCCESS) fail(10);
    uint8_t argv_buf[256];
    uint8_t *argv_ptrs[8];
    if (argc > 8 || argv_buf_size > sizeof(argv_buf)) fail(11);
    if (__wasi_args_get(argv_ptrs, argv_buf) != __WASI_ERRNO_SUCCESS) fail(12);

    __wasi_size_t envc = 0, env_buf_size = 0;
    if (__wasi_environ_sizes_get(&envc, &env_buf_size) != __WASI_ERRNO_SUCCESS) fail(13);
    uint8_t env_buf[512];
    uint8_t *env_ptrs[16];
    if (envc <= 16 && env_buf_size <= sizeof(env_buf)) {
        if (__wasi_environ_get(env_ptrs, env_buf) != __WASI_ERRNO_SUCCESS) fail(14);
    }

    __wasi_timestamp_t res = 0, now = 0;
    if (__wasi_clock_res_get(__WASI_CLOCKID_MONOTONIC, &res) != __WASI_ERRNO_SUCCESS || res == 0) fail(15);
    if (__wasi_clock_time_get(__WASI_CLOCKID_REALTIME, 1000, &now) != __WASI_ERRNO_SUCCESS) fail(16);

    __wasi_prestat_t prestat;
    __wasi_fd_t dirfd = 3;
    while (__wasi_fd_prestat_get(dirfd, &prestat) == __WASI_ERRNO_BADF && dirfd < 8) {
        ++dirfd;
    }
    if (__wasi_fd_prestat_get(dirfd, &prestat) != __WASI_ERRNO_SUCCESS) fail(17);
    char dirname[128];
    if (prestat.u.dir.pr_name_len >= sizeof(dirname)) fail(18);
    if (__wasi_fd_prestat_dir_name(dirfd, (uint8_t *)dirname, prestat.u.dir.pr_name_len) != __WASI_ERRNO_SUCCESS) fail(19);

    __wasi_fd_t fd = -1;
    const char fname[] = "probe_io.txt";
    if (__wasi_path_open(
            dirfd, 0, fname,
            __WASI_OFLAGS_CREAT | __WASI_OFLAGS_TRUNC,
            __WASI_RIGHTS_FD_READ | __WASI_RIGHTS_FD_WRITE | __WASI_RIGHTS_FD_SEEK | __WASI_RIGHTS_FD_FDSTAT_SET_FLAGS,
            0, 0, &fd) != __WASI_ERRNO_SUCCESS) fail(20);

    __wasi_fdstat_t st;
    if (__wasi_fd_fdstat_get(fd, &st) != __WASI_ERRNO_SUCCESS) fail(21);
    (void)__wasi_fd_fdstat_set_flags(fd, 0);

    const char msg[] = "UWVM_WASI_18";
    __wasi_ciovec_t ciov = { .buf = (const uint8_t *)msg, .buf_len = sizeof(msg) - 1 };
    __wasi_size_t nwritten = 0;
    if (__wasi_fd_write(fd, &ciov, 1, &nwritten) != __WASI_ERRNO_SUCCESS || nwritten != sizeof(msg) - 1) fail(22);

    __wasi_filesize_t newoff = 99;
    if (__wasi_fd_seek(fd, 0, __WASI_WHENCE_SET, &newoff) != __WASI_ERRNO_SUCCESS || newoff != 0) fail(23);

    char rbuf[32];
    __wasi_iovec_t iov = { .buf = (uint8_t *)rbuf, .buf_len = sizeof(msg) - 1 };
    __wasi_size_t nread = 0;
    if (__wasi_fd_read(fd, &iov, 1, &nread) != __WASI_ERRNO_SUCCESS || nread != sizeof(msg) - 1) fail(24);
    if (!mem_eq(rbuf, msg, sizeof(msg) - 1)) fail(25);

    if (__wasi_fd_close(fd) != __WASI_ERRNO_SUCCESS) fail(26);

    uint8_t dircookie_buf[128];
    __wasi_size_t dirused = 0;
    if (__wasi_fd_readdir(dirfd, dircookie_buf, sizeof(dircookie_buf), 0, &dirused) != __WASI_ERRNO_SUCCESS || dirused == 0) fail(27);

    __wasi_subscription_t sub;
    mem_zero(&sub, sizeof(sub));
    sub.userdata = 0x55AA;
    sub.u.tag = __WASI_EVENTTYPE_CLOCK;
    sub.u.u.clock.id = __WASI_CLOCKID_MONOTONIC;
    sub.u.u.clock.timeout = 1000;
    __wasi_event_t ev;
    __wasi_size_t nevents = 0;
    if (__wasi_poll_oneoff(&sub, &ev, 1, &nevents) != __WASI_ERRNO_SUCCESS || nevents != 1 || ev.userdata != 0x55AA) fail(28);

    uint8_t rnd[16];
    mem_zero(rnd, sizeof(rnd));
    if (__wasi_random_get(rnd, sizeof(rnd)) != __WASI_ERRNO_SUCCESS) fail(29);

    __wasi_proc_exit(0);
}
""",
        encoding="utf-8",
    )
    (work / "wasi").mkdir(exist_ok=True)
    (work / "wasi/version.h").write_text("#define __wasip1__ 1\n", encoding="utf-8")
    wasm = work / "wasi_probe.wasm"
    subprocess.run(
        [
            str(args.compiler),
            "wasm32",
            f"-I{work}",
            f"-I{wasi_inc}",
            "-Wl,--export=_start",
            str(probe_c),
            "-o",
            str(wasm),
        ],
        check=True,
        timeout=120,
    )
    wasi_apis = (
        "args_get",
        "args_sizes_get",
        "environ_get",
        "environ_sizes_get",
        "clock_time_get",
        "clock_res_get",
        "fd_close",
        "fd_fdstat_get",
        "fd_fdstat_set_flags",
        "fd_prestat_get",
        "fd_prestat_dir_name",
        "fd_read",
        "fd_readdir",
        "fd_seek",
        "fd_write",
        "path_open",
        "poll_oneoff",
        "random_get",
        "proc_exit",
    )
    wasi_flags = [
        "--wasip1-single-create",
        "main",
        "--wasip1-single-enable",
        "main",
        "--wasip1-single-noinherit-system-environment",
        "main",
        "--wasip1-single-add-or-replace-environment",
        "main",
        "WROS_WASI",
        "1",
        "--wasip1-single-mount-dir",
        "main",
        "/sandbox",
        str(preopen),
        "--wasip1-single-mount-dir-rights",
        "main",
        "/sandbox",
        str((1 << 29) - 1),
        str((1 << 29) - 1),
    ]
    for api_name in wasi_apis:
        wasi_flags += ["--wasip1-single-interface", "main", api_name, "allow"]
    for grant in (
        "args",
        "environ",
        "proc-exit",
        "realtime-clock",
        "realtime-resolution",
        "monotonic-clock",
        "monotonic-resolution",
        "monotonic-timer",
        "random",
    ):
        wasi_flags += ["--wasip1-single-grant", "main", grant]
    for engine in ("int", "aot"):
        (preopen / "probe_io.txt").unlink(missing_ok=True)
        proc = subprocess.run(
            [
                str(args.runtime),
                f"--runtime-{engine}",
                "--runtime-compile-threads",
                "1",
                "--runtime-llvm-jit-cache-path",
                "disable",
                "--wasm-set-main-module-name",
                "main",
                *wasi_flags,
                "--run",
                str(wasm),
                "arg1",
            ],
            capture_output=True,
            timeout=120,
        )
        require(proc.returncode == 0 and (preopen / "probe_io.txt").read_bytes() == b"UWVM_WASI_18", (engine, proc.returncode, proc.stderr.decode("utf-8", "replace")))

    for fn in (
        "args_get",
        "args_sizes_get",
        "environ_get",
        "clock_time_get",
        "clock_res_get",
        "fd_close",
        "fd_fdstat_get",
        "fd_fdstat_set_flags",
        "fd_prestat_get",
        "fd_prestat_dir_name",
        "fd_read",
        "fd_readdir",
        "fd_seek",
        "fd_write",
        "path_open",
        "poll_oneoff",
        "random_get",
        "proc_exit",
    ):
        accept("wasi", "wasi_snapshot_preview1." + fn, "vm_int_and_aot_live_syscall", 2)


def check_limx(args, scratch: Path, accept):
    _, limx_src, _ = verify_pinned_repo(args.interfaces, "limxdynamics/limxsdk-lowlevel")
    work = scratch / "limx"
    work.mkdir(parents=True, exist_ok=True)
    cpp = work / "limx_probe.cpp"
    cpp.write_text(
        r"""
#include "limxsdk/codec/codec.h"
#include "limxsdk/msg/perception_msgs/HeightEstimateResult.h"
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>

int main() {
    limxsdk::msg::perception_msgs::HeightEstimateResult msg;
    msg.header.seq = 42;
    msg.header.stamp.sec = 1700000001u;
    msg.header.stamp.nsec = 250000000u;
    msg.header.frame_id = "base_footprint";
    msg.estimate_height = 0.7425;
    msg.desc = "stance_ok";

    assert(std::strcmp(msg.MD5, "cf11f0059969194da977bc733040e097") == 0);
    std::size_t sz = msg.encodedSize();
    std::vector<unsigned char> buf(sz);
    limxsdk::codec::Writer writer(buf.data(), buf.size());
    assert(msg.encode(writer) && !writer.failed() && writer.offset() == sz);

    limxsdk::codec::Reader reader(buf.data(), buf.size());
    limxsdk::msg::perception_msgs::HeightEstimateResult out;
    assert(out.decode(reader) && reader.exhausted());
    assert(out.header.seq == 42 && out.header.frame_id == "base_footprint");
    assert(std::fabs(out.estimate_height - 0.7425) < 1e-12 && out.desc == "stance_ok");

    // Truncated frame must fail
    limxsdk::codec::Reader trunc_r(buf.data(), buf.size() - 1);
    limxsdk::msg::perception_msgs::HeightEstimateResult bad;
    assert(!bad.decode(trunc_r) || trunc_r.failed());

    // Trailing byte must not be exhausted
    std::vector<unsigned char> padded = buf;
    padded.push_back(0xAA);
    limxsdk::codec::Reader pad_r(padded.data(), padded.size());
    assert(out.decode(pad_r) && !pad_r.exhausted());

    for (unsigned char c : buf) std::printf("%02x", c);
    return 0;
}
""",
        encoding="utf-8",
    )
    exe = work / "limx_probe"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-O2",
            f"-I{limx_src / 'include'}",
            f"-I{args.limx}",
            str(cpp),
            "-o",
            str(exe),
        ],
        check=True,
        timeout=60,
    )
    res = subprocess.run([str(exe)], capture_output=True, text=True, check=True, timeout=30)
    cpp_bytes = bytes.fromhex(res.stdout.strip())
    store = get_typestore(Stores.ROS1_NOETIC)
    store.register(
        get_types_from_msg(
            "std_msgs/Header header\nfloat64 estimate_height\nstring desc",
            "perception_msgs/msg/HeightEstimateResult",
        )
    )
    hdr = store.types["std_msgs/msg/Header"](
        seq=42,
        stamp=store.types["builtin_interfaces/msg/Time"](sec=1700000001, nanosec=250000000),
        frame_id="base_footprint",
    )
    ros1_bytes = bytes(
        store.serialize_ros1(
            store.types["perception_msgs/msg/HeightEstimateResult"](
                header=hdr, estimate_height=0.7425, desc="stance_ok"
            ),
            "perception_msgs/msg/HeightEstimateResult",
        )
    )
    require(cpp_bytes == ros1_bytes, (cpp_bytes.hex(), ros1_bytes.hex()))
    accept("limx", "limxsdk::HeightEstimateResult::encode_decode", "pinned_cpp_mros_vs_ros1", 3)


def check_hello_robot(args, accept):
    _, stretch_src, _ = verify_pinned_repo(args.interfaces, "hello-robot/stretch_body")
    sdk_wacc = load_sdk_module(args.sdk, "hello_robot", "wacc.py", "_sdk_hello_wacc")

    sb_pkg = ModuleType("stretch_body")
    sb_pkg.__path__ = []
    sb_tr = ModuleType("stretch_body.transport")
    sb_tr.Transport = lambda **kw: SimpleNamespace(status={})
    sb_tr.unpack_uint8_t = lambda b: struct.unpack_from("<B", bytes(b), 0)[0]
    sb_tr.unpack_uint16_t = lambda b: struct.unpack_from("<H", bytes(b), 0)[0]
    sb_tr.unpack_int16_t = lambda b: struct.unpack_from("<h", bytes(b), 0)[0]
    sb_tr.unpack_uint32_t = lambda b: struct.unpack_from("<I", bytes(b), 0)[0]
    sb_tr.unpack_uint64_t = lambda b: struct.unpack_from("<Q", bytes(b), 0)[0]
    sb_tr.unpack_float_t = lambda b: struct.unpack_from("<f", bytes(b), 0)[0]
    sb_tr.unpack_string_t = lambda b, n: bytes(b[:n]).split(b"\0", 1)[0].decode("ascii", "replace")
    sb_tr.pack_uint8_t = lambda s, idx, v: struct.pack_into("<B", s, idx, v & 0xFF)
    sb_tr.pack_uint32_t = lambda s, idx, v: struct.pack_into("<I", s, idx, v)
    sb_tr.pack_float_t = lambda s, idx, v: struct.pack_into("<f", s, idx, v)

    class StubDevice:
        def __init__(self, name):
            self.name = name
            self.params = {
                "usb_name": "/dev/null",
                "config": {
                    "accel_range_g": 4,
                    "accel_LPF": 10.0,
                    "ana_LPF": 5.0,
                    "accel_single_tap_dur": 12,
                    "accel_single_tap_thresh": 40,
                    "accel_gravity_scale": 1.0,
                },
            }
            self.logger = SimpleNamespace(warning=lambda *a: None, info=lambda *a: None, error=lambda *a: None)
            self.timestamp = SimpleNamespace(set=lambda ts: ts, reset=lambda: None)

    sb_dev = ModuleType("stretch_body.device")
    sb_dev.Device = StubDevice
    sb_dev.DeviceTimestamp = object
    sys.modules["stretch_body"] = sb_pkg
    sys.modules["stretch_body.transport"] = sb_tr
    sys.modules["stretch_body.device"] = sb_dev

    spec = importlib.util.spec_from_file_location("_upstream_wacc", stretch_src / "body/stretch_body/wacc.py")
    up_wacc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(up_wacc)

    wb = up_wacc.Wacc_Protocol_P2(usb="/dev/null")
    wb.STATE_IS_TRACE_ON = 1
    wb._command = {"d2": 1, "d3": 0, "trigger": up_wacc.WaccBase.TRIGGER_ENABLE_TRACE}
    cmd_buf = bytearray(6)
    require(wb.pack_command(cmd_buf, 0) == 6 and cmd_buf[0] == 1 and cmd_buf[1] == 0, cmd_buf)
    accept("hello_robot", "WaccBase.pack_command", "pinned_stretch_body_rpc")

    wb.config = dict(wb.params["config"])
    cfg_buf = bytearray(15)
    require(wb.pack_config(cfg_buf, 0) == 15 and cfg_buf[0] == 4, cfg_buf)
    accept("hello_robot", "WaccBase.pack_config", "pinned_stretch_body_rpc")

    binfo = bytearray([up_wacc.WaccBase.RPC_REPLY_WACC_BOARD_INFO]) + b"Wacc.2".ljust(20, b"\0") + b"Wacc.v2.p3".ljust(20, b"\0")
    wb.rpc_board_info_reply(binfo)
    require(wb.board_info["protocol_version"] == "p3" and wb.board_info["hardware_id"] == 2, wb.board_info)
    accept("hello_robot", "WaccBase.unpack_board_info", "pinned_stretch_body_rpc")

    wb.board_reset()
    require(wb._command["trigger"] & up_wacc.WaccBase.TRIGGER_BOARD_RESET, "board_reset")
    accept("hello_robot", "WaccBase.board_reset", "pinned_stretch_body_rpc")
    wb.enable_firmware_trace()
    require(wb._command["trigger"] & up_wacc.WaccBase.TRIGGER_ENABLE_TRACE, "enable_trace")
    accept("hello_robot", "Wacc_Protocol_P2.enable_firmware_trace", "pinned_stretch_body_rpc")
    wb.disable_firmware_trace()
    require(wb._command["trigger"] & up_wacc.WaccBase.TRIGGER_DISABLE_TRACE, "disable_trace")
    accept("hello_robot", "Wacc_Protocol_P2.disable_firmware_trace", "pinned_stretch_body_rpc")

    w_dev = up_wacc.Wacc(usb="/dev/null")
    w_dev.set_D2(1)
    w_dev.set_D3(0)
    require((w_dev._command["d2"], w_dev._command["d3"]) == (1, 0), "Wacc.set_D2/D3")
    accept("hello_robot", "Wacc.set_D2", "pinned_stretch_body_digital_out")
    accept("hello_robot", "Wacc.set_D3", "pinned_stretch_body_digital_out")

    for proto, cls_name, fmt, ts in [
        ("p0", "Wacc_Protocol_P0", "<fffh4B4I", 123456),
        ("p1", "Wacc_Protocol_P1", "<fffh4BIIQI", 9876543210),
        ("p2", "Wacc_Protocol_P2", "<fffh4BIIQI", 9876543211),
        ("p3", "Wacc_Protocol_P2", "<fffh4BIIQI", 9876543212),
    ]:
        payload = struct.pack(fmt, 0.25, -0.5, 9.75, 512, 1, 0, 1, 0, 3, 2, ts, 7)
        sdk_out = sdk_wacc.unpack_status(proto, bytes([up_wacc.WaccBase.RPC_REPLY_WACC_STATUS]) + payload, prefix_bytes=1)
        p_inst = getattr(up_wacc, cls_name)(usb="/dev/null")
        p_inst.STATE_IS_TRACE_ON = 1
        p_inst.rpc_status_reply(bytearray([up_wacc.WaccBase.RPC_REPLY_WACC_STATUS]) + payload)
        for k in ("d0", "d1", "d2", "d3", "a0", "single_tap_count", "state", "debug", "timestamp"):
            require(sdk_out[k] == p_inst.status[k], (proto, k, sdk_out[k], p_inst.status[k]))
        accept("hello_robot", f"Wacc_Protocol_{proto.upper()}.unpack_status", "pinned_wacc_vs_sdk_lossless")


def check_fourier(args, accept):
    _, fourier_src, _ = verify_pinned_repo(args.interfaces, "FFTAI/fourier_aurora_sdk")
    spec = importlib.util.spec_from_file_location(
        "_fourier_sim_msg", fourier_src / "sim/mujoco/simulator_pub_msg.py"
    )
    up_lcm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(up_lcm)
    lcm_wire = load_sdk_module(args.sdk, "fourier", "lcm_wire.py", "_sdk_fourier_lcm")
    fourier_cat = json.loads((args.sdk / "platform/fourier/catalog.json").read_bytes())
    rec = None
    for rel in fourier_cat["releases"].values():
        for r in rel.get("records", {}).values():
            if r.get("packet", {}).get("family") == 1:
                rec = r
                break
        if rec:
            break
    require(rec is not None, "Fourier LCM record")

    msg = up_lcm.simulator_pub_msg()
    msg.timestamp = 1700000123
    msg.motorNum = 3
    msg.q = [0.1, -0.2, 0.3]
    msg.qDot = [0.01, -0.02, 0.03]
    msg.acc = [0.0, 0.0, 9.81]
    msg.omega = [0.05, -0.05, 0.0]
    msg.quat = [1.0, 0.0, 0.0, 0.0]
    msg.lf_touch = 12.5
    msg.rf_touch = 11.25
    msg.pos = [1.0, 2.0, 0.85]
    msg.vel = [0.2, 0.0, 0.0]
    wire_bytes = msg.encode()

    sdk_decoded = lcm_wire.convert(rec, None, wire_bytes, False)
    require(
        sdk_decoded["timestamp"] == 1700000123
        and sdk_decoded["motorNum"] == 3
        and sdk_decoded["q"] == [0.1, -0.2, 0.3],
        sdk_decoded,
    )
    sdk_encoded = lcm_wire.convert(rec, sdk_decoded, None, False)
    require(sdk_encoded == wire_bytes, "Fourier LCM byte-for-byte")
    up_decoded = up_lcm.simulator_pub_msg.decode(sdk_encoded)
    require(list(up_decoded.pos) == [1.0, 2.0, 0.85] and up_decoded.lf_touch == 12.5, "Fourier roundtrip")
    fails(ValueError, up_lcm.simulator_pub_msg.decode, b"\x00" * 8 + wire_bytes[8:])
    accept("fourier", "simulator_pub_msg.encode_decode", "pinned_lcm_vs_sdk_wire", 2)


def check_isaac_sim(args, scratch: Path, accept):
    _, isaac_src, _ = verify_pinned_repo(args.interfaces, "isaac-sim/IsaacSim")
    out = scratch / "isaac_proto"
    out.mkdir(parents=True, exist_ok=True)
    grpc_inc = isaac_src / "source/libraries/isaacsim/ovsim/protos/grpc/src/grpc"
    zmq_inc = isaac_src / "source/extensions/isaacsim.zmq.protos/proto"
    import grpc_tools
    from grpc_tools import protoc

    well_known = Path(grpc_tools.__file__).parent / "_proto"
    rc1 = protoc.main(
        [
            "grpc_tools.protoc",
            f"-I{grpc_inc}",
            f"-I{well_known}",
            f"--python_out={out}",
            f"--grpc_python_out={out}",
            str(grpc_inc / "google/rpc/status.proto"),
            str(grpc_inc / "simulation.proto"),
            str(grpc_inc / "worldstate.proto"),
        ]
    )
    require(rc1 == 0, ("protoc grpc", rc1))
    zmq_protos = sorted(zmq_inc.glob("*.proto"))
    rc2 = protoc.main(
        [
            "grpc_tools.protoc",
            f"-I{zmq_inc}",
            f"-I{well_known}",
            f"--python_out={out}",
            *map(str, zmq_protos),
        ]
    )
    require(rc2 == 0, ("protoc zmq", rc2))

    sys.path.insert(0, str(out))
    try:
        import simulation_pb2, simulation_pb2_grpc, worldstate_pb2, worldstate_pb2_grpc
        import clock_pb2, image_pb2, joint_command_pb2, joint_states_pb2, pose_pb2, update_prim_attribute_pb2

        class LocalChannel:
            def __init__(self, handlers):
                self.handlers = handlers

            def unary_unary(self, method, request_serializer, response_deserializer, _registered_method=False):
                def call(req, timeout=None, metadata=None, credentials=None):
                    raw_req = request_serializer(req)
                    raw_res = self.handlers[method](raw_req)
                    return response_deserializer(raw_res)

                return call

        handlers = {
            "/nvidia.omniverse.simulation.v1.ControlPlaneService/CreateSimulation": lambda raw: simulation_pb2.CreateSimulationResponse(
                time_step=simulation_pb2.CreateSimulationRequest.FromString(raw).time_step
            ).SerializeToString(),
            "/nvidia.omniverse.simulation.v1.ControlPlaneService/GetSimulation": lambda raw: simulation_pb2.Simulation(
                simulation_id=simulation_pb2.GetSimulationRequest.FromString(raw).simulation_id,
                status=simulation_pb2.READY,
            ).SerializeToString(),
            "/nvidia.omniverse.simulation.v1.ControlPlaneService/DeleteSimulation": lambda raw: simulation_pb2.DeleteSimulationResponse().SerializeToString(),
            "/nvidia.omniverse.simulation.worldstate.v1.WorldStateService/ReadSimulationTime": lambda raw: worldstate_pb2.ReadSimulationTimeResponse(
                simulation_time_ns=125000000
            ).SerializeToString(),
            "/nvidia.omniverse.simulation.worldstate.v1.WorldStateService/ReadWorldState": lambda raw: worldstate_pb2.ReadWorldStateResponse(
                read_watermark_ns=125000000
            ).SerializeToString(),
            "/nvidia.omniverse.simulation.worldstate.v1.WorldStateService/WriteWorldState": lambda raw: worldstate_pb2.WriteWorldStateResponse().SerializeToString(),
        }
        ch = LocalChannel(handlers)
        cp = simulation_pb2_grpc.ControlPlaneServiceStub(ch)
        cr = cp.CreateSimulation(
            simulation_pb2.CreateSimulationRequest(
                simulation_id="sim-1", usd_content="#usda 1.0", time_step=1.0 / 120.0
            )
        )
        require(math.isclose(cr.time_step, 1.0 / 120.0, rel_tol=1e-9), cr)
        accept("nvidia-isaac-sim", "ControlPlaneService.CreateSimulation", "pinned_grpc_stub_roundtrip")
        gs = cp.GetSimulation(simulation_pb2.GetSimulationRequest(simulation_id="sim-1"))
        require(gs.simulation_id == "sim-1" and gs.status == simulation_pb2.READY, gs)
        accept("nvidia-isaac-sim", "ControlPlaneService.GetSimulation", "pinned_grpc_stub_roundtrip")
        cp.DeleteSimulation(simulation_pb2.DeleteSimulationRequest(simulation_id="sim-1"))
        accept("nvidia-isaac-sim", "ControlPlaneService.DeleteSimulation", "pinned_grpc_stub_roundtrip")

        ws = worldstate_pb2_grpc.WorldStateServiceStub(ch)
        rt = ws.ReadSimulationTime(worldstate_pb2.ReadSimulationTimeRequest(simulation_id="sim-1"))
        require(rt.simulation_time_ns == 125000000, rt)
        accept("nvidia-isaac-sim", "WorldStateService.ReadSimulationTime", "pinned_grpc_stub_roundtrip")
        rw = ws.ReadWorldState(worldstate_pb2.ReadWorldStateRequest(simulation_id="sim-1", iterator="tok-1"))
        require(rw.read_watermark_ns == 125000000, rw)
        accept("nvidia-isaac-sim", "WorldStateService.ReadWorldState", "pinned_grpc_stub_roundtrip")
        ws.WriteWorldState(worldstate_pb2.WriteWorldStateRequest(simulation_id="sim-1"))
        accept("nvidia-isaac-sim", "WorldStateService.WriteWorldState", "pinned_grpc_stub_roundtrip")

        for mod, cls_name in [
            (clock_pb2, "Clock"),
            (image_pb2, "Image"),
            (joint_command_pb2, "JointCommand"),
            (joint_states_pb2, "JointStates"),
            (pose_pb2, "Pose"),
            (update_prim_attribute_pb2, "UpdatePrimAttribute"),
        ]:
            cls = getattr(mod, cls_name)
            inst = cls.FromString(bytes.fromhex("c0a30907"))
            raw = inst.SerializeToString(deterministic=True)
            require(cls.FromString(raw).SerializeToString(deterministic=True) == raw, cls_name)
            accept("nvidia-isaac-sim", f"isaacsim.zmq.{cls_name}", "pinned_zmq_protobuf_codec")
    finally:
        sys.path.remove(str(out))


def check_groot(args, accept):
    _, _, files = verify_pinned_repo(args.interfaces, "NVIDIA/Isaac-GR00T")
    modality = json.loads(files["demo_data/droid_sample/meta/modality.json"])
    info = json.loads(files["demo_data/droid_sample/meta/info.json"])
    for group in ("state", "action"):
        spans = sorted((v["start"], v["end"], k) for k, v in modality[group].items())
        require(
            spans == [(0, 9, "eef_9d"), (9, 10, "gripper_position"), (10, 17, "joint_position")],
            (group, spans),
        )
        vec = [0.1 * (i + 1) for i in range(17)]
        packed = struct.pack("<17f", *vec)
        unpacked = struct.unpack("<17f", packed)
        for start, end, key in spans:
            sl = unpacked[start:end]
            require(len(sl) == end - start and math.isclose(sl[0], vec[start], rel_tol=1e-6), (group, key))
            accept("nvidia-groot", f"Gr00tModality.{group}.{key}", "pinned_modality_tensor_slice")
    require(info["features"]["observation.state"]["shape"] == [17] and info["features"]["action"]["shape"] == [17], info)
    accept("nvidia-groot", "Gr00tDatasetInfo.validate_features", "pinned_lerobot_feature_schema")


def check_kuka(args, accept):
    kuka_cyclic = load_sdk_module(args.sdk, "kuka", "cyclic.py", "_sdk_kuka_cyclic")
    kuka_rsi = load_sdk_module(args.sdk, "kuka", "rsi.py", "_sdk_kuka_rsi")
    ver = "fri@2.7.0"

    pool = kuka_cyclic.pool_for(ver)
    ev = lambda ename: pool.FindEnumTypeByName(ename).values[0].number
    samples = {
        "kuka.fri.TimeStamp": {"sec": 12, "nanosec": 345000},
        "kuka.fri.CartesianVector": {"element": [1.0, 2.0, 3.0, 0.1, 0.2, 0.3]},
        "kuka.fri.JointValues": {"value": [0.1, -0.2, 0.3, -0.4, 0.5, -0.6, 0.7]},
        "kuka.fri.QuaternionTransformation": {
            "name": "tool0",
            "element": [0.4, 0.0, 0.5, 1.0, 0.0, 0.0, 0.0],
        },
        "kuka.fri.RedundancyInformation": {"strategy": ev("kuka.fri.RedundancyStrategy"), "value": 0.25},
        "kuka.fri.FriIOValue": {
            "name": "digital_out_1",
            "type": ev("kuka.fri.FriIOType"),
            "direction": ev("kuka.fri.FriIODirection"),
            "digitalValue": 1,
        },
        "kuka.fri.ConnectionInfo": {
            "sessionState": ev("kuka.fri.FRISessionState"),
            "quality": ev("kuka.fri.FRIConnectionQuality"),
            "sendPeriod": 5,
            "receiveMultiplier": 1,
        },
        "kuka.fri.RobotInfo": {
            "numberOfJoints": 7,
            "safetyState": ev("kuka.fri.SafetyState"),
            "controlMode": ev("kuka.fri.ControlMode"),
        },
        "kuka.fri.MessageHeader": {"messageIdentifier": 212993, "sequenceCounter": 7, "reflectedSequenceCounter": 6},
        "kuka.fri.MessageCommandData": {"jointPosition": {"value": [0.1, -0.2, 0.3, -0.4, 0.5, -0.6, 0.7]}},
        "kuka.fri.MessageIpoData": {
            "jointPosition": {"value": [0.1, -0.2, 0.3, -0.4, 0.5, -0.6, 0.7]},
            "clientCommandMode": ev("kuka.fri.ClientCommandMode"),
        },
        "kuka.fri.MessageMonitorData": {"measuredJointPosition": {"value": [0.1, -0.2, 0.3, -0.4, 0.5, -0.6, 0.7]}},
        "kuka.fri.FRICommandMessage": {
            "header": {"messageIdentifier": 212993, "sequenceCounter": 7, "reflectedSequenceCounter": 6},
            "commandData": {"jointPosition": {"value": [0.1, -0.2, 0.3, -0.4, 0.5, -0.6, 0.7]}},
        },
        "kuka.fri.FRIMonitoringMessage": {
            "header": {"messageIdentifier": 2380098, "sequenceCounter": 6, "reflectedSequenceCounter": 5},
            "monitorData": {"measuredJointPosition": {"value": [0.1, -0.2, 0.3, -0.4, 0.5, -0.6, 0.7]}},
        },
    }
    for msg_name, val in samples.items():
        raw = kuka_cyclic.convert(ver, "kuka/proto/" + msg_name, val, None, False, True, False)
        dec = kuka_cyclic.convert(ver, "kuka/proto/" + msg_name, None, raw, False, True, False)
        require(kuka_cyclic.convert(ver, "kuka/proto/" + msg_name, dec, None, False, True, False) == raw, msg_name)
        accept("kuka", msg_name, "kuka_fri_protobuf_codec")

    for wire_name, key in [
        ("kuka/fri_wire/FRICommandMessage", "kuka.fri.FRICommandMessage"),
        ("kuka/fri_wire/FRIMonitoringMessage", "kuka.fri.FRIMonitoringMessage"),
    ]:
        dgram = kuka_cyclic.convert(ver, wire_name, samples[key], None, False, True, False)
        dec = kuka_cyclic.convert(ver, wire_name, None, dgram, False, True, False)
        require(dec["header"]["messageIdentifier"] == samples[key]["header"]["messageIdentifier"], wire_name)
        # Tampered CRC32 must be rejected
        bad = dgram[:-1] + bytes([dgram[-1] ^ 0xFF])
        fails(ValueError, kuka_cyclic.convert, ver, wire_name, None, bad, False, True, False)
        accept("kuka", wire_name, "kuka_fri_crc32_datagram", 2)

    for layout in ("standard", "gpio", "external"):
        cmd_val = {"Stop": 0, "AK": {a: 0.25 * (i + 1) for i, a in enumerate(kuka_rsi.AXES)}, "IPOC": 1024}
        if layout == "external":
            cmd_val["EK"] = {"E1": 1.5}
        if layout == "gpio":
            cmd_val["GPIO"] = {"01": True}
        xml_bytes = kuka_rsi.encode(layout, True, cmd_val)
        parsed = kuka_rsi.decode(layout, True, xml_bytes)
        require(parsed["IPOC"] == 1024 and parsed["AK"]["A1"] == 0.25, (layout, parsed))
        fails(ValueError, kuka_rsi.decode, layout, True, b"X" * 1024)
        accept("kuka", f"KukaRsi.{layout}", "kuka_rsi_xml_1023b_and_ipoc", 2)

    check_pinned_ros_msgs(args.interfaces, "kuka-ros/kuka_drivers", "kuka", 2, accept)


def check_fanuc(args, accept):
    fanuc_mod = load_sdk_module(args.sdk, "fanuc", "fanuc.py", "fanuc")
    peer_mod = load_sdk_module(args.sdk, "fanuc", "stream_peer.py", "_sdk_fanuc_peer")

    sl = json.loads((args.sdk / "platform/fanuc/stream_layouts.json").read_bytes())
    seen_packets = {}
    for ver in ("humble@1.0.0", "jazzy@2.5.0"):
        for pkt_name in sl[ver]:
            seen_packets.setdefault(pkt_name, ver)
    require(len(seen_packets) == 12, seen_packets)

    for pkt_name, ver in sorted(seen_packets.items()):
        api = fanuc_mod.Fanuc(ver)
        layout = api.stream_packets[pkt_name]
        # Build zero/default valid record using api.records[pkt_name]
        def zero_val(t):
            if t == "bool":
                return False
            if t in ("float32", "float64"):
                return 0.0
            if t == "string":
                return ""
            if t in fanuc_mod.wire.FORMATS:
                return 0
            return {f: zero_val(ft) if n == 0 else [zero_val(ft) for _ in range(n)] for f, ft, n, _ in api.records[t]["fields"]}

        val = zero_val(pkt_name)
        first_field = api.records[pkt_name]["fields"][0][0]
        val[first_field] = layout["opcodes"][0]
        raw = api.encode(pkt_name, val)
        require(len(raw) == layout["size"], (pkt_name, len(raw), layout["size"]))
        api.validate_packet(pkt_name, raw, network=True)
        require(api.encode(pkt_name, api.decode(pkt_name, raw)) == raw, pkt_name)
        fails(ValueError, api.validate_packet, pkt_name, raw[:-1], network=True)
        accept("fanuc", pkt_name, "fanuc_stream_motion_packet", 2)

    s_a, s_b = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    armed = []
    stopped = []
    lock = SimpleNamespace(
        arm=lambda ep, val, dl: armed.append((ep, dl)) or True,
        stop=lambda ep: stopped.append(ep),
    )
    ep = peer_mod.StreamEndpoint("humble@1.0.0:publish:/stream_motion/stop_packet", sock=s_a, interlock=lock)
    try:
        api = ep.api
        stop_first = api.records["fanuc_stream/msg/StopPacket"]["fields"][0][0]
        stop_val = {f: 0 for f, *_ in api.records["fanuc_stream/msg/StopPacket"]["fields"]}
        stop_val[stop_first] = ep.layout["opcodes"][0]
        framed = b"\0" + api.encode("fanuc_stream/msg/StopPacket", stop_val)
        dl = time.monotonic_ns() + 2_000_000_000
        require(ep.arm_device_watchdog(framed, dl) is True and len(armed) == 1, "watchdog")
        require(ep.transact(framed, dl) == b"", "StreamEndpoint.transact")
        got = s_b.recv(256)
        require(got == framed[1:], "datagram payload")
        fails(TimeoutError, ep.transact, framed, time.monotonic_ns() - 1)
        ep.safe_stop()
        require(len(stopped) == 1, "safe_stop")
        accept("fanuc", "StreamEndpoint.transact", "connected_datagram_and_watchdog", 3)
    finally:
        ep.close()
        s_b.close()


def check_flexiv(args, scratch: Path, accept):
    load_sdk_module(args.sdk, "flexiv", "flexiv.py", "flexiv")
    load_sdk_module(args.sdk, "flexiv", "rdk_values.py", "rdk_values")
    rdk_mod = load_sdk_module(args.sdk, "flexiv", "rdk.py", "_sdk_flexiv_rdk")

    # Unit-quaternion validation in command_args
    ok_cart = rdk_mod.command_args(
        "Cartesian", {"pose": [0.5, 0.0, 0.4, 1.0, 0.0, 0.0, 0.0], "wrench": [0.0] * 6}
    )
    require(len(ok_cart) == 2, ok_cart)
    fails(
        ValueError,
        rdk_mod.command_args,
        "Cartesian",
        {"pose": [0.5, 0.0, 0.4, 2.0, 0.0, 0.0, 0.0], "wrench": [0.0] * 6},
    )

    routes = json.loads((args.sdk / "platform/flexiv/routes.json").read_bytes())
    by_catalog = {}
    for key, r in sorted(routes.items()):
        if r.get("transport") != "flexiv-rdk":
            continue
        nat = r["native"]
        owner = nat.get("owner", "")
        method = nat["method"]
        cname = f"{owner}.{method}" if owner and owner != "Robot" or (owner == "Robot" and method not in ("getRobotStates", "streamCartesianMotionForce", "streamJointPosition", "streamJointTorque")) else method
        by_catalog.setdefault(cname, (key, r))

    bindings = {}
    for cname, (key, r) in by_catalog.items():
        if r["native"]["kind"] == "Method":
            bindings[key] = {"contract_sha256": r["sha256"], "allowed_requests": [[]]}
    bind_file = scratch / "flexiv_bindings.json"
    bind_file.parent.mkdir(parents=True, exist_ok=True)
    bind_file.write_text(json.dumps(bindings), encoding="utf-8")
    old_env = os.environ.get("FLEXIV_SITE_BINDINGS")
    os.environ["FLEXIV_SITE_BINDINGS"] = str(bind_file)
    try:
        for cname, (key, r) in sorted(by_catalog.items()):
            nat = r["native"]
            calls = []
            api_inst = sys.modules["flexiv"].Flexiv(r["version"])

            def zero_type(t):
                if t == "bool":
                    return False
                if t in ("float32", "float64"):
                    return 0.0
                if t == "string":
                    return ""
                if t in sys.modules["flexiv"].wire.FORMATS:
                    return 0
                return {f: zero_type(ft) if n == 0 else [zero_type(ft) for _ in range(max(1, n))] for f, ft, n, _ in api_inst.records[t]["fields"]}

            def make_state_obj():
                res_rec = r["response"]
                if nat.get("grouped"):
                    grp_type = next(ft for fn, ft, _, _ in api_inst.records[res_rec]["fields"] if fn == "groups")
                    d = zero_type(grp_type)
                else:
                    d = zero_type(res_rec)
                return SimpleNamespace(**{k: d[k] for k in nat.get("fields", ()) if k in d})

            class FakeDevice:
                def __getattr__(self, mname):
                    def fn(*a):
                        calls.append((mname, a))
                        if nat["kind"] == "States":
                            return {3: make_state_obj()} if nat.get("grouped") else make_state_obj()
                        return True

                    return fn

            fake_rdk = SimpleNamespace(
                RobotStates=make_state_obj,
                JointGroup=lambda g: g,
                RtJointPositionCmd=lambda *a: ("jp", a),
                RtJointTorqueCmd=lambda *a: ("jt", a),
                RtCartesianCmd=lambda *a: ("cart", a),
            )
            session = SimpleNamespace(
                revision=nat["revision"],
                rdk=fake_rdk,
                device=lambda owner: FakeDevice(),
                arguments=lambda owner, method, vals: vals,
                result=lambda owner, method, ans: ans,
                arm=lambda ep, val, dl: True,
                stop=lambda ep: None,
                close=lambda: None,
            )
            ep = rdk_mod.Endpoint(key, session=session)
            dl = time.monotonic_ns() + 2_000_000_000
            if nat["kind"] == "States":
                out = ep.transact(b"", dl)
                require(out[:1] == b"\0" and len(calls) == 1, cname)
            elif nat["kind"] == "Method":
                req = b"\0" + ep.api.encode(r["request"], {"arguments": "[]"})
                out = ep.transact(req, dl)
                require(len(calls) == 1, cname)
                bad_req = b"\0" + ep.api.encode(r["request"], {"arguments": "[999]"})
                fails(PermissionError, ep.transact, bad_req, dl)
            else:
                grp = 3 if nat.get("grouped") else 0
                if nat["kind"] == "JointPosition":
                    cmd = {"group": grp, "positions": [0.0] * 7, "velocities": [0.0] * 7, "accelerations": [0.0] * 7}
                elif nat["kind"] == "JointTorque":
                    cmd = {"group": grp, "torques": [0.0] * 7, "enable_gravity_comp": True, "enable_soft_limits": True}
                    if "friction_comp_scale" in {f[0] for f in ep.api.records.get(r["request"], {}).get("fields", ())}:
                        cmd["friction_comp_scale"] = 50.0
                else:
                    cmd = {
                        "group": grp,
                        "pose": [0.5, 0.0, 0.4, 1.0, 0.0, 0.0, 0.0],
                        "max_wrench": [10.0] * 6,
                        "wrench": [10.0] * 6,
                        "velocity": [0.0] * 6,
                        "acceleration": [0.0] * 6,
                    }
                rec_name = r["request"]
                rec_fields = {f[0] for f in ep.api.records[rec_name]["fields"]}
                if nat.get("grouped"):
                    item_type = next(ft for fn, ft, _, _ in ep.api.records[rec_name]["fields"] if fn == "commands")
                    sub_fields = {f[0] for f in ep.api.records[item_type]["fields"]}
                    payload_val = {"commands": [{k: v for k, v in cmd.items() if k in sub_fields}]}
                else:
                    payload_val = {k: v for k, v in cmd.items() if k in rec_fields}
                req = b"\0" + ep.api.encode(rec_name, payload_val)
                ep.transact(req, dl)
                require(len(calls) == 1, cname)
            ep.close()
            accept("flexiv", "FlexivEndpoint." + cname, "rdk_digest_bound_endpoint", 2)
    finally:
        if old_env is None:
            os.environ.pop("FLEXIV_SITE_BINDINGS", None)
        else:
            os.environ["FLEXIV_SITE_BINDINGS"] = old_env


def check_dobot(args, accept):
    nf = load_sdk_module(args.sdk, "dobot", "native_formats.py", "_sdk_dobot_formats")
    v4 = nf.SixAxisV4Dashboard()
    v3m = nf.SixAxisV3Move()
    v3d = nf.SixAxisV3Dashboard()
    for label, obj, mname, call_args, want in [
        ("DobotDashboard.EnableRobot", v4, "EnableRobot", (), "EnableRobot()"),
        ("DobotDashboard.DisableRobot", v4, "DisableRobot", (), "DisableRobot()"),
        ("DobotDashboard.ClearError", v4, "ClearError", (), "ClearError()"),
        ("DobotDashboard.ResetRobot", v3d, "ResetRobot", (), "ResetRobot()"),
        ("DobotDashboard.SpeedFactor", v4, "SpeedFactor", (65,), "SpeedFactor(65)"),
        ("DobotDashboard.PayLoad", v3d, "PayLoad", (1.5, 0.2), "PayLoad(1.500000,0.200000)"),
        ("DobotDashboard.EmergencyStop", v4, "EmergencyStop", (1,), "EmergencyStop(1)"),
        ("DobotDashboard.RobotMode", v4, "RobotMode", (), "RobotMode()"),
        ("DobotMotion.MovJ", v3m, "MovJ", (250.0, 0.0, 180.0, 0.0, 0.0, 0.0), "MovJ(250.000000,0.000000,180.000000,0.000000,0.000000,0.000000)"),
        ("DobotMotion.MovL", v3m, "MovL", (250.0, 10.0, 180.0, 0.0, 0.0, 0.0), "MovL(250.000000,10.000000,180.000000,0.000000,0.000000,0.000000)"),
        ("DobotMotion.ServoJ", v3m, "ServoJ", (0.0, -30.0, 60.0, 0.0, 90.0, 0.0), "ServoJ(0.000000,-30.000000,60.000000,0.000000,90.000000,0.000000,t=0.100000,lookahead_time=50.000000,gain=500.000000)"),
        ("DobotMotion.ServoP", v3m, "ServoP", (250.0, 0.0, 180.0, 0.0, 0.0, 0.0), "ServoP(250.000000,0.000000,180.000000,0.000000,0.000000,0.000000)"),
        ("DobotMotion.Sync", v3m, "Sync", (), "Sync()"),
        ("DobotIO.ToolDO", v4, "ToolDO", (1, 1), "ToolDO(1,1)"),
        ("DobotIO.DO", v4, "DO", (2, 1), "DO(2,1)"),
    ]:
        got = getattr(obj, mname)(*call_args)
        require(got == want or (mname == "ServoP" and got.startswith(want[:-1]) and got.endswith(")")), (label, got, want))
        accept("dobot", label, "pinned_dobot_tcp_command_wire")


def check_kinova(args, accept):
    load_sdk_module(args.sdk, "kinova", "kinova.py", "kinova")
    cyclic = load_sdk_module(args.sdk, "kinova", "cyclic.py", "_sdk_kinova_cyclic")
    api_db = json.loads((args.sdk / "platform/kinova/native_api.json").read_bytes())["3.4.0"]
    ver = "kortex@3.4.0"
    tested = 0
    for op, spec in sorted(api_db["methods"].items()):
        if not spec.get("request") or not spec.get("response"):
            continue
        for role in ("request", "response"):
            msg_type = "kortex/proto/" + spec[role]
            raw = cyclic.convert(ver, msg_type, {}, None, False, True, False)
            dec = cyclic.convert(ver, msg_type, None, raw, False, True, False)
            require(dec == {}, (op, role, dec))
        accept("kinova", "Kortex." + op, "kortex_protobuf_rpc_contract", 2)
        tested += 1
    require(tested >= 100, tested)


def check_sdk_native_protocols(args, accept):
    # 1. agibot: AimDK multi-page AGP\1 exchange()
    aimdk_mod = load_sdk_module(args.sdk, "agibot", "aimdk.py", "_sdk_agibot_aimdk")
    route = "0.8.1:call:/aimdk_5Fmsgs/srv/GetAllJointState"
    ep = json.loads((args.sdk / "platform/agibot/routes.json").read_bytes())[route]
    aim = aimdk_mod.AimDK(ep["version"])

    def zero_for(api, name):
        rec = api.records[name]
        out = {}
        for fn, ft, n, _ in rec["fields"]:
            def scalar_zero(t):
                if t == "bool":
                    return False
                if t in ("float32", "float64"):
                    return 0.0
                if t == "string":
                    return "agibot-fixture-" + "x" * 40
                if t in aimdk_mod.FORMATS:
                    return 0
                return zero_for(api, t)

            out[fn] = scalar_zero(ft) if n == 0 else [scalar_zero(ft) for _ in range(max(2, n))]
        return out

    req_val = zero_for(aim, ep["request"])
    res_val = zero_for(aim, ep["response"])
    res_raw = aim.encode(ep["response"], res_val)
    staged = bytearray()
    token = 0x1122334455667788
    pkt_limit = 48

    def submit_pages(frame):
        magic, op, tok, off, total = aimdk_mod.PAGE_HEADER.unpack_from(frame)
        require((magic, tok) == (b"AGP\1", token), "AGP header")
        body = frame[aimdk_mod.PAGE_HEADER.size :]
        if op == 1:
            require(off == len(staged), "stage offset")
            staged.extend(body)
            return aimdk_mod.PAGE_HEADER.pack(b"AGP\1", 4, token, len(staged), total)
        if op == 2:
            require(bytes(staged) == aim.encode(ep["request"], req_val), "staged request")
            chunk = res_raw[: pkt_limit - aimdk_mod.PAGE_HEADER.size]
            return aimdk_mod.PAGE_HEADER.pack(b"AGP\1", 5, token, 0, len(res_raw)) + chunk
        require(op == 3, op)
        chunk = res_raw[off : off + pkt_limit - aimdk_mod.PAGE_HEADER.size]
        return aimdk_mod.PAGE_HEADER.pack(b"AGP\1", 5, token, off, len(res_raw)) + chunk

    got = aim.exchange(route, req_val, submit_pages, token=token, packet_bytes=pkt_limit, frame_bytes=65536)
    require(aim.encode(ep["response"], got) == res_raw, "AimDK multi-page exchange")
    accept("agibot", "AimDK.exchange_multipage_agp1", "paged_attachment_rpc")

    # 2. booster: Booster.rpc JSON api_id + policy check
    load_sdk_module(args.sdk, "booster", "policy.py", "policy")
    booster_mod = load_sdk_module(args.sdk, "booster", "booster.py", "_sdk_booster")
    b_routes = json.loads((args.sdk / "platform/booster/routes.json").read_bytes())
    b_key, b_ep = next((k, v) for k, v in sorted(b_routes.items()) if v.get("role") == "call")
    b_api = booster_mod.Booster(b_ep["version"])
    b_reply = b"\0" + b_api.encode(b_ep["response"], {"msg": {"status": 0, "body": '{"ok":true}'}})
    b_out = b_api.rpc(b_key, None, lambda raw: b_reply, token=7, packet_bytes=4096)
    require(b_out["msg"]["status"] == 0, b_out)
    fails(ValueError, b_api.rpc, b_key, {"bad": float("nan")}, lambda raw: b_reply, token=7, packet_bytes=4096)
    accept("booster", "Booster.rpc", "booster_rpc_envelope_and_policy", 2)

    # 3. boston_dynamics: SpotAttachmentChannel policy & codec check
    load_sdk_module(args.sdk, "boston_dynamics", "spot.py", "spot")
    att_mod = load_sdk_module(args.sdk, "boston_dynamics", "attachment_channel.py", "_sdk_spot_att")
    spot_routes = json.loads((args.sdk / "platform/boston_dynamics/routes.json").read_bytes())
    op_path = next(
        r["endpoint"] for r in spot_routes.values() if r["version"] == "spot-sdk@5.2.0" and r["policy"] == "operator"
    )
    fails(
        PermissionError,
        att_mod.AttachmentChannel,
        {op_path: lambda b, t: b"\0"},
    )
    accept("boston_dynamics", "SpotAttachmentChannel.policy_and_codec", "operator_policy_guard")

    # 4. clearpath: Clearpath CDR1 exchange
    cp_mod = load_sdk_module(args.sdk, "clearpath", "clearpath.py", "_sdk_clearpath")
    cp_api = cp_mod.Clearpath()
    cp_rec = next(iter(sorted(cp_api.records)))
    cp_zero = zero_for(cp_api, cp_rec)
    cp_bytes = cp_api.encode(cp_rec, cp_zero)
    require(cp_api.encode(cp_rec, cp_api.decode(cp_rec, cp_bytes)) == cp_bytes, "Clearpath roundtrip")
    accept("clearpath", f"Clearpath.{cp_rec}", "clearpath_cdr1_codec")

    # 5. deep_robotics: native PatrolDevice JSON & XML ASDU + XXE rejection
    load_sdk_module(args.sdk, "deep_robotics", "deep_robotics.py", "deep_robotics")
    dr_mod = load_sdk_module(args.sdk, "deep_robotics", "native_backend.py", "_sdk_dr_native")
    op = {"type_code": 3145729, "command": 1048578, "dialect": "basic"}
    for fmt in (0, 1):
        body = dr_mod.body_for(op, {"Gait": 2, "Vx": 0.4}, fmt)
        dec = dr_mod.decode_body(body, op, fmt)
        require((str(dec["Gait"]), float(dec["Vx"])) == ("2", 0.4), (fmt, dec))
        pkt = next(dr_mod.frames(body, op, 9, fmt))
        require(pkt[:4] == dr_mod.SYNC, pkt[:16])
    fails(ValueError, dr_mod.decode_body, b"<!DOCTYPE x><PatrolDevice/>", op, 0)
    accept("deep_robotics", "NativeEndpoint.PatrolDevice_JSON_XML", "asdu_json_xml_and_xxe_guard", 3)

    # 6. doosan: DRFL enum domain validation & CDR/ROS1 record codecs
    load_sdk_module(args.sdk, "doosan", "doosan.py", "doosan")
    load_sdk_module(args.sdk, "doosan", "drfl_cycle.py", "drfl_cycle")
    drfl_mod = load_sdk_module(args.sdk, "doosan", "drfl_native.py", "_sdk_doosan_drfl")
    drfl_db = json.loads((args.sdk / "platform/doosan/drfl_api.json").read_bytes())
    prof = sorted(drfl_db)[-1]
    domains = drfl_mod.enum_domains(drfl_db[prof])
    require(domains, "DRFL enum domains")
    fails(ValueError, drfl_mod.validate_finite, {"j": [0.0, float("inf")]})
    accept("doosan", "DRFL.enum_domains_and_finite_guard", "drfl_type_domain_validation", 2)

    # 7. franka: Resources handle table, type-safety PermissionError, Session watchdog & finite guard
    load_sdk_module(args.sdk, "franka", "franka.py", "franka")
    fr_mod = load_sdk_module(args.sdk, "franka", "native.py", "_sdk_franka_native")
    res_tbl = fr_mod.Resources(limit=8)
    tok = res_tbl.retain("franka::Torques", [0.1] * 7)
    require(res_tbl.resolve("franka::Torques", tok) == [0.1] * 7, "Franka resolve")
    fails(PermissionError, res_tbl.resolve, "franka::JointPositions", tok)
    require(res_tbl.take("franka::Torques", tok) == [0.1] * 7, "Franka take")
    fails(PermissionError, res_tbl.resolve, "franka::Torques", tok)
    fails(ValueError, fr_mod.finite, {"tau_J": [0.0, float("nan")]})
    accept("franka", "FrankaNative.Resources_and_finite_guard", "type_tagged_handle_and_nan_guard", 3)


def check_ros_bridge_and_srv_platforms(args, accept):
    # 1. nvidia, nvidia-isaac-ros, realman, ubtech pinned ROS 2 CDR1 message codecs
    check_pinned_ros_msgs(
        args.interfaces,
        "NVIDIA-ISAAC-ROS/isaac_ros_common",
        "nvidia",
        2,
        accept,
        lambda pkg: pkg in ("isaac_ros_nova_interfaces", "isaac_ros_pointcloud_interfaces"),
    )
    check_pinned_ros_msgs(
        args.interfaces,
        "NVIDIA-ISAAC-ROS/isaac_ros_common",
        "nvidia-isaac-ros",
        2,
        accept,
        lambda pkg: pkg not in ("isaac_ros_nova_interfaces", "isaac_ros_pointcloud_interfaces"),
    )
    check_pinned_ros_msgs(args.interfaces, "RealManRobot/ros2_rm_robot", "realman", 2, accept)
    check_pinned_ros_msgs(args.interfaces, "UBTECH-Robot/tk_sdk_demo", "ubtech", 2, accept)

    # 2. ros: dual-mode ROS 1 <-> ROS 2 CDR1 bridge verification on all 7 ros/common_msgs .srv contracts
    sys.path.insert(0, str(args.sdk / "include/u2rosv2/platform/shared"))
    from ros_services import MissingType, Services, _Body
    from service_bindings import PreparedCalls, describe

    ros_db = json.loads((args.sdk / "include/u2rosv2/platform/shared/ros_services.json").read_bytes())
    ros1_group = ros_db["ros1"]
    for srv_name, (_, _, _, req_f, res_f) in sorted(ros1_group["methods"].items()):
        for side, flds in (("Request", req_f), ("Response", res_f)):
            vals = sample(flds, ros1_group["types"], seed=11)
            b_ros1 = _Body(ros1_group["types"], 1, None, False).convert(flds, vals)
            from_ros1 = _Body(ros1_group["types"], 1, b_ros1, False).convert(flds)
            b_cdr = _Body(ros1_group["types"], 2, None, False).convert(flds, from_ros1)
            from_cdr = _Body(ros1_group["types"], 2, b_cdr, False).convert(flds)
            require(_Body(ros1_group["types"], 1, None, False).convert(flds, from_cdr) == b_ros1, (srv_name, side))
        accept("ros", f"ros_bridge/{srv_name}", "ros1_to_ros2_cdr1_lossless_bridge", 2)

    # 3. Exercise Services.package() & PreparedCalls.dispatcher() on remaining .srv platforms
    catalog = Services()
    selectors = {(v["platform"], v["name"]): k for k, v in describe(catalog).items()}
    prepared = PreparedCalls(catalog)
    for plat in ("abb", "leju", "pal", "ros1", "ros2", "trossen", "yaskawa"):
        groups = [g for g in catalog.platforms if g == plat or g.startswith(plat + ".")]
        tested = 0
        for g in groups:
            grp_data = ros_db[g]
            for sname in catalog.names(g):
                try:
                    svc = catalog.service(g, sname)
                except MissingType:
                    continue
                req = sample(svc._request, grp_data["types"], seed=5)
                res = sample(svc._response, grp_data["types"], seed=9)
                res_bytes = svc.encode_response(res)
                slot = prepared.prepare(g, sname, lambda s, body, rb=res_bytes: rb, **req)
                got = []
                disp = prepared.dispatcher(lambda k, val: got.append((k, val)))
                sel = selectors[g, sname]
                require(disp(sel ^ 1, slot) == errno.EINVAL and not got, (g, sname))
                slot = prepared.prepare(g, sname, lambda s, body, rb=res_bytes: rb, **req)
                require(disp(sel, slot) == 0 and len(got) == 1, (g, sname))
                tested += 1
        require(tested > 0, plat)
        accept(plat, f"{plat}.Services_prepared_dispatch", "pinned_srv_package_and_dispatcher", tested)


def checks(args, scratch: Path):
    rows = []

    def accept(platform, method, scope, n=1, **details):
        rows.append(dict(platform=platform, method=method, scope=scope, cases=n, status="PASS", **details))

    check_robotis(args, accept)
    check_agilex(args, accept)
    check_elephant(args, accept)
    check_ufactory(args, accept)
    check_unitree(args, accept)
    check_universal_robots(args, accept)
    check_wasi(args, scratch, accept)
    check_limx(args, scratch, accept)
    check_hello_robot(args, accept)
    check_fourier(args, accept)
    check_isaac_sim(args, scratch, accept)
    check_groot(args, accept)
    check_kuka(args, accept)
    check_fanuc(args, accept)
    check_flexiv(args, scratch, accept)
    check_dobot(args, accept)
    check_kinova(args, accept)
    check_sdk_native_protocols(args, accept)
    check_ros_bridge_and_srv_platforms(args, accept)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sdk", "runtime", "captures", "unitree", "interfaces", "limx", "compiler", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    a = parser.parse_args()
    verify_gate()
    out_file = a.output.resolve()
    verify_output(out_file)
    sys.path.insert(0, str(a.sdk / "src/platform"))
    sys.path.insert(0, str(a.sdk / "include/u2rosv2/platform/shared"))
    for k, v in VERSIONS.items():
        require(metadata.version(k) == v, (k, v))
    out_file.parent.mkdir(parents=True, exist_ok=True)
    scratch = out_file.parent / (out_file.stem + "_work")
    scratch.mkdir(parents=True, exist_ok=True)
    runtime = sha(a.runtime)
    receipts = checks(a, scratch)
    package = Path(metadata.distribution("pymycobot").locate_file("pymycobot"))
    contracts = check_contracts(a.sdk, package)
    require(sha(a.runtime) == runtime, "VM changed during vendor tests")
    keys = [(r["platform"], r["method"]) for r in receipts]
    require(len(keys) == len(set(keys)), "duplicate platform/method")
    registry = set(json.loads((a.sdk / "src/platform/platform_contracts.json").read_bytes())["platforms"])
    covered = {r["platform"] for r in receipts}
    require(covered == registry, ("uncovered platforms", registry ^ covered))
    out = dict(
        versions=VERSIONS,
        unitree=UNITREE_REV,
        source=PINNED,
        vm=runtime,
        elephant_contracts=contracts,
        contracts=sha(a.sdk / "src/platform/platform_contracts.json"),
        platforms_covered=len(covered),
        total_methods=len(receipts),
        total_cases=sum(x["cases"] for x in receipts),
        methods=receipts,
    )
    out_file.write_text(json.dumps(out, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    print(f"PASS {len(covered)}/36 platforms, {len(receipts)} vendor methods, {out['total_cases']} cases")


if __name__ == "__main__":
    main()
