"""Stretch signature and endpoint tests. Source bodies use a disconnected instance."""

import array
import ast
import asyncio
import copy
import functools
import inspect
import io
import json
import math
import signal
import struct
import sys
import threading
from contextlib import redirect_stderr, redirect_stdout
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from evidence import SITE, SOURCE, check, digest, guard, names, output
from stretch_events import CASES, Events
from stretch_state import Fixture

HERE = SITE / "hello_robot"
sys.path.insert(0, str(HERE))
import native as site

md = json.load(open(SITE / "hello_robot/native_api.json"))
labels = "body4@2026.10.21.2 body@0.7.31 body@0.1.9 ai-client@0.3.3 body4@2026.6.25 body@0.3.5.dev0 mujoco4@2026.5.7 body@0.4.27 body@0.7.2 body@0.3.5.dev2 body@0.1.2 body@0.0.9 body4@2026.5.27 mujoco@0.5.0 body@0.7.12 body4@2026.11.2".split()


def locate():
    sel = set(names("hello_robot"))
    for k in labels:
        profile = md["profiles"][k]
        base = SOURCE / k
        files = {digest(f.read_bytes()): f for f in sorted(base.rglob("*.py"))}
        for mod, h in profile["modules"].items():
            m = md["modules"][h]
            for owner, c in m["classes"].items():
                for n, a in c["methods"].items():
                    name = owner + "." + n
                    if name not in sel or a["kind"] != "method":
                        continue
                    check(h in files, (k, mod, owner, "missing source digest"))
                    sel.remove(name)
                    yield name, k, mod, h, owner, n, a, files[h]
    check(not sel, sorted(sel))


@functools.lru_cache(None)
def declarations(path):
    tree = ast.parse(path.read_bytes())
    return {
        (c.name, m.name): m
        for c in ast.walk(tree)
        if isinstance(c, ast.ClassDef)
        for m in c.body
        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def signature(fn):
    a = fn.args
    pos = a.posonlyargs + a.args
    for i, (arg, val) in enumerate(zip(pos, [None] * (len(pos) - len(a.defaults)) + a.defaults)):
        if i == 0 and not any(ast.unparse(d) == "staticmethod" for d in fn.decorator_list):
            continue
        yield [arg.arg, "posonly" if arg in a.posonlyargs else "pos", ast.unparse(val) if val else None]
    if a.vararg:
        yield [a.vararg.arg, "args", None]
    for arg, val in zip(a.kwonlyargs, a.kw_defaults):
        yield [arg.arg, "kw", ast.unparse(val) if val else None]
    if a.kwarg:
        yield [a.kwarg.arg, "kwargs", None]


def screen(fn):
    if fn.decorator_list:
        return False
    if not fn.args.args or fn.args.args[0].arg != "self":
        return False
    for n in ast.walk(fn):
        if isinstance(
            n, (ast.Import, ast.ImportFrom, ast.While, ast.Yield, ast.YieldFrom, ast.Global, ast.Nonlocal)
        ):
            return False
        if isinstance(n, ast.Attribute) and n.attr.startswith("__"):
            return False
    return True


class Timeout(BaseException):
    pass


def limit(*args):
    raise Timeout()


def externals(fn):
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            name = ast.unparse(n.func).split(".")
            if name[0] == "self" and len(name) > 1 and name[-1] != fn.name:
                yield name[1:]


@functools.lru_cache(None)
def dependencies(path, owner):
    classes = {c.name: c for c in ast.parse(path.read_bytes()).body if isinstance(c, ast.ClassDef)}
    fields = {}

    def constants(name):
        if name not in classes:
            return
        c = classes[name]
        for base in c.bases:
            constants(ast.unparse(base))
        for item in c.body:
            if (
                isinstance(item, ast.Assign)
                and len(item.targets) == 1
                and isinstance(item.targets[0], ast.Name)
            ):
                try:
                    value = ast.literal_eval(item.value)
                except (ValueError, TypeError):
                    continue
                if type(value) in (str, int, float, bool):
                    fields[item.targets[0].id] = value

    constants(owner)
    # Load pure struct packers from the same, digest-pinned release.
    root = path.relative_to(SOURCE).parts[0]
    profile = md["profiles"][root]
    for mod in ("stretch_body.transport", "stretch4_body.core.transport.transport_util"):
        if mod not in profile["modules"]:
            continue
        for item in (SOURCE / root).rglob(mod.rsplit(".", 1)[-1] + ".py"):
            if digest(item.read_bytes()) != profile["modules"][mod]:
                continue
            try:
                tree = ast.parse(item.read_bytes())
            except SyntaxError:
                continue  # optional helpers requiring Python 2
            helpers = [
                f
                for f in tree.body
                if isinstance(f, ast.FunctionDef)
                and not f.decorator_list
                and f.name.startswith(("pack_", "unpack_"))
                and f.name.endswith("_t")
            ]
            return fields, compile(ast.Module(helpers, type_ignores=[]), str(item), "exec")
    return fields, None


@functools.lru_cache(None)
def module_constants(path):
    # Legacy stretch_body stores the protocol numbers at module scope.
    # No module initialization, imports, dynamic calls or expression evaluation.
    constants = {}
    for node in ast.parse(path.read_bytes()).body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        name = node.targets[0]
        if not isinstance(name, ast.Name) or not name.id.startswith(
            ("MODE_", "TRIGGER_", "RPC_", "CONFIG_", "STATE_", "DIAG_")
        ):
            continue
        if isinstance(node.value, ast.Constant) and type(node.value.value) is int:
            constants[name.id] = node.value.value
    return constants


def build(fn, path, owner):
    env = {
        "__builtins__": {},
        "arr": array,
        "array": array,
        "math": math,
        "struct": struct,
        "pi": math.pi,
        "time": SimpleNamespace(time=lambda: 10.0, monotonic=lambda: 10.0),
    }
    import builtins

    for k in "float int str bytes bytearray enumerate zip len abs list dict tuple min max bool pow round sum any all range isinstance type set print ValueError RuntimeError AssertionError KeyError DeprecationWarning NotImplementedError".split():
        env["__builtins__"][k] = getattr(builtins, k)
    import __future__

    fields, helpers = dependencies(path, owner)
    env.update(module_constants(path))
    if helpers:
        exec(helpers, env)
    code = compile(
        ast.Module([fn], type_ignores=[]),
        str(path),
        "exec",
        flags=__future__.annotations.compiler_flag,
        dont_inherit=True,
    )
    exec(code, env)
    return type(owner, (), {**fields, fn.name: env[fn.name]})


def instance(cls, fn, fixture=None):
    obj = cls()
    trace = []
    obj.hw_valid = True
    obj.lock = threading.RLock()
    obj._trigger = 0
    obj._dirty_read_gains_from_flash = False
    obj._dirty_trigger = False
    obj._dirty_command = False
    obj.name = "offline"
    obj.board_info = {"hardware_id": 0, "protocol_version": "p0"}
    obj.usb = "offline"
    obj.force_N_per_A = 1.0

    def callback(key):
        def event(*args, **kwargs):
            trace.append((key, copy.deepcopy(args), copy.deepcopy(kwargs)))
            return 1

        return event

    for field in [
        "status",
        "params",
        "gains",
        "command",
        "config",
        "_status",
        "_command",
        "_params",
        "_gains",
    ]:
        setattr(obj, field, {})
    if cls.__name__ in ("Stepper", "StepperBase") and fn.name in ("enable_pos_pid", "enable_pos_traj"):
        obj.status["pos"] = 0.375
    for parts in externals(fn):
        if fixture and not all(p.isidentifier() for p in parts):
            continue
        item = obj
        for field in parts[:-1]:
            if not hasattr(item, field):
                setattr(item, field, SimpleNamespace())
            item = getattr(item, field)
        if not hasattr(item, parts[-1]):
            setattr(item, parts[-1], callback(".".join(parts)))
    if fixture:
        return fixture.setup(obj, trace)
    return obj, trace


def state(obj):
    return {
        k: v
        for k, v in vars(obj).items()
        if not callable(v) and not isinstance(v, SimpleNamespace) and k != "lock"
    }


class Dispatch:
    def __init__(self, qualified):
        self.op = qualified
        self.called = 0

    def authorize(self, op, data, deadline):
        return op == self.op

    def resolve(self, owner):
        return self.obj

    def call(self, desc, data, deadline):
        self.called += 1
        check(desc["owner"] + "." + desc["method"] == self.op, self.op)
        return [data["args"], data["kwargs"]]


def transact(api, op, args, kw, cls=None, fn=None, factory=None, fixture=None, capture=()):
    if capture:
        key, record = api.native_call_record(op, args, kw, capture=capture)
    else:
        key, record = api.native_request(op, *args, **kw)
    route = api._routes[key]
    raw = b"\0" + api.encode(route["request"], record)
    # Exercise the production codec and policy dispatch with a test session.
    # Do not start a device session or import drivers at module scope.
    ep = object.__new__(site.Endpoint)
    ep.api, ep.route = api, route
    ep.profile = md["profiles"][api.version]
    endpoint = ep.session = Dispatch(op)
    ep.worker = endpoint if cls is None else None
    mod, owner, member = op.rsplit(".", 2)
    module = ModuleType(mod)
    if cls:
        setattr(module, owner, cls)
        endpoint.obj, events = (factory(), []) if factory else instance(cls, fn, fixture)

        def check_module(requested):
            check(requested == mod, op)

        ep._check_module = check_module
    with patch.dict(sys.modules, {mod: module}):
        reply = ep._invoke(raw, 2**63 - 1)
    value = site.native_result(api._unframe(route["response"], reply))
    obs = events if cls else endpoint.called
    if cls:
        obs = [
            events,
            fixture.observe(endpoint.obj, events) if hasattr(fixture, "observe") else state(endpoint.obj),
        ]
    return value, obs, digest(raw), digest(reply)


def vectors(spec, distinct):
    args, kw = [], {}
    for i, (name, kind, default) in enumerate(spec):
        if not distinct and default is not None:
            continue
        value = [i, b"\0\xff", -i - 1, "试验", None, True, (0.25,)] if distinct else 1
        if not distinct:
            if name in ["s", "reply", "raw"]:
                value = bytearray(512)
            if name in ["status", "command", "unpack_to", "data"]:
                value = {}
            if name in ("sidx", "i", "idx"):
                value = 0
            if name in ("joint_name", "name"):
                value = "joint"
            if name in ("q", "joint_angles"):
                value = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
        if kind == "args":
            if distinct:
                args.append(value)
        elif kind == "kwargs":
            if distinct:
                kw["supplement"] = value
        elif kind == "kw":
            kw[name] = value
        else:
            args.append(value)
    return args, kw


def canonical(value):
    return json.dumps(site._encode(value), sort_keys=True, allow_nan=False).encode()


def compare_body(path, owner, fn, api, op, params, fixture=None):
    cls = build(fn, path, owner)
    obj, trace = instance(cls, fn, fixture)
    if fixture:
        fixture.environment(getattr(cls, fn.name).__globals__)
    before = canonical(state(obj))
    args, kw = vectors(params, False)
    if fixture:
        fixture.values(params, args, kw)
    result = getattr(obj, fn.name)(*copy.deepcopy(args), **copy.deepcopy(kw))
    if inspect.isawaitable(result):
        result = asyncio.run(result)
    final = state(obj)
    if owner in ("Stepper", "Pimu") and "TRIGGER_" in ast.unparse(fn) and obj._dirty_trigger:
        triggers = [n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id.startswith("TRIGGER_")]
        if len(triggers) == 1:
            check(obj._trigger == module_constants(path)[triggers[0]], op)
    if owner in ("Stepper", "StepperBase") and fn.name in ("enable_pos_pid", "enable_pos_traj"):
        check(len(trace) == 1 and trace[0][2]["x_des"] == 0.375, op)
    if not trace and result is None and before == canonical(final):
        return None
    if isinstance(fixture, Events):
        fixture.verify(result, trace, final)
    want = canonical([result, [trace, final]])
    value, observed, req, reply = transact(api, op, args, kw, cls, fn, fixture=fixture)
    check(want == canonical([value, observed]), (op, "body result mismatch"))
    receipt = dict(level="body", request=req, response=reply, observation=digest(want))
    if isinstance(fixture, Events):
        receipt["transition"] = {"events": trace, "history": final.get("monitor_history"), "value": result}
    if fixture:
        receipt["fixture"] = dict(
            result=result is not None,
            events=[event[0] for event in trace],
            state_changed=before != canonical(final),
            endpoint=digest(canonical([value, observed])),
        )
    return receipt


def run():
    guard()
    results = {}
    signal.signal(signal.SIGPROF, limit)
    for name, k, mod, h, owner, n, a, path in locate():
        fn = declarations(path)[owner, n]
        params = list(signature(fn))
        op = mod + "." + name
        check(a["asynchronous"] == isinstance(fn, ast.AsyncFunctionDef), op)
        check(params == a["parameters"], (op, a, params))
        api = site.HelloRobot(k)
        check(api.signature(op)["declared"] == mod, op)
        args, kw = vectors(params, True)
        value, calls, req, reply = transact(api, op, args, kw)
        check(calls == 1 and canonical(value) == canonical([args, kw]), (name, "dispatch mismatch"))
        row = results[name] = dict(
            level="dispatch",
            version=k,
            source=mod + ":" + str(fn.lineno),
            module_sha256=h,
            request=req,
            response=reply,
            observation=digest(canonical(value)),
        )
        from stretch_units import probe

        from stretch_packets import packets
        from stretch_status import status_cases
        from stretch_components import component

        packet = packets(sys.modules[__name__], name, path, owner, fn, api, op) or status_cases(
            sys.modules[__name__], path, owner, fn, api, op
        )
        packet = packet or component(sys.modules[__name__], name, path, owner, fn, api, op)
        if packet:
            row.update(packet)
            continue
        if name in CASES:
            check(screen(fn), name)
            extra = compare_body(path, owner, fn, api, op, params, Events(owner, n))
            check(extra and "transition" in extra, name)
            row.update(extra)
            continue
        result = probe(k, path, owner, fn, api, op, md, build, transact, canonical)
        if result:
            row.update(result)
            continue
        if not screen(fn):
            row["reason"] = "decorator or external runtime"
            continue
        try:
            signal.setitimer(signal.ITIMER_PROF, 1.0)
            result = compare_body(path, owner, fn, api, op, params)
            if result:
                row.update(result)
            else:
                row["reason"] = "no observable output"
        except (NotImplementedError, DeprecationWarning) as exc:
            # Record a vendor refusal separately from a successful return.
            # The normal dispatch receipt above remains a transport-only test.
            row["reason"] = type(exc).__name__
            args, kw = vectors(params, False)
            cls = build(fn, path, owner)
            key, record = api.native_request(op, *args, **kw)
            raw = b"\0" + api.encode(api._routes[key]["request"], record)
            try:
                transact(api, op, args, kw, cls, fn)
            except type(exc) as forwarded:
                check(str(forwarded) == str(exc), (name, "exception changed"))
                for error in (exc, forwarded):
                    tb = error.__traceback__
                    while tb.tb_next:
                        tb = tb.tb_next
                    check(
                        tb.tb_frame.f_code.co_filename == str(path) and tb.tb_frame.f_code.co_name == fn.name,
                        (name, "exception source"),
                    )
                row["rejection"] = dict(request=digest(raw), type=type(exc).__name__, message=str(exc))
            else:
                raise AssertionError((name, "missing original refusal"))
        except (
            AttributeError,
            NameError,
            TypeError,
            ValueError,
            IndexError,
            KeyError,
            RuntimeError,
            ZeroDivisionError,
            struct.error,
        ) as exc:
            row["reason"] = type(exc).__name__
        finally:
            signal.setitimer(signal.ITIMER_PROF, 0)
        if row["level"] == "dispatch" and "rejection" not in row:
            try:
                signal.setitimer(signal.ITIMER_PROF, 1.0)
                more = compare_body(path, owner, fn, api, op, params, Fixture(owner, n))
                if more:
                    row.pop("reason", None)
                    row.update(more)
            except (
                AttributeError,
                NameError,
                TypeError,
                ValueError,
                IndexError,
                KeyError,
                RuntimeError,
                ZeroDivisionError,
                struct.error,
                DeprecationWarning,
            ) as exc:
                row["fixture_error"] = type(exc).__name__
            finally:
                signal.setitimer(signal.ITIMER_PROF, 0)
    return results


if __name__ == "__main__":
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        results = run()
    output("hello_robot", results)
