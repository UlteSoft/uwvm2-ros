"""Exercise methods requiring pre-existing state or a controlled reply. No devices or sockets."""

import copy
import functools
import io
import json
import operator
import signal
from contextlib import redirect_stdout, redirect_stderr

import elephant_run as e
from evidence import guard, OUT, check, output, digest
from elephant_contracts import local_broker, RELEASE

DEBUG = "Mercury MercuryArmsSocket MercurySocket Pro400 Pro400Client Pro630 Pro630Client".split()
GROUPS = {
    "ChassisControl": "go_straight set_color",
    "ConveyorAPI": "read flush open",
    "ElephantRobot": "set_ip program_open",
    "Exoskeleton": "get_atom_version get_basic_version",
    "ExoskeletonSocket": "get_atom_version get_basic_version",
    "MapNavigation": "unpause clearPosition",
    "MercuryChassis": "is_move_end",
    "MyAGVPro": "clear open",
    "MyAgv": "clear open",
    "MyBuddyEmoticon": "add_file_path del_file_path pause run join",
    "Pro450Client": "set_limit_switch",
    **{name: "identify_print" for name in DEBUG},
}
NAMES = {model + "/" + m for model, methods in GROUPS.items() for m in methods.split()}


class Sample:
    def __init__(self, name, b):
        self.model, self.method = name.split("/")
        self.args = []
        self.trace = []
        self.result = None
        self.before = {}
        self.after = {}
        self.variant = b
        m = self.method
        if self.model == "ChassisControl":
            self.before = dict(Send_Data=[0] * 11)
            if m == "set_color":
                self.args = [2, 17, 251] if b else [0, 0, 0]
                frame = [123, 4, int(b), *self.args, 0, 0, 0]
            else:
                self.args = [0.375 if b else 0.125]
                frame = [123, 0, 0, 1, 119, 0, 0, 0, 0] if b else [123, 0, 0, 0, 125, 0, 0, 0, 0]
            frame += [functools.reduce(operator.xor, frame), 125]
            self.after = dict(Send_Data=frame)
            self.trace = [("serial", bytes(frame)), ("flush",)]
        elif m == "read":
            self.args = [2] if b else []
            self.result = b"ab" if b else b"abcd"
            self.trace = [("read", 2 if b else 4)]
        elif m == "flush":
            self.trace = [("flush",)]
        elif m == "open":
            self.trace = [("port-open",)]
        elif m == "clear":
            self.trace = [("reset-input",), ("reset-output",)]
            if self.model == "MyAgv":
                self.trace.reverse()
        elif m == "identify_print":
            self.before = dict(all_debug_data=[[3, 9], [4, 7]] if b else [[20, 4]])
            self.result = self.before["all_debug_data"]
            self.after = dict(all_debug_data=[])
        elif m == "set_ip":
            self.args = ["offline.invalid", 1234]
            self.before = dict(is_client_started=b, ADDR=("offline", 1234))
            self.after = dict(is_client_started=b, ADDR=("offline", 1234) if b else tuple(self.args))
            self.result = not b
        elif m == "program_open":
            self.args = ["fixture2" if b else "fixture1"]
            self.trace = [("command", "program_open(" + self.args[0] + ")\n")]
            self.result = 1 if b else 0
        elif m in ("get_atom_version", "get_basic_version"):
            atom = m == "get_atom_version"
            self.args = [int(b)] if atom else []
            self.trace = [("query", [254, 254, *([3, 7, *self.args] if atom else [2, 6]), 250])]
            self.result = 3.2 if b else 1.6
        elif m == "unpause":
            self.before = dict(is_running=True)
            self.after = dict(is_running=False)
            self.trace = [("join",)]
        elif m == "clearPosition":
            self.before = {
                **{"flag_" + n: False for n in ("HomePosition", "Parking", "Charge", "Load", "Unload")},
                "point_count": 1,
            }
            self.after = {k: (0 if k == "point_count" else True) for k in self.before}
        elif m == "is_move_end":
            self.before = self.after = dict(move_end=b)
            self.result = b
        elif m == "join":
            self.trace = [("join",)]
        elif m in ("pause", "run"):
            self.before = dict(stop_play=m != "pause")
            self.after = dict(stop_play=m == "pause")
        elif m in ("add_file_path", "del_file_path"):
            entries = [["a", 1], ["b", 2]]
            self.before = {"_MyBuddyEmoticon__file_path": copy.deepcopy(entries)}
            if m == "add_file_path":
                self.args = [["d" if b else "c", 3]]
                entries.extend(self.args)
            else:
                self.args = [int(b)]
                entries.pop(int(b))
            self.after = {"_MyBuddyEmoticon__file_path": entries}
        elif m == "set_limit_switch":
            self.args = [2, int(b)]
            self.before = dict(sync_mode=not b)
            self.after = dict(sync_mode=b)
        else:
            raise AssertionError(name)

    def setup(self, obj, trace):
        m = self.method
        check(m not in vars(obj), m)
        vars(obj).update(copy.deepcopy(self.before))
        port = obj._serial_port
        if m == "open":
            port.is_open = False
        if m == "read":
            port.in_waiting = 4

            def read(size):
                trace.append(("read", size))
                return b"abcd"[:size]

            port.read = read
        if self.model == "ChassisControl" or m == "flush":
            port.flush = lambda: trace.append(("flush",))
        if m == "clear":
            port.reset_input_buffer = lambda: trace.append(("reset-input",))
            port.reset_output_buffer = lambda: trace.append(("reset-output",))
        if m == "program_open":

            def request(cmd):
                trace.append(("command", cmd))
                return "1" if self.variant else "0"

            obj.send_command = request
        if m in ("get_atom_version", "get_basic_version"):

            def reply(frame):
                trace.append(("query", frame))
                return ("aa" if m == "get_atom_version" else "") + ("20" if self.variant else "10")

            obj._commmon = reply
        if m in ("unpause", "join"):
            obj.t = obj.thread = e.SimpleNamespace(join=lambda: trace.append(("join",)))
        if m == "clearPosition":
            check(len(obj.pose_array.poses) == 1, m)

    def observe(self, obj, trace, value):
        observed = {k: getattr(obj, k) for k in self.after}
        check(
            trace == self.trace
            and value == self.result
            and type(value) == type(self.result)
            and observed == self.after,
            (self.model, self.method, trace, value, observed),
        )
        if self.method == "open":
            check(obj._serial_port.is_open, self.model)
        if self.method == "clearPosition":
            check(obj.pose_array.poses == [], self.model)
        check(trace or value is not None or observed != self.before, self.method)


class Worker(e.Pipe):
    def recv_bytes(self, size):
        message = super().recv_bytes(size)
        self.sample.setup(self.obj, self.events)
        return message

    def send_bytes(self, data):
        if self.current:
            # Parent decodes the real worker reply and checks byte-for-byte packing.
            super().send_bytes(data)
            self.sample.observe(self.obj, self.events, self.current[4])
        else:
            super().send_bytes(data)


def run():
    guard()
    signal.signal(signal.SIGPROF, e.alarm)
    records = json.loads((OUT / "elephant.json").read_text())
    classes, *hooks = e.original()
    with local_broker(e.SDK) as (api, b):
        for name in sorted(NAMES):
            original = records[name]
            desc = e.METHODS[name]
            check(
                original["level"] == "signature"
                and original["source"] == desc["source"]
                and "rejection" not in original,
                name,
            )
            model, m = name.split("/")
            cls = classes[model]
            cases = []
            for alt in (False, True):
                scenario = Sample(name, alt)
                trace, value = e.direct(cls, hooks, desc, scenario.args, scenario)
                key = RELEASE + ":call:" + desc["route"]
                route = api._routes[key]
                check(route["native"]["model"] + "/" + route["native"]["method"] == name, name)
                payload = b"\0" + api.encode(route["request"], api.native_request(name, *scenario.args))
                check(b.pack(b.unpack_call(api, route, payload)) == b.pack((scenario.args, {})), name)
                row = dict(
                    inputs=b.encode_value(scenario.args),
                    events=[x[0] for x in trace],
                    prior=b.encode_value(scenario.before),
                    after=b.encode_value(scenario.after),
                    result=b.encode_value(value),
                )
                pipe = Worker(api, b, model, cls, hooks, [(name, key, payload, trace, value, row)])
                pipe.sample = Sample(name, alt)
                b.run_worker(pipe, pipe.site, lambda *args, receiver=pipe.obj: receiver)
                check(pipe.count == 1, name)
                cases.append(row)
                if m in ("open", "flush", "clear", "join", "unpause", "clearPosition", "pause", "run"):
                    break
            check(len({digest(b.pack(v)) for v in cases}) == len(cases), name)
            original.pop("reason")
            original.update(
                level="transport" if cases[0]["events"] else "value",
                state_cases=cases,
                **{k: cases[0][k] for k in ("request", "response", "observation", "inputs", "events")},
            )
    return records


if __name__ == "__main__":
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        result = run()
    output("elephant", result)
