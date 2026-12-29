"""Offline signature and wire checks. No broker process or physical device is started."""

import ast
from contextlib import contextmanager
import hashlib
import importlib
import inspect
import json
from pathlib import Path
import sys

from run_scene_vm import sha
from service_matrix import require


RELEASE = "pymycobot@4.0.8"


@contextmanager
def local_broker(sdk):
    """Resolve the SDK's local module imports without leaking aliases to other platforms."""
    root = (sdk / "platform/elephant").resolve()
    saved = {k: sys.modules.pop(k) for k in ("native_backend", "elephant") if k in sys.modules}
    sys.path.insert(0, str(root))
    try:
        broker = importlib.import_module("native_backend")
        api = broker.Elephant(RELEASE)
        require(Path(broker.__file__).resolve() == root / "native_backend.py", "Elephant backend")
        yield api, broker
    finally:
        sys.path.pop(0)
        for k in ("native_backend", "elephant"):
            sys.modules.pop(k, None)
        sys.modules.update(saved)


def declarations(package, names):
    definitions = {}
    digests = {}
    for path in sorted(names):
        src = Path(path)
        require(src.parts[:-1] == ("pymycobot-v4.0.8", "pymycobot") and src.suffix == ".py", path)
        f = package / src.name
        digests[src.name] = sha(f)
        tree = ast.parse(f.read_text(encoding="utf-8-sig"))
        for cls in ast.walk(tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            for fn in cls.body:
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    definitions[(f"{path}:{fn.lineno}", cls.name, fn.name)] = fn
    return definitions, digests


def parameters(fn):
    args = fn.args
    positional = [*args.posonlyargs, *args.args]
    defaults = [None] * (len(positional) - len(args.defaults)) + args.defaults

    def item(arg, kind, default=None):
        result = dict(name=arg.arg, kind=kind)
        if default is not None:
            try:
                result["default"] = ast.literal_eval(default)
            except (ValueError, TypeError):
                result["default_expression"] = ast.unparse(default)
        return result

    for i, (arg, default) in enumerate(zip(positional, defaults, strict=True)):
        if i == 0 and arg.arg in ("self", "cls"):
            continue
        kind = "POSITIONAL_ONLY" if i < len(args.posonlyargs) else "POSITIONAL_OR_KEYWORD"
        yield item(arg, kind, default)
    if args.vararg:
        yield item(args.vararg, "VAR_POSITIONAL")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        yield item(arg, "KEYWORD_ONLY", default)
    if args.kwarg:
        yield item(args.kwarg, "VAR_KEYWORD")


def check_binding(api, broker, name, params, route, digest):
    """Exercise both forms with distinctive values. No fabricated values reach the device SDK."""
    args, kwargs, named = [], {}, {}
    var_kw = var_pos = False
    for i, arg in enumerate(params):
        key, kind = arg["name"], arg["kind"]
        value = [i, -i - 1, "关节", b"\0\xff", 1 << 63, True, None]
        if kind == "VAR_POSITIONAL":
            args.extend([value, (1.25, -2)])
            var_pos = True
        elif kind == "VAR_KEYWORD":
            kwargs["additional_value"] = named["additional_value"] = value
            var_kw = True
        else:
            require(kind in ("KEYWORD_ONLY", "POSITIONAL_OR_KEYWORD"), name)
            if kind == "KEYWORD_ONLY":
                kwargs[key] = value
            else:
                args.append(value)
            named[key] = value

    for index, (positional, keywords) in enumerate(((args, kwargs), ([], named))):
        if index == 0 and not positional:
            request = api.native_request(method=name, **keywords)
        else:
            request = api.native_request(name, *positional, **keywords)
        raw = api.encode(route["request"], request)
        actual = broker.unpack_call(api, route, b"\0" + raw)
        require(actual == (positional, keywords), (name, "argument round trip"))
        digest.update(hashlib.sha256(raw).digest())

    # A method accepting arbitrary *args and **kwargs has no excess argument.
    if not (var_kw and var_pos):
        try:
            if var_kw:
                api.native_request(name, *args, "unexpected", **kwargs)
            else:
                api.native_request(name, *args, unexpected_value=1, **kwargs)
        except TypeError:
            return 1
        raise AssertionError((name, "unexpected argument accepted"))
    return 0


def check_cycle(api, broker, name, route, digest):
    values = {"int32": -17, "float64": 1.25, "bool": True, "int32[<=32]": [42, -8],
              "float64[<=32]": [1.0, -0.25, 4.5]}
    fields = route["native"]["fields"]
    signature = broker.signature(RELEASE, name)
    samples = [{k: values[t] for k, _, t, _ in fields}]
    if any(opt for _, _, _, opt in fields):
        samples.append({k: None if opt else values[t] for k, _, t, opt in fields})
    if any(p.default is not inspect.Parameter.empty for p in signature.parameters.values()):
        samples.append({k: values[t] for k, _, t, _ in fields if signature.parameters[k].default is inspect.Parameter.empty})
    for kwargs in samples:
        expected = signature.bind(**kwargs)
        expected.apply_defaults()
        record = api.cycle_request(name, **kwargs)
        raw = api.encode(route["request"], record)
        args, other = broker.unpack_call(api, route, b"\0" + raw)
        bound = signature.bind(*args, **other)
        require(bound.arguments == expected.arguments, (name, "cycle round trip"))
        digest.update(hashlib.sha256(raw).digest())


def check_contracts(sdk, package):
    base = sdk / "platform/elephant"
    profile = json.loads((base / "native_api.json").read_bytes())[RELEASE]
    catalog = profile["methods"]
    rows = []
    with local_broker(sdk) as (api, broker):
        resolved = {name: api.native_method(name) for name in catalog}
        defs, files = declarations(package, {row["source"].rsplit(":", 1)[0] for row in resolved.values()})
        for name, desc in sorted(resolved.items()):
            wire = catalog[name]
            require(desc["parameters"] == wire["parameters"], (name, "changed wire arguments"))
            if desc != wire:
                spec = profile["models"][name.split("/")[0]]
                require(desc["source"].rsplit(":", 1)[0] == spec["source"], (name, "implementation module"))
            fn = defs[desc["source"], desc["declaring_class"], desc["attribute"]]
            expected = list(parameters(fn))
            require(json.dumps(expected, sort_keys=True) == json.dumps(desc["parameters"], sort_keys=True),
                    (name, "parameters", expected, desc["parameters"]))
            require(isinstance(fn, ast.AsyncFunctionDef) == desc["coroutine"], (name, "coroutine"))
            decorators = [ast.unparse(x) for x in fn.decorator_list]
            kind = ("property_get" if "property" in decorators else "property_set"
                    if fn.name + ".setter" in decorators else "call")
            require(kind == desc["kind"], (name, "property"))
            digest = hashlib.sha256()
            route = api._routes[RELEASE + ":call:" + desc["route"]]
            require(name == route["native"]["model"] + "/" + route["native"]["method"], name)
            rejected = check_binding(api, broker, name, expected, route, digest)
            if "cycle" in desc:
                cyclic = api._routes[RELEASE + ":call:" + desc["cycle"]]
                require(name == cyclic["native"]["model"] + "/" + cyclic["native"]["method"], name)
                check_cycle(api, broker, name, cyclic, digest)
            rows.append(dict(name=name, source=desc["source"], cycle="cycle" in desc, rejected=rejected,
                             wire=digest.hexdigest()))
    return dict(release=RELEASE, sdk={f: sha(base / f) for f in
                ("elephant.py", "native_backend.py", "native_api.json", "catalog.json", "routes.json")},
                source_files=files, rows=rows, scope="signature_and_argument_transport")
