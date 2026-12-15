"""Compare two SDK audits only when they used identical independently generated input bytes."""

import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_scene_vm import verify_gate, sha
from relay import verify_output
from verify_matrix import load, check, exact, csv_file, save

# Only vendor SDK / protocol / service / VM syscall calls actually executed by
# spot_methods.py, vendor_methods.py, or service_matrix.py are listed here.
# Similar looking names, declared group sizes and source string hits do not qualify.
SPOT_METHODS = {
    "LeaseClient::AcquireLease": "LeaseClient.acquire",
    "LeaseClient::ReturnLease": "LeaseClient.return_lease",
    "LeaseKeepAlive::Start": "LeaseKeepAlive._check_in",
    "EstopClient::RegisterEndpoint": "EstopClient.register",
    "EstopEndpoint::ForceSimpleSetup": "EstopEndpoint.force_simple_setup",
    "EstopKeepAlive::CheckIn": "EstopKeepAlive._check_in",
    "PowerClient::PowerCommand": "PowerClient.power_command",
    "PowerClient::PowerCommandAsync": "PowerClient.power_command_async",
    "RobotCommandClient::RobotCommand": "RobotCommandClient.robot_command",
    "RobotCommandClient::RobotCommandFeedback": "RobotCommandClient.robot_command_feedback",
    "RobotStateClient::GetRobotState": "RobotStateClient.get_robot_state",
    "RobotStateClient::GetRobotMetrics": "RobotStateClient.get_robot_metrics",
    "RobotStateClient::GetRobotHardwareConfiguration": "RobotStateClient.get_robot_hardware_configuration",
    "GraphNavClient::DownloadGraph": "GraphNavClient.download_graph",
    "GraphNavClient::NavigateTo": "GraphNavClient.navigate_to",
    "LocalGridClient::GetLocalGrids": "LocalGridClient.get_local_grids",
}

EXPLICIT_VENDOR_METHODS = {
    ("agilex", "PiperInterface::EnableArm"): "C_PiperInterface_V2.EnableArm",
    ("agilex", "PiperInterface::DisableArm"): "C_PiperInterface_V2.DisableArm",
    ("agilex", "PiperInterface::JointCtrl"): "C_PiperInterface_V2.JointCtrl",
    ("agilex", "PiperInterface::EndPoseCtrl"): "C_PiperInterface_V2.EndPoseCtrl",
    ("agilex", "PiperInterface::GripperCtrl"): "C_PiperInterface_V2.GripperCtrl",
    ("agilex", "PiperInterface::EmergencyStop"): "C_PiperInterface_V2.EmergencyStop",
    ("agilex", "PiperInterface::GetArmStatus"): "C_PiperInterface_V2.GetArmStatus",
    ("agilex", "PiperInterface::GetJointFeedback"): "C_PiperInterface_V2.GetArmJointMsgs",
    ("dobot", "DobotDashboard::EnableRobot"): "DobotDashboard.EnableRobot",
    ("dobot", "DobotDashboard::DisableRobot"): "DobotDashboard.DisableRobot",
    ("dobot", "DobotDashboard::ClearError"): "DobotDashboard.ClearError",
    ("dobot", "DobotDashboard::ResetRobot"): "DobotDashboard.ResetRobot",
    ("dobot", "DobotDashboard::SpeedFactor"): "DobotDashboard.SpeedFactor",
    ("dobot", "DobotDashboard::SetPayload"): "DobotDashboard.PayLoad",
    ("dobot", "DobotDashboard::EmergencyStop"): "DobotDashboard.EmergencyStop",
    ("dobot", "DobotDashboard::RobotMode"): "DobotDashboard.RobotMode",
    ("dobot", "DobotMotion::MovJ"): "DobotMotion.MovJ",
    ("dobot", "DobotMotion::MovL"): "DobotMotion.MovL",
    ("dobot", "DobotMotion::ServoJ"): "DobotMotion.ServoJ",
    ("dobot", "DobotMotion::ServoP"): "DobotMotion.ServoP",
    ("dobot", "DobotMotion::Sync"): "DobotMotion.Sync",
    ("dobot", "DobotIO::ToolDO"): "DobotIO.ToolDO",
    ("dobot", "DobotIO::DO"): "DobotIO.DO",
    ("robotis", "PortHandler::openPort"): "PortHandler.openPort",
    ("robotis", "PortHandler::setBaudRate"): "PortHandler.setBaudRate",
    ("robotis", "PortHandler::closePort"): "PortHandler.closePort",
    ("robotis", "PacketHandler::ping"): "Protocol2PacketHandler.ping",
    ("robotis", "PacketHandler::write1ByteTxRx"): "Protocol2PacketHandler.write1ByteTxRx",
    ("robotis", "PacketHandler::write4ByteTxRx"): "Protocol2PacketHandler.write4ByteTxRx",
    ("robotis", "PacketHandler::read4ByteTxRx"): "Protocol2PacketHandler.read4ByteTxRx",
    ("robotis", "PacketHandler::getRxPacketError"): "Protocol2PacketHandler.getRxPacketError",
    ("robotis", "GroupSyncWrite::addParam"): "GroupSyncWrite.addParam",
    ("robotis", "GroupSyncWrite::txPacket"): "GroupSyncWrite.txPacket",
    ("robotis", "GroupSyncRead::txRxPacket"): "GroupSyncRead.txRxPacket",
    ("robotis", "GroupBulkWrite::txPacket"): "GroupBulkWrite.txPacket",
    ("robotis", "GroupBulkRead::txRxPacket"): "GroupBulkRead.txRxPacket",
    ("universal_robots", "DashboardClient::powerOn"): "DashboardClient.powerOn",
    ("universal_robots", "DashboardClient::brakeRelease"): "DashboardClient.brakeRelease",
    ("universal_robots", "DashboardClient::play"): "DashboardClient.play",
    ("universal_robots", "DashboardClient::stop"): "DashboardClient.stop",
    ("universal_robots", "DashboardClient::unlockProtectiveStop"): "DashboardClient.unlockProtectiveStop",
}


def resolve_executed_method(platform, label, spot_set, vendor_set, service_set):
    if platform == "boston_dynamics":
        m = SPOT_METHODS.get(label)
        if m is not None:
            check(m in spot_set, (platform, label, m))
        return m
    if (platform, label) in EXPLICIT_VENDOR_METHODS:
        m = EXPLICIT_VENDOR_METHODS[platform, label]
        check((platform, m) in vendor_set, (platform, label, m))
        return m
    if (platform, label) in vendor_set:
        return label
    if platform == "ufactory" and label.startswith("XArmAPI::"):
        cand = label.replace("::", ".")
        if (platform, cand) in vendor_set:
            return cand
    if platform == "unitree" and "::" in label:
        cand = label.replace("::", ".")
        if (platform, cand) in vendor_set:
            return cand
    if platform == "wasi" and label.startswith("wasi::"):
        cand = "wasi_snapshot_preview1." + label.split("::", 1)[1]
        if (platform, cand) in vendor_set:
            return cand
    if platform == "flexiv":
        cand = "FlexivEndpoint." + label
        if (platform, cand) in vendor_set:
            return cand
    if platform == "elephant" and label.startswith("MyCobot/"):
        cand = label.replace("/", ".")
        if (platform, cand) in vendor_set:
            return cand
    if platform == "kinova":
        cand = "Kortex." + label
        if (platform, cand) in vendor_set:
            return cand
    if (platform, label) in service_set:
        return label
    return None


def compare(previous, current, contracts):
    baseline = load(previous)
    after = load(current)
    check(after["summary"]["platform_contracts_sha256"] == sha(contracts), "stale registry")
    registry = load(contracts)["platforms"]
    sys.path.insert(0, str(contracts.parent))
    from native_inventory import inventory as native_inventory

    source = native_inventory(contracts)
    check(source["contracts"] == sha(contracts), "native inventory")
    exact(source["platforms"], registry, "native platforms")
    for data in (baseline, after):
        exact((x["platform"] for x in data["extensions"]), registry, "platforms")
    old = {x["platform"]: x for x in baseline["extensions"]}
    languages = after["summary"]["languages"]
    check(len(set(languages)) == len(languages) == 32, "language coverage")
    check(sha(current.parent / "cells.csv") == after["cells_sha256"], "cell manifest")
    check(sha(current.parent / "methods.csv") == after["methods_sha256"], "method manifest")
    with (current.parent / "cells.csv").open(newline="") as f:
        cells = [r for r in csv.DictReader(f) if r["package"] in registry]
    exact(
        ((x["target"], x["language"]) for x in cells), ((n, l) for n in registry for l in languages), "cells"
    )
    for x in cells:
        check(x["int"] == x["aot"] == "PASS" and x["fidelity"] == "PRESERVED_TESTED_FIELDS", x)
    methods = {x["method"] for x in after["spot"]["cases"]}
    vendor_set = {
        (x["platform"], x["method"])
        for x in (after.get("vendor_methods") or {}).get("methods", ())
        if x.get("status") == "PASS"
    }
    service_set = {
        (x["platform"].split(".", 1)[0], x["name"])
        for x in (after.get("services") or {}).get("methods", ())
        if x.get("status") == "PASS"
    }
    fields = []
    platforms = []
    inventory = []
    for new in after["extensions"]:
        name = new["platform"]
        before = old[name]
        check(before["topic"] == new["topic"] and before["sample"] == new["sample"], name)
        orig = {x["field"]: x for x in before["fields"]}
        check(len(orig) == len(before["fields"]), name)
        exact((x["field"] for x in new["fields"]), orig, name)
        for variant in new["fields"]:
            prior = orig[variant["field"]]
            check(prior["input"] == variant["input"], (name, variant["field"], "changed input"))
            check(variant["result"] == "preserved" and variant["input"] == variant["output"], (name, variant))
            fields.append(
                dict(
                    platform=name,
                    field=variant["field"],
                    topic=new["topic"],
                    before=prior["result"],
                    after=variant["result"],
                    languages=len(languages),
                    input_sha256=variant["input"],
                    before_sha256=prior["output"],
                    after_sha256=variant["output"],
                )
            )
        meta = registry[name]["official_api"]
        labels = meta["native_methods"]
        exact(labels, set(labels), name)
        source_names = source["platforms"][name]
        for item in source_names:
            label = item["name"]
            method = resolve_executed_method(name, label, methods, vendor_set, service_set)
            inventory.append(
                dict(
                    platform=name,
                    catalog_name=label,
                    from_extractor=item["extracted"],
                    from_domain_spec=item["domain_spec"],
                    embedded_lookup=item["embedded"],
                    vendor_sdk_method=method or "",
                    vendor_sdk_offline="FIXTURE_PASS" if method else "UNTESTED",
                    full_wrapper_equivalence="UNVERIFIED",
                )
            )
        platforms.append(
            dict(
                platform=name,
                topic=new["topic"],
                reference=new["reference"],
                variants=len(new["fields"]),
                before=before["preserved"],
                after=new["preserved"],
                restored=new["preserved"] - before["preserved"],
                languages=len(languages),
                editable_readings=len(new["sdk_fields"]),
                sdk_subsystems=len(registry[name]["domain_sdk"]["subsystems"]),
                native_declared=meta["native_method_count"],
                native_named=len(labels),
                native_inventory=len(source_names),
                full_vendor_acceptance=new["full_vendor_acceptance"],
            )
        )
    counts = Counter(r["before"] for r in fields)
    totals = dict(
        previous_sha256=sha(previous),
        current_sha256=sha(current),
        equal_input_variants=len(fields),
        before=dict(counts),
        after_preserved=len(fields),
        restored=len(fields) - counts["preserved"],
        platforms_restored=sum(x["restored"] > 0 for x in platforms),
        native_declared=sum(r["native_declared"] for r in platforms),
        native_embedded=sum(x["embedded_lookup"] for x in inventory),
        native_inventory=len(inventory),
        native_offline_examples=sum(bool(x["vendor_sdk_method"]) for x in inventory),
    )
    check(totals["restored"] == sum(x["restored"] for x in platforms), "total")
    return totals, fields, platforms, inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("previous", "current", "sdk", "output"):
        parser.add_argument("--" + arg, type=lambda v: Path(v).resolve(), required=True)
    args = parser.parse_args()
    verify_gate()
    verify_output(args.output)
    totals, fields, platforms, inventory = compare(
        args.previous, args.current, args.sdk / "src/platform/platform_contracts.json"
    )
    args.output.mkdir(exist_ok=False, parents=True)
    for name, data in (("fields", fields), ("platforms", platforms), ("native-methods", inventory)):
        csv_file(args.output / (name + ".csv"), data)
        totals[name + "_sha256"] = sha(args.output / (name + ".csv"))
    save(args.output / "comparison.json", totals)
    print(json.dumps(totals))


if __name__ == "__main__":
    main()
