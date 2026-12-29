"""OEM method fixtures with no LinuxCNC, ROS graph, sockets or device constructors."""

import ast
import enum
import logging
import math
import sys
from types import ModuleType
from types import SimpleNamespace as NS

from evidence import check


def phoenix(source, module_name, crc16):
    # Its platform check invokes lsb_release, then imports native controller
    # modules. Compile the original classes, enums and scalar constants only.
    import pymycobot.pro630common as pins

    tree = ast.parse(source.read_bytes(), filename=str(source))
    defs = [node for node in tree.body if isinstance(node, (ast.ClassDef, ast.Assign))]
    (jog,) = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "JogMode"]
    check(
        {n.name for n in defs if isinstance(n, ast.ClassDef)}
        == {"Phoenix", "TaskMode", "RobotMoveState", "JogDirection", "Robots", "JointState"},
        "Phoenix definitions",
    )
    mod = ModuleType(module_name)
    mod.__file__ = str(source)
    mod.Enum = enum.Enum
    for name in ("Axis", "Joint", "DI", "DO", "AI", "AO"):
        setattr(mod, name, getattr(pins, name))
    # Symbolic constants are fixture inputs, not a LinuxCNC ABI.
    mod.elerob = NS(
        ANGULAR=2,
        LINEAR=1,
        MODE_AUTO=2,
        MODE_MDI=3,
        MODE_MANUAL=1,
        INTERP_IDLE=1,
        INTERP_READING=2,
        INTERP_WAITING=4,
        EXEC_DONE=1,
        STATE_ESTOP=1,
        STATE_ESTOP_RESET=2,
        STATE_OFF=3,
        STATE_ON=4,
        TRAJ_MODE_FREE=1,
        TRAJ_MODE_TELEOP=3,
        JOG_STOP=0,
        JOG_CONTINUOUS=1,
        JOG_INCREMENT=2,
        AUTO_PAUSE=1,
        AUTO_RESUME=2,
        AUTO_RUN=3,
        NML_ERROR=1,
        OPERATOR_ERROR=2,
    )
    mod.Message = NS
    mod.CPUTemperature = lambda: NS(temperature=37.5)
    mod.crc = NS(
        Crc16=NS(MODBUS=NS(value=0xA001)),
        Calculator=lambda poly: NS(checksum=lambda data: int.from_bytes(crc16(data), "big")),
    )
    mod.logging = logging
    mod.math = math
    mod.sleep = lambda _: None
    mod.time = NS(sleep=mod.sleep)
    sys.modules[module_name] = mod
    exec(compile(ast.Module([jog, *defs], []), str(source), "exec"), mod.__dict__)
    return mod


def controller(obj, trace, capture):
    m = sys.modules[type(obj).__module__]
    obj.robot_state = m.RobotMoveState.IDLE_STATE
    obj.command_id = 0
    obj.current_robot = 0
    obj.bus = None
    # Keep all native state reads deterministic and record writes separately.
    obj.s = NS(
        poll=lambda: None,
        task_mode=1,
        task_state=4,
        motion_mode=1,
        interp_state=1,
        exec_state=1,
        paused=False,
        inpos=True,
        estop=False,
        enabled=True,
        homed=[1] * 6,
        axis_mask=63,
        joint_actual_position=[0.1] * 6,
        joint_position=[0.2] * 6,
        position=[1.0] * 9,
        actual_position=[0.5] * 9,
        gcodes=[1, 2, 3],
        motion_line=2,
        current_line=2,
        read_line=4,
        acceleration=3.1,
        velocity=2.1,
        current_vel=2.2,
        max_velocity=3.3,
        max_acceleration=5.5,
        feedrate=0.5,
        command="offline",
        file="fixture.ngc",
    )
    obj.e = NS(poll=lambda: None)
    obj.c = NS(
        **{
            k: capture("linuxcnc." + k, 0)
            for k in "wait_complete state teleop_enable auto mode jog abort mdi feedrate home program_open maxvel".split()
        }
    )

    class Pins(dict):
        def __setitem__(self, k, v):
            trace.append(("hal.write", k, v))
            super().__setitem__(k, v)

    obj.g = Pins(
        {
            kind + "-" + str(i).zfill(2): 0
            for kind in ("digital-in", "digital-out", "analog-in", "analog-out", "U32-in")
            for i in range(64)
        }
    )
    obj.g.update(
        {
            str(k) + "." + end + "_limit": v
            for k in [*range(6), *(a.name for a in m.Axis)]
            for end, v in (("min", -10), ("max", 10))
        }
    )
    dict.__setitem__(obj.g, "analog-in-" + str(m.AI.ROBOT.value).zfill(2), m.Robots.MY_COBOT_PRO_630.value)
    obj.hal_serial = Pins()

    def response(prefix=(), *args, **kwargs):
        trace.append(("can.receive", list(prefix), args, kwargs))
        if "messages_num" in kwargs:
            size = trace[-2][1][0][2]
            messages = [
                m.Message(data=[2 + min(5, size - i), 0xB4, (size - i + 4) // 5] + [1] * min(5, size - i))
                for i in range(0, size, 5)
            ]
            check(len(messages) == kwargs["messages_num"] and size > 0, "CAN fixture size")
            return messages[0] if len(messages) == 1 else messages
        return m.Message(data=[*prefix, *([1] * (8 - len(prefix)))])

    obj._receive_can = response


def arguments(model, method, pairs, vec):
    if model == "Phoenix":
        m = sys.modules["pymycobot.mycobotpro630"]
        pairs.update(
            joint=m.Joint.J2,
            axis=m.Axis.Y,
            direction=m.JogDirection.POSITIVE,
            jog_mode=m.JogMode.JOG_JOINT,
            joint_or_axis=m.Joint.J2,
            task_mode=m.TaskMode.AUTO,
            m=m.TaskMode.MDI,
            coords_1=vec,
            coords_2=vec,
            angles_1=vec,
            angles_2=vec,
            bytes=[1, 3, 4],
            program_file_path="fixture.ngc",
            s="STATE_ON",
        )
        if method == "tool_set_value":
            pairs.update(parameter=[0, 1])
        pins = {
            "get_analog_in": m.AI,
            "get_analog_out": m.AO,
            "set_analog_out": m.AO,
            "get_digital_in": m.DI,
            "get_digital_out": m.DO,
            "set_digital_out": m.DO,
        }
        if method in pins:
            pairs["pin_number"] = next(iter(pins[method]))
    if model == "ElephantRobot":
        m = sys.modules["pymycobot.elephantrobot"]
        if method == "is_in_position":
            pairs.update(jog_mode=m.JogMode.JOG_JOINT)
        if method == "get_joint_loss_pkg":
            pairs.update(joint_number=m.Joint.J2)
        if method == "release_joint_brake":
            pairs.update(joint=m.Joint.J2)
    if model == "MapNavigation":
        pairs.update(direction=[1, 0, 0], control_time=3, speed=0.25, point_index=1, identifier="fixture")


def navigation(obj, trace):
    mod = sys.modules[type(obj).__module__]

    def point():
        return NS(x=0.0, y=0.0, z=0.0)

    def pose():
        return NS(position=point(), orientation=NS(x=0.0, y=0.0, z=0.0, w=1.0))

    def header():
        return NS(frame_id="map", seq=0, stamp=NS(secs=0, nsecs=0))

    def flatten(v):
        if isinstance(v, NS):
            return {k: flatten(x) for k, x in vars(v).items()}
        if isinstance(v, list):
            return [flatten(x) for x in v]
        return v

    mod.Twist = lambda: NS(linear=point(), angular=point())
    mod.PoseStamped = lambda: NS(header=header(), pose=pose())
    mod.PoseWithCovarianceStamped = lambda: NS(header=header(), pose=NS(pose=pose(), covariance=[]))

    class Duration(float):
        @staticmethod
        def from_sec(n):
            return Duration(n)

    class Stamp(float):
        @staticmethod
        def now():
            return 7

    mod.rospy = NS(Time=Stamp, Duration=Duration, sleep=lambda seconds: None, loginfo=lambda *args: None)
    mod.quaternion_from_euler = lambda x, y, z: (0.0, 0.0, math.sin(z / 2), math.cos(z / 2))
    mod.MoveBaseAction = type("MoveBaseAction", (), {})
    mod.MoveBaseGoal = lambda: NS(target_pose=mod.PoseStamped())
    mod.Point = lambda x, y, z: NS(x=x, y=y, z=z)
    mod.GoalStatus = NS(SUCCEEDED=3)
    mod.actionlib = NS(
        SimpleActionClient=lambda *a: NS(
            wait_for_server=lambda t: True,
            send_goal=lambda msg: trace.append(("ros.goal", flatten(msg))),
            wait_for_result=lambda t: True,
            get_state=lambda: 3,
        )
    )
    mod.tf_conversions = NS(
        transformations=NS(euler_from_quaternion=lambda q: (0.0, 0.0, 2 * math.atan2(q[2], q[3])))
    )
    obj.tf_buffer = NS(
        lookup_transform=lambda *a: NS(
            transform=NS(translation=NS(x=2.5, y=-1.5), rotation=pose().orientation)
        )
    )
    obj.LastError = None

    for publisher in ("pub", "pub_setpose", "pub_tempPose", "goal_pub"):
        setattr(
            obj,
            publisher,
            NS(publish=lambda msg, p=publisher: trace.append(("ros.publish", p, flatten(msg)))),
        )
    obj.RobotVersion = obj.SystemVersion = 1.0
    obj.pose = mod.PoseStamped()
    obj.pose_stamped = mod.PoseStamped()
    obj.pose_array = NS(header=header(), poses=[pose()])
    obj.point_count = 1
    for key in ("Charge", "HomePosition", "Load", "Parking", "Unload"):
        setattr(mod, "point_" + key + "Count", 1)
        setattr(obj, "flag_" + key, True)


def state(obj, method, events):
    if type(obj).__name__ == "Phoenix":
        if method in ("program_pause", "program_resume", "optional_stop_resume"):
            obj.s.paused = method != "program_pause"
            obj.s.task_mode = 2
            obj.s.interp_state = 2
        if method == "update":
            obj.s.poll = lambda: events.append(("linuxcnc.poll",))
        if method == "detect_robot":
            get = obj.get_analog_in

            def read(pin):
                value = get(pin)
                events.append(("hal.read", pin.value, value))
                return value

            obj.get_analog_in = read
    if type(obj).__name__ == "MapNavigation" and method in (
        "getCharge",
        "getPose",
        "getHomePosition",
        "getLoad",
        "getParking",
        "getUnload",
    ):

        class Positions(list):
            def __getitem__(self, index):
                result = super().__getitem__(index)
                events.append(
                    ("ros.pose_read", index, result.position.x, result.position.y, result.orientation.w)
                )
                return result

        obj.pose_array.poses = Positions(obj.pose_array.poses)
