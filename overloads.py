"""Static selection of overloads. Effects and return types do not break ties."""
from collections import defaultdict

from objects import Unsupported
from typecheck import StaticError, base, signature, substitute, typename


def inputs(fn):
    if fn.kind == "classDecl":
        primary = fn.get("primary")
        return [p.get("parameter") for p in primary.all("fieldParam")] if primary else []
    return fn.get("parameters").all("parameter")


def input_types(fn):
    return tuple(typename(p.get("type")) for p in inputs(fn))


def normalize(fn, method=False):
    if fn.kind == "operatorDecl":
        fn.kind = "function"
        fn.parts[1:3] = ["operator " + fn.parts[2]]
    if not fn.parts[1].startswith("operator "):
        return
    params = inputs(fn)
    if (len(params) != (1 if method else 2) or not fn.get("type")
            or any(p.get("expr") for p in params)):
        raise StaticError("binary operator requires two operands and a return value")


def shape(fn):
    tp = fn.get("typeParams") if fn.kind == "function" else None
    keys = tp.parts[1:-1:2] if tp else ()
    mapping = {k: f"#{i}" for i, k in enumerate(keys)}
    return tuple(substitute(t, mapping) for t in input_types(fn))


def groups(functions, classes):
    table = defaultdict(list)
    seen = set()
    for fn in functions:
        name = fn.parts[1]
        sig = signature(fn)
        if name.startswith("operator ") and not any(base(t) in classes for t in sig.inputs):
            raise StaticError("an operator requires a class operand")
        key = name, shape(fn)
        if key in seen or name == "main" and table[name]:
            raise StaticError(f"duplicate signature for {name}")
        seen.add(key)
        table[name].append(fn)
    return dict(table)


def label(fn):
    name = fn.parts[0] if fn.kind == "constructor" else fn.parts[1]
    return name + "(" + ", ".join(map(str, input_types(fn))) + ")"


def rank(checker, fn, args, explicit, outer):
    params = inputs(fn)
    keys = [p.parts[1] for p in params]
    tp = fn.get("typeParams")
    variables = tuple(tp.parts[1:-1:2]) if tp else ()
    if fn.kind == "constructor":
        variables = checker.variables[fn.parts[0]]
    if explicit and len(explicit) != len(variables):
        return None
    try:
        given = checker.vm.bind_args(label(fn), keys, args)
    except Unsupported:
        return None
    if any(k not in given and not p.get("expr") for k, p in zip(keys, params)):
        return None
    mapping = dict(outer)
    mapping.update(zip(variables, explicit))
    types = dict(zip(keys, input_types(fn)))
    for k, (_, actual) in given.items():
        checker.solve(fn, types[k], actual, variables, mapping)
    if set(variables) - mapping.keys():
        return None
    try:
        if fn.kind != "classDecl":
            checker.check_bounds(fn, fn, mapping)
    except StaticError:
        return None
    costs, fixed = [], []
    for k, (expr, actual) in given.items():
        if expr is None:
            continue
        expected = substitute(types[k], mapping)
        if not checker.fits(expected, actual):
            return None
        costs.append(int(expected != actual))
        fixed.append(expected)
    return tuple(costs), len(params) - len(args), tuple(fixed)


def choose(checker, node, name, candidates, args, explicit=(), outer=None):
    matches = []
    for fn in candidates:
        bindings = outer(fn) if callable(outer) else outer
        score = rank(checker, fn, args, explicit, bindings or {})
        if score is not None:
            matches.append((fn, score))
    if not matches:
        checker.fail(node, f"no matching overload for {name}")
    if any(expr is None for _, (expr, _) in args):
        if len({score[2] for _, score in matches}) > 1:
            checker.fail(node, f"ambiguous fixed arguments for {name}")
        if len(matches) > 1:
            return None

    def better(a, b):
        if a[0] == b[0]:
            return a[1] < b[1]
        return all(x <= y for x, y in zip(a[0], b[0]))

    best = [fn for fn, score in matches if not any(better(other, score) for _, other in matches)]
    if len(best) != 1:
        checker.fail(node, f"ambiguous overload for {name}: " + ", ".join(map(label, best)))
    return best[0]
