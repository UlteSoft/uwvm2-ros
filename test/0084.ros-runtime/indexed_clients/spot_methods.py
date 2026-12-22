"""Offline Spot 5.2.0 method checks. No gRPC channel or robot is created.

Read the submitted SDK records, exercise the vendor's own protobuf builders
and client response parsers with a local stub. The mapping below tests selected
fields only. It is not a command transport or a device qualification.
"""

import argparse
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
from threading import Event, current_thread
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relay import verify_output
from run_scene_vm import verify_gate, sha
from upstream_matrix import sdk_binding, checked


def evaluate(args):
    from bosdyn.api import (
        estop_pb2,
        header_pb2,
        lease_pb2,
        local_grid_pb2,
        power_pb2,
        robot_command_pb2,
        robot_state_pb2,
        time_sync_pb2,
    )
    from bosdyn.api.graph_nav import graph_nav_pb2
    from bosdyn.client import (
        estop,
        graph_nav,
        lease,
        local_grid,
        power,
        robot_command,
        robot_state,
        time_sync,
    )
    from bosdyn.client.exceptions import InvalidRequestError
    from bosdyn.client.robot_command import NoTimeSyncError, RobotCommandBuilder as Builder

    versions = {k: importlib.metadata.version(k) for k in ("bosdyn-api", "bosdyn-core", "bosdyn-client")}
    checked(set(versions.values()) == {"5.2.0"}, versions)
    contracts = args.sdk / "src/platform/platform_contracts.json"
    entry = json.loads(contracts.read_text())["platforms"]["boston_dynamics"]

    def unexpected(*args):
        raise AssertionError("unexpected SDK transport")

    sys.modules["_uwros_runtime"] = SimpleNamespace(raw=unexpected, address=unexpected)
    sys.path.insert(0, str(args.sdk / "include/u2rosv2/universal/py"))
    sdk = sdk_binding(args, entry)
    subs = entry["domain_sdk"]["subsystems"]
    commands = []
    for i, line in enumerate(args.capture.read_text().splitlines()):
        path, cap, mem, *data = line.split()
        packet = bytes(map(int, data))
        sub = subs[i // 2]
        checked((path, cap, mem) == (f"boston_dynamics.{sub['route_kind']}.submit", "151", "1"), line)
        seq = struct.unpack_from("<Q", packet)[0]
        cmd = getattr(sdk, sub["record_name"]).decode(packet[8:])
        checked(seq == 1 + i % 2 and cmd.encode() == packet[8:], line)
        if seq == 1:
            commands.append(cmd)
        else:
            checked(cmd.encode() == commands[-1].encode(), line)
    checked(len(commands) == 4, "Spot domain calls")
    lease_cmd, velocity, claw, state = commands
    rows = []

    def passed(method, case, message):
        raw = message.SerializeToString(deterministic=True)
        checked(type(message).FromString(raw) == message, (method, case))
        rows.append(
            dict(
                method=method,
                case=case,
                protobuf=message.DESCRIPTOR.full_name,
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        )

    # SDK units are mm/s and mrad/s. The vendor builder uses m/s and rad/s.
    for tag, values in [
        ("capture", (velocity.vx_mm_s, velocity.vy_mm_s, velocity.vyaw_mrad_s)),
        ("zero", (0, 0, 0)),
        ("signed", (-31, 53, -17)),
    ]:
        x, y, z = values
        command = Builder.synchro_velocity_command(x / 1000, y / 1000, z / 1000)
        body = command.synchronized_command.mobility_command.se2_velocity_request
        v = body.velocity
        checked(
            body.se2_frame_name == "body"
            and tuple(round(x * 1000) for x in (v.linear.x, v.linear.y, v.angular)) == values,
            tag,
        )
        passed("RobotCommandBuilder.synchro_velocity_command", tag, command)
    for tag, x in [("capture", claw.claw_open_permille), ("closed", 0), ("open", 1000)]:
        cmd = Builder.claw_gripper_open_fraction_command(x / 1000)
        grip = cmd.synchronized_command.gripper_command.claw_gripper_command
        checked(
            len(grip.trajectory.points) == 1
            and math.isclose(grip.trajectory.points[0].point, -1.5708 * x / 1000, abs_tol=0.00001),
            grip,
        )
        passed("RobotCommandBuilder.claw_gripper_open_fraction_command", tag, cmd)

    from bosdyn.api.spot import robot_command_pb2 as spot_command_pb2

    # Additional RobotCommandBuilder command builders from bosdyn.client.robot_command
    stand_cmd = Builder.synchro_stand_command(body_height=0.08)
    stand_params = spot_command_pb2.MobilityParams()
    checked(
        stand_cmd.synchronized_command.mobility_command.HasField("stand_request")
        and stand_cmd.synchronized_command.mobility_command.params.Unpack(stand_params)
        and math.isclose(
            stand_params.body_control.base_offset_rt_footprint.points[0].pose.position.z,
            0.08,
            abs_tol=1e-6,
        ),
        "stand height",
    )
    passed("RobotCommandBuilder.synchro_stand_command", "body-height", stand_cmd)

    sit_cmd = Builder.synchro_sit_command()
    checked(sit_cmd.synchronized_command.mobility_command.HasField("sit_request"), "sit")
    passed("RobotCommandBuilder.synchro_sit_command", "default", sit_cmd)

    traj_cmd = Builder.synchro_se2_trajectory_point_command(1.25, -0.5, 0.3, "odom")
    se2_traj = traj_cmd.synchronized_command.mobility_command.se2_trajectory_request
    checked(
        se2_traj.se2_frame_name == "odom"
        and len(se2_traj.trajectory.points) == 1
        and math.isclose(se2_traj.trajectory.points[0].pose.position.x, 1.25, abs_tol=1e-6)
        and math.isclose(se2_traj.trajectory.points[0].pose.position.y, -0.5, abs_tol=1e-6),
        "se2 trajectory",
    )
    passed("RobotCommandBuilder.synchro_se2_trajectory_point_command", "odom-goal", traj_cmd)

    stop_cmd = Builder.stop_command()
    checked(stop_cmd.full_body_command.HasField("stop_request"), "stop")
    passed("RobotCommandBuilder.stop_command", "immediate", stop_cmd)

    sr_cmd = Builder.selfright_command()
    checked(sr_cmd.full_body_command.HasField("selfright_request"), "selfright")
    passed("RobotCommandBuilder.selfright_command", "recovery", sr_cmd)

    spo_cmd = Builder.safe_power_off_command()
    checked(spo_cmd.full_body_command.HasField("safe_power_off_request"), "safe_power_off")
    passed("RobotCommandBuilder.safe_power_off_command", "power-off", spo_cmd)

    bcp_cmd = Builder.battery_change_pose_command(dir_hint=1)
    checked(bcp_cmd.full_body_command.battery_change_pose_request.direction_hint == 1, "battery_change_pose")
    passed("RobotCommandBuilder.battery_change_pose_command", "right-hinge", bcp_cmd)

    gopen_cmd = Builder.claw_gripper_open_command()
    checked(
        math.isclose(
            gopen_cmd.synchronized_command.gripper_command.claw_gripper_command.trajectory.points[0].point,
            -1.5708,
            abs_tol=1e-4,
        ),
        "gripper open",
    )
    passed("RobotCommandBuilder.claw_gripper_open_command", "open", gopen_cmd)

    gclose_cmd = Builder.claw_gripper_close_command()
    checked(
        math.isclose(
            gclose_cmd.synchronized_command.gripper_command.claw_gripper_command.trajectory.points[0].point,
            0.0,
            abs_tol=1e-6,
        ),
        "gripper close",
    )
    passed("RobotCommandBuilder.claw_gripper_close_command", "close", gclose_cmd)

    freeze_cmd = Builder.arm_joint_freeze_command()
    checked(
        freeze_cmd.synchronized_command.arm_command.HasField("arm_joint_move_command"),
        "arm freeze",
    )
    passed("RobotCommandBuilder.arm_joint_freeze_command", "freeze", freeze_cmd)

    follow_cmd = Builder.follow_arm_command()
    checked(follow_cmd.synchronized_command.mobility_command.HasField("follow_arm_request"), "follow arm")
    passed("RobotCommandBuilder.follow_arm_command", "follow", follow_cmd)

    # Every RPC below is a callable in this process. Let BaseClient run its
    # normal request, response and error logic, including the status header.
    class Rpc:
        def __init__(self, op, request, reply):
            self._method = ("/bosdyn.api.Test/" + op).encode()
            self.request = request
            self.reply = reply
            self.calls = 0

        def __call__(self, message, **kwargs):
            checked(type(message) is self.request, self._method)
            self.last_request = message
            self.calls += 1
            return self.reply(message) if callable(self.reply) else self.reply

        def future(self, message, **kwargs):
            res = self(message, **kwargs)
            fut = SimpleNamespace(
                result=lambda **k: res,
                exception=lambda **k: None,
                done=lambda: True,
                add_done_callback=lambda cb: cb(fut),
            )
            return fut

    ok = header_pb2.CommonError.CODE_OK
    response = lease_pb2.ListLeasesResponse()
    response.header.error.code = ok
    item = response.resources.add(resource="body")
    item.lease.resource = "body"
    item.lease.epoch = str(lease_cmd.lease_epoch_id)
    item.lease.sequence.append(1)
    ls = lease.LeaseClient()
    rpc = Rpc("ListLeases", lease_pb2.ListLeasesRequest, response)
    ls._stub = SimpleNamespace(ListLeases=rpc)
    records = ls.list_leases()
    checked(rpc.calls == 1 and len(records) == 1 and records[0].lease == item.lease, records)
    passed("LeaseClient.list_leases", "local-response", response)
    current = lease.Lease(records[0].lease)
    newer = current.create_newer()
    checked(
        list(newer.lease_proto.sequence) == [2] and list(current.lease_proto.sequence) == [1],
        "lease sequence",
    )
    checked(
        current.compare(newer) == lease.Lease.CompareResult.OLDER
        and newer.compare(current) == lease.Lease.CompareResult.NEWER,
        "compare",
    )
    passed("Lease.create_newer", "copy", newer.lease_proto)
    passed("Lease.compare", "ordering", current.lease_proto)

    reply = robot_state_pb2.RobotStateResponse()
    reply.header.error.code = ok
    reply.robot_state.power_state.locomotion_charge_percentage.value = state.charge_pct
    reply.robot_state.kinematic_state.velocity_of_body_in_odom.linear.x = state.body_vx_mm_s / 1000
    rs = robot_state.RobotStateClient()
    rpc = Rpc("GetRobotState", robot_state_pb2.RobotStateRequest, reply)
    rs._stub = SimpleNamespace(GetRobotState=rpc)
    observed = rs.get_robot_state()
    checked(
        rpc.calls == 1 and observed.power_state.locomotion_charge_percentage.value == state.charge_pct,
        "charge",
    )
    checked(
        round(observed.kinematic_state.velocity_of_body_in_odom.linear.x * 1000) == state.body_vx_mm_s,
        "speed",
    )
    passed("RobotStateClient.get_robot_state", "local-response", observed)
    reply.header.error.code = header_pb2.CommonError.CODE_INVALID_REQUEST
    try:
        rs.get_robot_state()
    except InvalidRequestError:
        checked(rpc.calls == 2, "request count")
        passed("RobotStateClient.get_robot_state", "invalid-request", reply)
    else:
        raise AssertionError("status not propagated")

    def bind(client, method, request_type, response):
        if not callable(response):
            response.header.error.code = ok
        stub = Rpc(method, request_type, response)
        client._stub = SimpleNamespace(**{method: stub})
        return stub

    # Exercise the pinned Python SDK. Its constructor is not a C++ Start method.
    acquire = lease_pb2.AcquireLeaseResponse(status=lease_pb2.AcquireLeaseResponse.STATUS_OK)
    acquire.lease.CopyFrom(item.lease)
    rpc = bind(ls, "AcquireLease", lease_pb2.AcquireLeaseRequest, acquire)
    value = ls.acquire(resource="body")
    checked(
        rpc.calls == 1 and value.lease_proto == item.lease and rpc.last_request.resource == "body",
        "lease resource",
    )
    passed("LeaseClient.acquire", "local-response", rpc.last_request)
    ret = lease_pb2.ReturnLeaseResponse(status=lease_pb2.ReturnLeaseResponse.STATUS_OK)
    rpc = bind(ls, "ReturnLease", lease_pb2.ReturnLeaseRequest, ret)
    ls.return_lease(value)
    checked(rpc.calls == 1 and rpc.last_request.lease == item.lease, "return lease")
    passed("LeaseClient.return_lease", "echo", rpc.last_request)

    ls.lease_wallet = lease.LeaseWallet()
    ls.lease_wallet.add(value)
    retain_resp = lease_pb2.RetainLeaseResponse()
    retain_resp.lease_use_result.status = lease_pb2.LeaseUseResult.STATUS_OK
    retain_resp.header.error.code = ok
    held = ls.lease_wallet.get_lease("body").lease_proto
    started = Event()
    caller = current_thread()
    senders = []
    failures = []

    def retain(request):
        senders.append(current_thread())
        started.set()
        return retain_resp

    # Wait for the actual background RPC before issuing an explicit one.
    # Calling _check_in immediately can race with the newly started thread.
    rpc = bind(ls, "RetainLease", lease_pb2.RetainLeaseRequest, retain)
    returned = Rpc("ReturnLease", lease_pb2.ReturnLeaseRequest, ret)
    ls._stub.ReturnLease = returned
    lka = lease.LeaseKeepAlive(ls, resource="body", rpc_interval_seconds=300,
                               on_failure_callback=failures.append, return_at_exit=True)
    try:
        checked(started.wait(20) and lka.is_alive() and rpc.calls == 1 and senders[0] is not caller
                and rpc.last_request.lease == held, "automatic lease retention")
        passed("LeaseKeepAlive.__init__", "background-retain", rpc.last_request)
        lka._check_in()
        checked(rpc.calls == 2 and senders[-1] is caller and rpc.last_request.lease == held, "manual retention")
        passed("LeaseKeepAlive._check_in", "retain", rpc.last_request)
    finally:
        lka.shutdown()
    lka.shutdown()
    checked(not lka.is_alive() and not failures and rpc.calls == 2 and returned.calls == 1
            and returned.last_request.lease == held, "shutdown returns the held lease once")
    passed("LeaseKeepAlive.shutdown", "return-once", returned.last_request)

    # The SDK must deliver a background transport failure to its callback.
    ls.lease_wallet.add(value)
    notified = Event()
    timeout = TimeoutError("offline lease transport timeout")

    def fail_retain(request):
        raise timeout

    def failed(error):
        failures.append(error)
        notified.set()

    rpc = bind(ls, "RetainLease", lease_pb2.RetainLeaseRequest, fail_retain)
    lka = lease.LeaseKeepAlive(ls, resource="body", rpc_interval_seconds=300,
                               on_failure_callback=failed, warnings=False)
    try:
        checked(notified.wait(20), "retain failure not delivered")
    finally:
        lka.shutdown()
    checked(failures == [timeout] and rpc.calls == 1 and not lka.is_alive()
            and rpc.last_request.lease == ls.lease_wallet.get_lease("body").lease_proto, "failure callback")
    passed("LeaseKeepAlive.__init__", "failure-callback", rpc.last_request)

    # EstopClient.register, EstopEndpoint.force_simple_setup, EstopKeepAlive._check_in
    ec = estop.EstopClient()
    challenge_val = 0x123456789ABCDEF0

    def get_cfg(m):
        r = estop_pb2.GetEstopConfigResponse()
        r.header.error.code = ok
        r.active_config.unique_id = "cfg-1"
        return r

    def set_cfg(m):
        r = estop_pb2.SetEstopConfigResponse(status=estop_pb2.SetEstopConfigResponse.STATUS_SUCCESS)
        r.header.error.code = ok
        r.active_config.CopyFrom(m.config)
        r.active_config.unique_id = "cfg-2"
        return r

    def reg_ep(m):
        r = estop_pb2.RegisterEstopEndpointResponse(
            status=estop_pb2.RegisterEstopEndpointResponse.STATUS_SUCCESS
        )
        r.header.error.code = ok
        r.new_endpoint.CopyFrom(m.new_endpoint)
        r.new_endpoint.unique_id = "ep-1"
        return r

    def estop_checkin(m):
        r = estop_pb2.EstopCheckInResponse(
            status=estop_pb2.EstopCheckInResponse.STATUS_OK,
            challenge=challenge_val,
        )
        r.header.error.code = ok
        return r

    ec._stub = SimpleNamespace(
        GetEstopConfig=Rpc("GetEstopConfig", estop_pb2.GetEstopConfigRequest, get_cfg),
        SetEstopConfig=Rpc("SetEstopConfig", estop_pb2.SetEstopConfigRequest, set_cfg),
        RegisterEstopEndpoint=Rpc(
            "RegisterEstopEndpoint", estop_pb2.RegisterEstopEndpointRequest, reg_ep
        ),
        EstopCheckIn=Rpc("EstopCheckIn", estop_pb2.EstopCheckInRequest, estop_checkin),
    )
    direct_ep = estop_pb2.EstopEndpoint(role="PDB_rooted", name="direct-estop")
    direct_ep.timeout.seconds = 5
    reg_out = ec.register("cfg-1", direct_ep)
    checked(reg_out.unique_id == "ep-1" and ec._stub.RegisterEstopEndpoint.calls == 1, "estop register")
    passed("EstopClient.register", "endpoint", ec._stub.RegisterEstopEndpoint.last_request)

    ep = estop.EstopEndpoint(ec, "wros-estop", 5.0)
    ep.force_simple_setup()
    checked(
        ec._stub.GetEstopConfig.calls == 1
        and ec._stub.SetEstopConfig.calls == 1
        and ec._stub.RegisterEstopEndpoint.calls == 2,
        "force_simple_setup",
    )
    passed("EstopEndpoint.force_simple_setup", "simple-config", ec._stub.SetEstopConfig.last_request)

    eka = estop.EstopKeepAlive(ep, rpc_interval_seconds=60)
    try:
        eka._check_in()
        checked(
            ec._stub.EstopCheckIn.last_request.response == ((~challenge_val) & 0xFFFFFFFFFFFFFFFF),
            "estop challenge complement",
        )
        passed("EstopKeepAlive._check_in", "challenge-response", ec._stub.EstopCheckIn.last_request)
    finally:
        eka.shutdown()

    # PowerClient.power_command and PowerClient.power_command_async
    pc = power.PowerClient()
    power_reply = power_pb2.PowerCommandResponse(
        status=power_pb2.STATUS_IN_PROGRESS, power_command_id=99
    )
    rpc = bind(pc, "PowerCommand", power_pb2.PowerCommandRequest, power_reply)
    pres = pc.power_command(power_pb2.PowerCommandRequest.REQUEST_ON, lease=item.lease)
    checked(
        rpc.calls == 1
        and pres.power_command_id == 99
        and rpc.last_request.request == power_pb2.PowerCommandRequest.REQUEST_ON,
        "power on",
    )
    passed("PowerClient.power_command", "request-on", rpc.last_request)
    pasync = pc.power_command_async(power_pb2.PowerCommandRequest.REQUEST_OFF, lease=item.lease).result()
    checked(
        rpc.calls == 2
        and pasync.power_command_id == 99
        and rpc.last_request.request == power_pb2.PowerCommandRequest.REQUEST_OFF,
        "power off async",
    )
    passed("PowerClient.power_command_async", "request-off", rpc.last_request)

    info = robot_state_pb2.RobotMetricsResponse()
    info.robot_metrics.timestamp.seconds = 41
    rpc = bind(rs, "GetRobotMetrics", robot_state_pb2.RobotMetricsRequest, info)
    metrics = rs.get_robot_metrics()
    checked(rpc.calls == 1 and metrics.timestamp.seconds == 41, "metrics")
    passed("RobotStateClient.get_robot_metrics", "local-response", metrics)
    config = robot_state_pb2.RobotHardwareConfigurationResponse()
    config.hardware_configuration.skeleton.links.add(name="fixture")
    rpc = bind(rs, "GetRobotHardwareConfiguration", robot_state_pb2.RobotHardwareConfigurationRequest, config)
    hw = rs.get_robot_hardware_configuration()
    checked(rpc.calls == 1 and hw.skeleton.links[0].name == "fixture", "hardware config")
    passed("RobotStateClient.get_robot_hardware_configuration", "local-response", hw)

    # RobotCommandClient.robot_command, robot_command_feedback, clear_behavior_fault
    tsc = time_sync.TimeSyncClient()
    ts_ep = time_sync.TimeSyncEndpoint(tsc)
    ts_ep._locked_clock_identifier = "spot-clock-1"
    ts_ep._locked_previous_response = time_sync_pb2.TimeSyncUpdateResponse(
        clock_identifier="spot-clock-1"
    )
    ts_ep._locked_previous_response.state.status = time_sync_pb2.TimeSyncState.STATUS_OK

    cc = robot_command.RobotCommandClient()
    rc_reply = robot_command_pb2.RobotCommandResponse(
        status=robot_command_pb2.RobotCommandResponse.STATUS_OK, robot_command_id=42
    )
    rc_reply.header.error.code = ok
    feedback = robot_command_pb2.RobotCommandFeedbackResponse()
    feedback.header.error.code = ok
    feedback.feedback.synchronized_feedback.mobility_command_feedback.status = 1
    cf_reply = robot_command_pb2.ClearBehaviorFaultResponse(
        status=robot_command_pb2.ClearBehaviorFaultResponse.STATUS_CLEARED
    )
    cf_reply.header.error.code = ok
    cc._stub = SimpleNamespace(
        RobotCommand=Rpc("RobotCommand", robot_command_pb2.RobotCommandRequest, rc_reply),
        RobotCommandFeedback=Rpc(
            "RobotCommandFeedback", robot_command_pb2.RobotCommandFeedbackRequest, feedback
        ),
        ClearBehaviorFault=Rpc(
            "ClearBehaviorFault", robot_command_pb2.ClearBehaviorFaultRequest, cf_reply
        ),
    )
    try:
        cc.robot_command(stand_cmd, lease=item.lease)
    except NoTimeSyncError:
        checked(cc._stub.RobotCommand.calls == 0, "rejected missing timesync")
    else:
        raise AssertionError("expected NoTimeSyncError without timesync endpoint")
    cc._timesync_endpoint = ts_ep
    cmd_id = cc.robot_command(stand_cmd, end_time_secs=100.5, timesync_endpoint=ts_ep, lease=item.lease)
    checked(
        cmd_id == 42
        and cc._stub.RobotCommand.calls == 1
        and cc._stub.RobotCommand.last_request.clock_identifier == "spot-clock-1",
        "robot_command",
    )
    passed("RobotCommandClient.robot_command", "timed-command", cc._stub.RobotCommand.last_request)

    status = cc.robot_command_feedback(robot_command_id=17)
    checked(
        cc._stub.RobotCommandFeedback.calls == 1
        and cc._stub.RobotCommandFeedback.last_request.robot_command_id == 17
        and status.feedback == feedback.feedback,
        "command id",
    )
    passed(
        "RobotCommandClient.robot_command_feedback",
        "id",
        cc._stub.RobotCommandFeedback.last_request,
    )

    cleared = cc.clear_behavior_fault(behavior_fault_id=19, lease=item.lease)
    checked(
        cleared is True
        and cc._stub.ClearBehaviorFault.calls == 1
        and cc._stub.ClearBehaviorFault.last_request.behavior_fault_id == 19,
        "clear_behavior_fault",
    )
    passed(
        "RobotCommandClient.clear_behavior_fault",
        "fault-id",
        cc._stub.ClearBehaviorFault.last_request,
    )

    grids = local_grid_pb2.GetLocalGridsResponse()
    labels = ["fixture-a", "fixture-b"]
    for label in labels:
        grids.local_grid_responses.add(local_grid_type_name=label)
    client = local_grid.LocalGridClient()
    rpc = bind(client, "GetLocalGrids", local_grid_pb2.GetLocalGridsRequest, grids)
    values = client.get_local_grids(labels)
    checked([v.local_grid_type_name for v in values] == labels and rpc.calls == 1, "grids")
    checked([v.local_grid_type_name for v in rpc.last_request.local_grid_requests] == labels, "grid requests")
    passed("LocalGridClient.get_local_grids", "ordering", rpc.last_request)

    graph = graph_nav_pb2.DownloadGraphResponse()
    graph.header.error.code = ok
    graph.graph.waypoints.add(id="fixture")
    nav_reply = graph_nav_pb2.NavigateToResponse(
        status=graph_nav_pb2.NavigateToResponse.STATUS_OK, command_id=77
    )
    nav_reply.header.error.code = ok
    client = graph_nav.GraphNavClient()
    client._use_streaming_graph_upload = False
    client._stub = SimpleNamespace(
        DownloadGraph=Rpc("DownloadGraph", graph_nav_pb2.DownloadGraphRequest, graph),
        NavigateTo=Rpc("NavigateTo", graph_nav_pb2.NavigateToRequest, nav_reply),
    )
    value = client.download_graph()
    checked(client._stub.DownloadGraph.calls == 1 and value.waypoints[0].id == "fixture", "graph")
    passed("GraphNavClient.download_graph", "unary", value)

    # Fix only the input clock. The SDK computes the deadline and converts it to robot time.
    with patch.object(graph_nav, "now_sec", return_value=100.5):
        nav_id = client.navigate_to("fixture", 2.0, leases=[item.lease], timesync_endpoint=ts_ep)
    nav = client._stub.NavigateTo.last_request
    checked(
        nav_id == 77
        and client._stub.NavigateTo.calls == 1
        and nav.destination_waypoint_id == "fixture"
        and nav.clock_identifier == "spot-clock-1"
        and (nav.end_time.seconds, nav.end_time.nanos) == (102, 500_000_000)
        # The 5.2.0 builder does not populate leases from this argument.
        and not nav.leases,
        "navigate_to",
    )
    passed("GraphNavClient.navigate_to", "waypoint", nav)

    # A proper wallet processor must advance and attach the body lease.
    wallet = lease.LeaseWallet()
    wallet.add(lease.Lease(item.lease))
    initial = wallet.get_lease().lease_proto
    lease.add_lease_wallet_processors(client, wallet)
    with patch.object(graph_nav, "now_sec", return_value=100.5):
        nav_id = client.navigate_to("fixture", 2.0, timesync_endpoint=ts_ep)
    nav = client._stub.NavigateTo.last_request
    current = wallet.get_lease().lease_proto
    checked(nav_id == 77 and client._stub.NavigateTo.calls == 2
            and current != initial and list(nav.leases) == [current]
            and nav.destination_waypoint_id == "fixture"
            and (nav.end_time.seconds, nav.end_time.nanos) == (102, 500_000_000),
            "navigate_to wallet lease")
    passed("GraphNavClient.navigate_to", "wallet-lease", nav)

    return dict(
        versions=versions,
        sources={
            m.__name__: sha(Path(m.__file__))
            for m in [
                robot_command,
                lease,
                robot_state,
                graph_nav,
                local_grid,
                estop,
                power,
                time_sync,
            ]
        },
        capture=sha(args.capture),
        contracts=sha(contracts),
        cases=rows,
        scope="OFFLINE_PARTIAL",
        robot_connection=False,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("sdk", "capture", "output"):
        p.add_argument("--" + k, type=lambda v: Path(v).resolve(), required=True)
    args = p.parse_args()
    verify_gate()
    verify_output(args.capture)
    verify_output(args.output)
    args.output.mkdir(exist_ok=False, parents=True)
    results = evaluate(args)
    (args.output / "spot.json").write_text(json.dumps(results, indent=2) + "\n")
    print(len(results["cases"]), "Spot cases across", len({r["method"] for r in results["cases"]}), "methods")


if __name__ == "__main__":
    main()
