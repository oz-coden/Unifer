"""Versioned contracts for the public npm surface of a checked Unifer library."""
import json
from pathlib import Path

from effect_flow import PARENT, covered
import failure_types as failures
import ir_types
from npm_bridge import PACKAGE
from package_manifest import PackageError, read_json, valid_version
from typed_ops import async_functions


FORMAT = "unifer.api/1"


def boundary(shape):
    """Check that a JS caller can create and consume this public shape."""
    if isinstance(shape, str):
        return shape in ("string", "boolean", "bigint", "IntRange", "Failure", "None", *ir_types.NUMBERS)
    kind, *items = shape
    if kind == "Failures":
        return all(t in failures.LEAVES for t in items)
    return (kind.split(":")[0] in ("Array", "Tuple", "Map", "Set", "Option", "Result")
            and all(map(boundary, items)))


def snapshot(vm, program, name, version):
    """Use the same ordered exports, argument guards and async graph as the emitter."""
    suspended = async_functions(program["functions"], vm.project.npm)
    exports = {}
    for i, (key, full) in enumerate(vm.project.library_names.items()):
        fn = program["functions"][i]
        params = fn["types"][:fn["params"]]
        for j in fn.get("naturals", ()):
            params[j] = "nat"
        effects = set(vm.effects[full])
        # Body effects assume the caller satisfies the preconditions. A JS
        # caller also sees the guard at entry, even for a pure function.
        rules = vm.functions[full].get("contracts").all("contract")
        if any("debug" not in c.parts and "return" not in c.words() for c in rules):
            effects.add("PreconditionViolation")
        exports[key] = {"parameters": params, "returns": fn["returns"],
                        "async": i in suspended, "effects": sorted(effects)}
    return {"format": FORMAT, "name": name, "version": version, "exports": exports}


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _public_type(t):
    if not isinstance(t, str):
        return False
    try:
        return ir_types.valid(t) and boundary(ir_types.schema(t))
    except (ValueError, RecursionError):
        return False


def validate(data):
    if (not isinstance(data, dict) or data.get("format") != FORMAT
            or set(data) != {"format", "name", "version", "exports"}
            or not isinstance(data["name"], str) or not PACKAGE.fullmatch(data["name"])
            or not valid_version(data["version"]) or not isinstance(data["exports"], dict)
            or not data["exports"]):
        raise PackageError(f"invalid API baseline: expected {FORMAT} with named exports")
    for key, fn in data["exports"].items():
        if (not key.isascii() or not key.isidentifier() or key in ("main", "then", "default")
                or not isinstance(fn, dict) or set(fn) != {"parameters", "returns", "async", "effects"}
                or type(fn["async"]) is not bool or not isinstance(fn["parameters"], list)
                or not all(t == "nat" or _public_type(t) for t in fn["parameters"])
                or not (fn["returns"] == "void" or _public_type(fn["returns"]))
                or not isinstance(fn["effects"], list)
                or not all(isinstance(t, str) and (t in PARENT or t in ("Effect", "UnknownCall"))
                           for t in fn["effects"])
                or len(set(fn["effects"])) != len(fn["effects"])):
            raise PackageError(f"invalid API baseline for export {key!r}")


def load(path):
    """Only read JSON. A package's JS and declaration files are never loaded."""
    path = Path(path)
    data = read_json(path / "package.json" if path.is_dir() else path)
    if isinstance(data, dict) and "unifer" in data and "format" not in data:
        meta = data["unifer"]
        if not isinstance(meta, dict) or not isinstance(meta.get("api"), dict):
            raise PackageError("package lacks unifer.api: run --emit-api on the previous source")
        api = meta["api"]
        if any(data.get(field) != api.get(field) for field in ("name", "version")):
            raise PackageError("inconsistent API package name or version")
        data = api
    validate(data)
    return data


def _extra(current, allowed):
    return sorted(t for t in current if not covered(t, allowed))


def _type_changes(path, before, after, *, parameter):
    if before == after:
        return
    if ir_types.is_result(before) and ir_types.is_result(after):
        for label, part in (("Ok", ir_types.primary), ("Err", ir_types.error_type)):
            yield from _type_changes(path + "." + label, part(before), part(after), parameter=parameter)
        return
    if failures.valid(before) and failures.valid(after):
        old, new = failures.members(before), failures.members(after)
        for added, names in ((True, _extra(new, old)), (False, _extra(old, new))):
            for name in names:
                yield ("failure-added" if added else "failure-removed", path, name, added != parameter)
    else:
        # A parameter may accept more values. A result may produce fewer.
        safe = (before, after) == (("nat", "int") if parameter else ("int", "nat"))
        yield ("type-changed", path, f"{before} -> {after}", not safe)


def _changes(old, new):
    if old is None:
        yield ("export-added", "export", "", False)
        return
    if new is None:
        yield ("export-removed", "export", "", True)
        return
    if old["async"] != new["async"]:
        yield ("async-changed", "return", "sync -> Promise" if new["async"] else "Promise -> sync", True)
    a, b = old["parameters"], new["parameters"]
    if len(a) != len(b):
        yield ("arity-changed", "parameters", f"{len(a)} -> {len(b)}", True)
    for i, (before, after) in enumerate(zip(a, b), 1):
        yield from _type_changes(f"parameter[{i}]", before, after, parameter=True)
    yield from _type_changes("return", old["returns"], new["returns"], parameter=False)
    for name in _extra(new["effects"], old["effects"]):
        yield ("effect-added", "effects", name, True)
    for name in _extra(old["effects"], new["effects"]):
        yield ("effect-removed", "effects", name, False)


def compare(previous, current):
    if previous["name"] != current["name"]:
        raise PackageError(f"API package mismatch: {previous['name']} vs {current['name']}")
    old, new = previous["exports"], current["exports"]
    changes = [
        dict(export=key, kind=kind, path=path, detail=detail, breaking=breaking)
        for key in sorted(old.keys() | new.keys())
        for kind, path, detail, breaking in _changes(old.get(key), new.get(key))
    ]
    return {"name": current["name"], "from": previous["version"], "to": current["version"],
            "compatible": not any(c["breaking"] for c in changes), "changes": changes}


def describe(report, vm):
    yield f"{report['name']} {report['from']} -> {report['to']}"
    for change in report["changes"]:
        key, kind = change["export"], change["kind"]
        status = "BREAKING" if change["breaking"] else "compatible"
        detail = change["detail"]
        yield f"  {status} {key} {change['path']} {kind} {detail}".rstrip()
        full = vm.project.library_names.get(key)
        if not full or not change["breaking"]:
            continue
        if kind == "effect-added":
            route = dict(vm.effect_reports[full].escaping).get(detail)
            if route:
                for step in route:
                    yield f"    {vm.project.describe(step.offset)}  {step.label}"
                continue
        yield "    " + vm.project.describe(vm.functions[full].offset)
    count = sum(c["breaking"] for c in report["changes"])
    yield f"API {'incompatible' if count else 'compatible'} ({count} breaking changes)"
