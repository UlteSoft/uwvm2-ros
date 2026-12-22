"""Check the cached argument binder against an uncached reference on every Stretch shape."""

import gc
import inspect
import json
import statistics
import sys
import time
from collections import Counter

from evidence import OUT, SITE, check, guard

sys.path.insert(0, str(SITE / "hello_robot"))
import native as site


def original(desc, args, kwargs):
    if type(args) not in (list, tuple) or type(kwargs) is not dict or not all(type(k) is str for k in kwargs):
        raise ValueError("invalid argument vectors")
    kinds = dict(
        posonly=inspect.Parameter.POSITIONAL_ONLY,
        pos=inspect.Parameter.POSITIONAL_OR_KEYWORD,
        args=inspect.Parameter.VAR_POSITIONAL,
        kw=inspect.Parameter.KEYWORD_ONLY,
        kwargs=inspect.Parameter.VAR_KEYWORD,
    )
    params = [
        inspect.Parameter(name, kinds[kind], default=inspect.Parameter.empty if default is None else default)
        for name, kind, default in desc["parameters"]
    ]
    inspect.Signature(params).bind(*args, **kwargs)


def outcome(f, d, a, k):
    try:
        f(d, a, k)
    except (TypeError, ValueError) as exc:
        return type(exc).__name__, str(exc)
    return True


def matrix():
    data = site.catalog(site.HERE / "native_api.json")
    shapes = {}
    declarations = 0
    for module in data["modules"].values():
        for table in [module["functions"], *[cls["methods"] for cls in module["classes"].values()]]:
            for v in table.values():
                params = v["parameters"]
                declarations += 1
                shapes.setdefault(tuple(map(tuple, params)), v)
    rows = []
    checks = Counter()
    for params, v in shapes.items():
        args = [i for i, (_, k, _) in enumerate(params) if k in ("pos", "posonly")]
        kw = {n: i for i, (n, k, _) in enumerate(params) if k == "kw"}
        tests = [
            (args, kw),
            ([], {}),
            (args + ["excess"], kw),
            (args, dict(kw, unexpected=1)),
            (args, {1: 1}),
            (None, kw),
            (args, {n: 1 for n, k, _ in params if k == "pos"}),
        ]
        for a, kwargs in tests:
            ref = outcome(original, v, a, kwargs)
            check(outcome(site._validate_args, v, a, kwargs) == ref, params)
            checks["accepted" if ref is True else "rejected"] += 1
        if outcome(original, v, args, kw) is True:
            rows.append((v, args, kw))
    check(len(shapes) == len(rows), (len(shapes), len(rows)))
    desc = dict(parameters=[["a", "pos", None]])
    site._validate_args(desc, [], {"a": 1})
    desc["parameters"][0][0] = "b"
    check(outcome(site._validate_args, desc, [], {"a": 1}) is not True, "mutable descriptor reused")
    api = site.HelloRobot("ai-client@0.3.3")
    for n in ["Operation.set_on_failure", "Task.add_operation"]:
        op = "stretch.core.task." + n
        key, value = api.native_request(op, operation=site.Reference("local"))
        check(
            value["operation"] == op
            and json.loads(value["arguments"])["kwargs"]["operation"] == {"$ref": "local"},
            n,
        )
        check((key, value) == api.native_call_record(op, kwargs={"operation": site.Reference("local")}), n)
    op = "stretch.core.task.Task.add_operation"
    noarg = next(
        n
        for n, (_, v) in site.operations(api.version, "stretch.core.task.Task").items()
        if v["kind"] == "method" and not v["parameters"]
    )
    name = "stretch.core.task.Task." + noarg
    check(api.native_request(operation=name) == api.native_request(name), name)
    return rows, dict(declarations=declarations, shapes=len(shapes), outcomes=dict(checks))


def benchmark(rows, before=original, after=site._validate_args, repeats=3):
    data = []

    def measure(fn):
        start = time.thread_time_ns()
        for i in range(repeats):
            for desc, args, kw in rows:
                fn(desc, args, kw)
        return time.thread_time_ns() - start

    measure(before)
    measure(after)
    prev = gc.isenabled()
    gc.disable()
    try:
        for j in range(15):
            order = [before, after][:: 1 if j % 2 == 0 else -1]
            sample = {fn: measure(fn) for fn in order}
            data.append([sample[before], sample[after]])
    finally:
        if prev:
            gc.enable()
    counts = len(rows) * repeats
    medians = [statistics.median(r) / counts for r in zip(*data)]
    return dict(
        clock="thread_time_ns",
        pairs=data,
        calls_per_sample=counts,
        median_ns=medians,
        speedup=medians[0] / medians[1],
    )


def requests():
    from stretch_run import locate, vectors

    clients = {}
    rows = []
    for name, version, module, _, _, _, desc, _ in locate():
        if version not in clients:
            clients[version] = site.HelloRobot(version)
        args, kw = vectors(desc["parameters"], False)
        rows.append(((clients[version], module + "." + name), args, kw))

    def encode(client, args, kw):
        api, op = client
        key, record = api.native_request(op, *args, **kw)
        return api.encode(api._routes[key]["request"], record)

    cached = site._resolve_operation
    before = cached.__wrapped__
    current = site._validate_args

    def run_with(resolve, validate):
        def invoke(client, args, kw):
            site._resolve_operation = resolve
            site._validate_args = validate
            return encode(client, args, kw)

        return invoke

    try:
        before_call = run_with(before, original)
        after_call = run_with(cached, current)
        check(
            [before_call(*row) for row in rows] == [after_call(*row) for row in rows],
            "binding changed request bytes",
        )
        for (api, op), args, kw in rows:
            previous = after_call((api, op), args, kw)
            desc = api.signature(op)
            desc["group"] = "invalid"
            if desc["parameters"]:
                desc["parameters"][0][0] = "invalid"
            check(previous == after_call((api, op), args, kw) and api.signature(op)["group"] != "invalid", op)
        return benchmark(rows, before_call, after_call, repeats=1)
    finally:
        site._validate_args = current
        site._resolve_operation = cached


if __name__ == "__main__":
    guard()
    rows, summary = matrix()
    summary["binder"] = benchmark(rows)
    summary["request"] = requests()
    print(summary)
    (OUT / "binding.json").write_text(json.dumps(summary, sort_keys=True))
