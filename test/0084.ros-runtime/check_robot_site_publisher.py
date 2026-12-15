"""Exercise robot_state's read-only site policy on an isolated ROS 2 test graph.

Run with SDK/platform on PYTHONPATH. Only the qualification topics below
are used. All bounds here are test inputs, not deployment policy.
"""
from contextlib import ExitStack
import json
import time

import rclpy
from sensor_msgs.msg import JointState
from robot_state import RobotState
from robot_state.full import RosJointState
from robot_state.peer import Site


def exercise(index, platform, nodes):
    api = RobotState(platform + "-site-full@1.0.0")
    topic = "/qualification/robot_site_" + str(index)
    config = dict(profile=api.route["profile"], topic=topic, frame_id="test_frame",
                  joints=["joint"], publisher="/station_a", max_age_ns=10**10, max_future_ns=0)
    with ExitStack() as scope:
        site = Site(api, config, scope)

        def publisher(node, count):
            pub = node.create_publisher(JointState, topic, 10)
            scope.callback(node.destroy_publisher, pub)
            until = time.monotonic() + 10
            expected = {item.get_fully_qualified_name() for item in nodes[:count]}
            while True:
                peers = site.node.get_publishers_info_by_topic(topic)
                names = {p.node_namespace.rstrip("/") + "/" + p.node_name for p in peers}
                if pub.get_subscription_count() and len(peers) == count and names == expected:
                    break
                if time.monotonic() > until:
                    raise TimeoutError("missing test endpoints on " + topic)
                time.sleep(0.025)
            return pub

        def send(pub, ns, rejection=None, frame="test_frame"):
            sec, nano = divmod(ns, 10**9)
            msg = RosJointState(sec, nano, frame, ("joint",), (0.25,))
            pub.publish(msg.to_ros())
            try:
                received = api.decode(site.read(time.monotonic_ns() + 5 * 10**9))
            except ValueError as exc:
                if rejection and rejection in str(exc) and site.pending is None:
                    return
                raise
            if rejection or received != msg:
                raise AssertionError((platform, rejection, received))

        first = publisher(nodes[0], 1)
        now = nodes[0].get_clock().now().nanoseconds
        send(first, now - 60 * 10**9, "stale")
        send(first, now + 60 * 10**9, "future")
        send(first, 0, "unset")
        send(first, now)
        send(first, now, "duplicate")
        send(first, now - 1, "out-of-order")
        send(first, now + 1, "metadata", "other")
        send(first, now + 1)
        second = publisher(nodes[1], 2)
        send(second, now + 2, "publisher")
        send(first, now + 3, "publisher")
        return dict(platform=platform, accepted=2,
                    rejected=["stale", "future", "unset", "duplicate", "backwards", "frame", "second", "ambiguous"])


def main():
    with ExitStack() as stack:
        rclpy.init(args=[])
        stack.callback(rclpy.shutdown)
        nodes = []
        for name in ("station_a", "station_b"):
            node = rclpy.create_node(name, enable_rosout=False, start_parameter_services=False)
            stack.callback(node.destroy_node)
            nodes.append(node)
        platforms = ("tesla-optimus", "agility-digit", "boston-dynamics-atlas", "boston-dynamics-stretch")
        for i, platform in enumerate(platforms):
            print(json.dumps(exercise(i, platform, nodes)), flush=True)


if __name__ == "__main__":
    main()
