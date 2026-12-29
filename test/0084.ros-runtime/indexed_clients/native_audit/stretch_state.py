"""Second-pass component states for Stretch body methods. Never open a physical driver."""

import array
import copy
from types import SimpleNamespace


class Parts(SimpleNamespace):
    """Components only. The wire record contains scalar state and events, never objects."""

    def __init__(self, items):
        super().__init__(items=items)

    def __getitem__(self, key):
        return self.items[key]

    def __iter__(self):
        return iter(self.items)

    def __len__(self):
        return len(self.items)

    def keys(self):
        return self.items.keys()

    def values(self):
        return self.items.values()


class LocalLock(SimpleNamespace):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def wire(value):
    if isinstance(value, array.array):
        return value.tobytes()
    if callable(value):
        return ("callback", value.__name__)
    return copy.deepcopy(value)


class Fixture:
    def __init__(self, owner, name):
        self.owner = owner
        self.method = name

    def values(self, params, args, kw):
        adjusted = {
            "joint": "joint",
            "class_name": "Gripper",
            "joint_names": ["joint"],
            "joint_name": "joint",
            "limit_type": "collision",
            "robot_status": {},
        }
        if self.owner in ("Arm", "Lift"):
            adjusted.update(x=0.375)
        if self.owner in (
            "Stepper",
            "StepperBase",
            "Wacc",
            "Pimu",
            "WaccBase",
            "PimuBase",
            "PowerPeriphBase",
        ):
            adjusted.update(payload=bytearray(512), payload_out=bytearray(512), payload_in=bytearray(512))
        orig = [n for n, k, d in params if k in ("pos", "posonly") and d is None]
        for i, key in enumerate(orig):
            if key in adjusted:
                args[i] = adjusted[key]
        for key in kw:
            if key in adjusted:
                kw[key] = adjusted[key]

    def environment(self, env):
        env["__builtins__"].update(hasattr=hasattr, filter=filter, sorted=sorted)
        env["time"].sleep = lambda duration: None
        if self.owner == "HomeRobotZmqClient":
            import ast

            from evidence import SOURCE, check

            # Take the three observation indices from the pinned SDK itself.
            path = SOURCE / "ai-client@0.3.3/src/stretch/motion/kinematics.py"
            (index,) = [
                n
                for n in ast.parse(path.read_bytes()).body
                if isinstance(n, ast.ClassDef) and n.name == "HelloStretchIdx"
            ]
            values = {
                n.targets[0].id: ast.literal_eval(n.value)
                for n in index.body
                if isinstance(n, ast.Assign)
                and isinstance(n.value, ast.Constant)
                and n.targets[0].id in {"GRIPPER", "HEAD_PAN", "HEAD_TILT"}
            }
            check(values == dict(GRIPPER=5, HEAD_PAN=9, HEAD_TILT=10), "joint indices")
            env["HelloStretchIdx"] = SimpleNamespace(**values)

    def setup(self, obj, trace):
        def record(name, result=True):
            def invoke(*a, **kw):
                trace.append((name, tuple(wire(v) for v in a), {k: wire(v) for k, v in kw.items()}))
                return copy.deepcopy(result)

            return invoke

        def component(label, methods):
            sub = SimpleNamespace(name=label)
            for op in methods.split():
                result = {
                    "get_rate_log": [0.125, 0.25],
                    "is_sync_required": False,
                    "is_runstopped": False,
                    "is_moving": False,
                    "get_trajectory_ts": 1.25,
                    "is_trajectory_active": True,
                }.get(op, True)
                setattr(sub, op, record(label + "." + op, result))
            return sub

        owner = self.owner
        obj.logger = SimpleNamespace(
            info=lambda *a: None, debug=lambda *a: None, warning=lambda *a: None, error=lambda *a: None
        )
        obj.robot_params = {
            k: {"guarded_contact": {"normal": {}, "low": {}}} for k in ("robot", "hello-motor-omni-0")
        }
        obj.params.update(
            motion={"default": {"vel_m": 0.15, "accel_m": 0.1}}, wheel_separation_m=0.4, force_N_per_A=12.5
        )
        obj.robot_params["robot_sentry"] = {"base_max_velocity": False}
        obj.status.update(pos=0.25, vel=0.125, mode=0)
        obj._dirty_config = True
        obj.transport = SimpleNamespace(
            rate_log=[0.125, 0.25],
            load_rpc_results=record("transport.load_rpc_results", [1]),
            get_empty_payload=record("transport.get_empty_payload", bytearray(512)),
        )

        def callback(name):
            handle = record("reply." + name)
            handle.__name__ = name
            return handle

        for key in (
            "rpc_reply",
            "rpc_menu_on_reply",
            "rpc_config_reply",
            "rpc_trigger_reply",
            "rpc_status_reply",
            "rpc_read_gains_from_flash_reply",
            "_rpc_status_aux_reply",
            "_rpc_status_reply",
            "rpc_command_reply",
            "_rpc_load_test_reply",
            "_rpc_menu_on_reply",
            "_rpc_read_stepper_type_from_flash_reply",
            "_rpc_write_stepper_type_to_flash_reply",
            "rpc_sync_reply",
        ):
            if not hasattr(obj, key):
                setattr(obj, key, callback(key))

        def asynchronous(op):
            async def run(*args, **kw):
                return record("transport." + op)(*args, **kw)

            return run

        for (
            op
        ) in "do_rpc do_pull_rpc_sync do_push_rpc_sync do_pull_rpc do_push_rpc reset log_transport".split():
            setattr(obj.transport, op, record("transport." + op))
        for op in ("do_push_rpc_async", "do_pull_rpc_async"):
            setattr(obj.transport, op, asynchronous(op))
        obj.payload_out = obj.transport.payload_out = bytearray(512)
        obj.motion_limits = [-1.0, 1.0]
        obj.ts_last_motor_sync = 1.0
        obj.status.update(pos_calibrated=True, effort_pct=1.0, current=0.2, is_moving=False)
        obj.params.update(
            chain_pitch=0.0127,
            chain_sprocket_teeth=12,
            gr_spur=3.0,
            belt_pitch_m=0.005,
            pinion_t=20,
            gr=2.0,
            i_feedforward=0.2,
            range_m=[0.0, 1.0],
            contact_thresh_N=[-1.0, 1.0],
            contact_thresh_max_N=[-2.0, 2.0],
            wheel_diameter_m=0.12,
            rated_current=2.0,
            holding_torque=0.5,
        )
        obj.params["motion"].update(max={"vel_m": 0.5, "accel_m": 1.0, "vel": 0.6, "accel": 1.2})
        obj.params["motion"]["default"].update(vel=0.1, accel=0.3)
        obj.i_feedforward = 0.2
        obj.vel_mr = 0.3
        obj.accel_mr = 0.5
        obj._range_deg = [-90.0, 90.0]
        obj.gains.update(iMax_pos=2.0, iMax_neg=-2.0)
        obj._dirty_command = True
        obj._dirty_gains = False
        obj._dirty_load_test = False
        obj._dirty_motion_limits = True
        obj._dirty_read_gains_from_flash = False
        obj.power_periph = component("power_periph", "clear_runstop is_runstopped trigger_runstop")
        if owner == "RobotCore":
            ops = "get_rate_log load_rpc_results pause_transport unpause_transport pull_status pull_status_aux push_command"
            obj.subsystems = Parts({k: component(k, ops) for k in ("arm", "lift", "head")})
        if owner == "CalibrateIntrinsicsThreeHeadCameras":
            ops = "calculate_per_image_rmse do_calibration has_frame_been_stable is_capture_request_pending log_instructions log_message print_calibration_results request_capture reset_stability save_calibration show_dropped_frame show_interactive_windows"
            obj.calibration_instances = Parts([component("camera" + str(i), ops) for i in range(3)])
        if owner == "OmniBase":
            ops = "disable_guarded_mode enable_freewheel enable_hold enable_pos_traj_incr enable_rate_logging get_rate_log is_sync_required load_rpc_results pause_transport pull_status push_command startup step_sentry unpause_transport"
            obj.wheels = Parts([component("wheel" + str(i), ops) for i in range(3)])
            for wheel in obj.wheels:
                wheel.hw_valid = True
                wheel.board_info = {"protocol_version": "p8"}
        if owner in ("EndOfArm", "EndOfArmClient", "Head", "HeadClient"):
            obj.joints = ["joint"]
            obj.pt_lock = LocalLock()
            obj.params["routines"] = {"home": ["joint"]}
            obj.status["joint"] = {"is_moving": True, "is_homed": True, "pos": 0.25}
            obj.params["devices"] = {"joint": {"py_class_name": "Gripper"}}
            ops = "enable_torque disable_torque hold_position move_by move_to set_velocity is_homed pause_sentry unpause_sentry quick_stop home pose do_ping"
            obj.motors = Parts({"joint": component("joint", ops)})
        if owner in ("Arm", "Lift"):
            obj.motor = component(
                "motor",
                "pull_status push_command startup step_sentry stop set_motion_limits set_gains set_command get_trajectory_ts is_trajectory_active",
            )
            obj.motor.hw_valid = True
            obj.motor.gains = {"i_safety_feedforward": 0.2}
            obj.motor.board_info = {"protocol_version": "p8"}
            obj.motor._waypoint_ts = 1.0
            obj.motor.MODE_POS_TRAJ_WAYPOINT = 9
            obj.motor.status = obj.status["motor"] = {
                "vel": 0.3,
                "pos": 0.25,
                "pos_calibrated": True,
                "mode": 0,
                "current": 1.0,
                "effort_pct": 12.5,
            }
            obj.soft_motion_limits = {
                "hard": [0.0, 1.0],
                "current": [0.0, 1.0],
                "collision": [None, None],
                "user": [None, None],
            }
            obj.motion_limits = [0.0, 1.0]
        if owner == "HomeRobotZmqClient":
            obj._state_lock = LocalLock()
            obj._obs_lock = LocalLock()
            obj._servo_lock = LocalLock()
            obj._send_lock = LocalLock()
            obj._control_mode = "navigation"
            obj._finish = False
            obj._last_step = 5
            obj._iter = 6
            obj._obs = {"step": 5}
            obj._state = {"step": 5, "at_goal": True}
            obj._pose_graph = [[1.0, 0.0, 0.0], [1.0, 0.5, 0.0]]
            obj._servo = {"head_rgb": [[[1, 2, 3]]], "head_depth": [[1.25]]}
            obj._servo_obs = {"ee_rgb": [[[9, 8, 7]]], "ee_depth": [[0.25]]}
            obj._head_pan_min = obj._head_tilt_min = -1.0
            obj._head_pan_max = obj._head_tilt_max = 1.0
            q = [0.05 * i for i in range(11)]
            obj.get_joint_positions = record("joints.pos", q)
            obj.get_joint_state = record("joints.read", (q, [0.0] * 11, [0.0] * 11))
            obj.get_observation = lambda: SimpleNamespace(
                camera_K=[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
                camera_pose=obj._pose_graph[0],
                rgb=obj._servo["head_rgb"],
                depth=obj._servo["head_depth"],
                xyz=[[[0.0, 0.0, 1.25]]],
            )
            obj.send_action = record("action.send", {"step": 6})
            obj.send_socket = SimpleNamespace(send_pyobj=record("transport.send"))
        if owner == "Base":
            for wheel in ("left_wheel", "right_wheel"):
                sub = component(
                    wheel,
                    "push_command pull_status startup stop step_sentry enable_freewheel enable_hold enable_pos_traj_incr disable_guarded_mode is_trajectory_active get_trajectory_ts",
                )
                sub.hw_valid = True
                sub._waypoint_ts = 1.25
                sub.status = {"mode": 1, "pos": 0.25, "vel": 0.5}
                setattr(obj, wheel, sub)
            obj.params["contact_models"] = {
                "effort_pct": {
                    "contact_thresh_translate_default": 10.0,
                    "contact_thresh_translate_max": 20.0,
                    "contact_thresh_rotate_default": 8.0,
                    "contact_thresh_rotate_max": 15.0,
                }
            }
        if owner == "OmniBaseClient":
            for i in range(3):
                obj.status["wheel_" + str(i)] = {"is_moving": False}
        obj.status.update(in_sync_mode=False, near_pos_setpoint=True)
        obj._range_rad = [-1.0, 1.0]
        obj.transport.ts_last_motor_sync = 1.0
        obj.transport.payload_in = bytearray(512)
        return obj, trace
