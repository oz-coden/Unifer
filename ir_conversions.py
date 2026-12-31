"""Emit checked value conversions at assignments, joins and call boundaries."""
import ir_types
from type_model import typename


def convert(lower, source, target_type):
    if lower.types[source] == target_type:
        return source
    dest = lower.reg(target_type)
    move(lower, dest, source)
    return dest


def integer_cast(lower, dest, source):
    """Keep explicit truncation and fallible parsing out of implicit conversions."""
    typ = lower.types[source]
    if typ == "int":
        op = "copy"
    elif typ in ir_types.NUMBERS:
        op = "truncateNumber"
    elif typ == "String":
        op = "intText"
    else:
        lower.reject(f"unsupported conversion from {typ} to int")
    lower.code.append([op, dest, source])


def move(lower, dest, source):
    before, after = lower.types[source], lower.types[dest]
    if before == after or not lower.typed:
        lower.code.append(["copy", dest, source])
    elif after in ir_types.NUMBERS and before in ("int", *ir_types.NUMBERS):
        lower.code.append(["convertNumber", dest, after, source])
    elif ir_types.product(before) and ir_types.product(after):
        unpacked = []
        for i, typ in enumerate(ir_types.fields(before)):
            item = lower.reg(typ)
            lower.code.append(["field", item, source, i])
            unpacked.append(item)
        pack(lower, dest, unpacked)
    elif ir_types.array(before) and ir_types.array(after):
        if (before, after) in (("Array<int>", "Array<rat>"),
                               ("Array<Array<int>>", "Array<Array<rat>>")):
            lower.code.append(["ratArray" if after == "Array<rat>" else "ratRows", dest, source])
        else:
            child = lower.lambda_scope()
            result = convert(child, child.reg(before[6:-1]), after[6:-1])
            index = lift(lower, child, 1, result)
            lower.code.append(["map", dest, index, source])
    elif ir_types.accepts(after, before) or (before.startswith("@") and after.startswith("@")):
        lower.code.append(["copy", dest, source])
    else:
        lower.reject(f"unsupported conversion from {before} to {after}")


def pack(lower, dest, values):
    typ = lower.types[dest]
    items = ir_types.fields(typ)
    if len(items) != len(values):
        lower.reject("tuple arity")
    args = [convert(lower, reg, t) for reg, t in zip(values, items)]
    labels = ir_types.labels(typ)
    lower.code.append(["namedTuple", dest, labels, *args] if labels else ["tuple", dest, *args])


def lift(lower, child, params, result):
    idx = len(lower.ids) + len(lower.extra)
    child.code.append(["return", result])
    lower.extra.append(dict(name=f"@convert{idx}", params=params, returns=child.types[result],
                            types=child.types, code=child.code))
    return idx


def adapt_callback(lower, index, closed, supplied):
    """Keep the callee intact. Adapt the arguments of each call, after captures."""
    if index < len(lower.ids):
        name = next(n for n, i in lower.ids.items() if i == index)
        fn = lower.vm.functions[name]
        params = [lower.normalize(typename(p.get("type"))) for p in fn.get("parameters").all("parameter")]
        returns = lower.normalize(typename(fn.get("type")))
    else:
        fn = lower.extra[index - len(lower.ids)]
        if fn is None:
            return index, closed  # Recursive references are checked when the table is complete.
        params, returns = fn["types"][:fn["params"]], fn["returns"]
    actual = list(supplied) + [lower.types[r] for r in closed]
    if params == actual:
        return index, closed
    if len(params) != len(actual) or returns == "void":
        lower.reject(f"callback expected {params}, received {actual}")
    child = lower.lambda_scope()
    inputs = [child.reg(t) for t in actual]
    values = [convert(child, r, t) for r, t in zip(inputs, params)]
    result = child.reg(returns)
    child.code.append(["call", result, index, *values])
    return lift(lower, child, len(inputs), result), closed
