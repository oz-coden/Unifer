"""Rules for host bindings, library calls and primitive operations."""
import re
from grammar.parser import Node
from intrinsics import MATH_CALLS, native_methods
import library_ops as lib
import npm_bridge
from type_model import Applied, Nominal, Product, Signature, callable_origins, has_callback
from valueops import FILES


def npm_call(checker, node, key, args, env, partial):
    if not checker.vm.project or not checker.vm.project.allowed(key, node.offset):
        checker.fail(node, "npm call requires an import in this file")
    method = npm_bridge.for_vm(checker.vm).calls[key]
    if method.promise and id(node) not in checker.await_sites:
        checker.fail(node, f"Promise result requires direct await: {method.signature()}")
    params = method.parameters(len(args))
    if params is None or partial or any(k for k, _ in args):
        checker.fail(node, f"expected positional arguments for {method.signature()}")
    if params[0] != "array":
        def concrete(kind):
            if isinstance(kind, npm_bridge.Record):
                return Product(tuple(concrete(t) for _, t in kind.fields),
                               tuple(name for name, _ in kind.fields))
            return Applied("array", "String") if kind == "Array<String>" else kind
        callbacks = []
        for kind, (_, (expr, typ)) in zip(params, args):
            if isinstance(kind, npm_bridge.Callback):
                sig = checker.callback(expr, typ, (kind.argument,), env)
                checker.check_argument(expr, kind.result, sig.output)
                callbacks.append((expr, sig))
            else:
                checker.require(expr, concrete(kind), typ)
        if callbacks:
            checker.callbacks[id(node)] = callbacks
        result = concrete(method.result)
        return Applied("NpmPromise", result) if method.promise else result
    item = None
    for kind, (_, (expr, typ)) in zip(params, args):
        if kind == "index?":
            checker.require(expr, "int", typ)
            continue
        if (not isinstance(typ, Applied) or typ.name != "array" or
                (typ.item not in ("int", "String", "bool") and typ.item not in checker.generic)):
            checker.fail(expr, f"{key} requires Array<int>, Array<String> or Array<bool>")
        if item is not None and item != typ.item:
            checker.fail(expr, f"{key} requires arrays of the same element type")
        item = typ.item
    if method.result == "option":
        return Nominal("Option", (item,))
    return Applied("array", item)


def library_call(checker, node, key, args, env, receiver):
    """NotImplemented delegates resolution to user methods and overloads."""
    if key in FILES and receiver is None:
        checker.native_call(node, key, args, ("String",) if key == "readText" else ("String", "String"))
        return Nominal("Result", ("String" if key == "readText" else "int", "String"))
    if receiver is None and key in lib.FUNCTIONS and key not in checker.vm.functions:
        if key in ("generate", "unfold", "memoize"):
            return checker.deferred_call(node, key, args, env, None)
        return checker.standard_call(node, key, args)
    if isinstance(receiver, Applied) and receiver.name in ("Stream", "Sequence"):
        if key in ("map", "filter", "flatMap", "takeWhile"):
            return checker.deferred_call(node, key, args, env, receiver)
        if receiver.name == "Stream" and key == "toArray":
            checker.fail(node, "use take(n) before collecting an unbounded Stream")
        if key in ("take", "drop") and not (len(args) == 1 and args[0][1][0]
                and "".join(args[0][1][0].words()).isdigit()):
            checker.domain_checks.add(id(node))
        if key in ("first", "toArray"):
            checker.lazy_forces.add(id(node))
    if isinstance(receiver, Nominal) and receiver.name in ("Option", "Result") and key in lib.CASE_CALLS:
        return checker.case_method(node, key, receiver, args, env)
    if receiver == "Random" and key in lib.RANDOM:
        return checker.random_call(node, key, args, True)
    if isinstance(receiver, Applied) and receiver.name == "array":
        if key == "zip":
            other = args[0][1][1] if args else None
            if (not isinstance(other, Applied) or other.name != "array" or
                    other.item is None or receiver.item is None):
                checker.fail(node, "zip requires two typed arrays")
            checker.native_call(node, key, args, (other,))
            n = None if None in (receiver.length, other.length) else min(receiver.length, other.length)
            return Applied("array", Product((receiver.item, other.item)), n)
        if key in ("chunked", "windowed") and receiver.item is not None:
            count = 2 if key == "windowed" and len(args) == 2 else 1
            checker.native_call(node, key, args, ("int",) * count)
            checker.domain_checks.add(id(node))
            return Applied("array", Applied("array", receiver.item))
    method = native_methods(receiver).get(key)
    if method:
        checker.native_call(node, key, args, method[0])
        if isinstance(receiver, Applied) and receiver.name == "range":
            if key == "step":
                raw = "".join(args[0][1][0].words())
                if not raw.isdigit() or not raw.strip("0"):
                    checker.domain_checks.add(id(node))
            if key == "toArray":
                checker.overflow_checks.add(id(node))
            return method[1]
        if key in ("sum", "product"):
            return checker.aggregate_type(node, method[1])
        if isinstance(receiver, Applied) and key in ("updated", "updatedAll", "append", "prepend", "concat"):
            if receiver.item is None:
                checker.fail(node, f"{key} needs a known array element type")
            result = method[1]
            incoming = args[-1][1][1]
            if key == "concat":
                if isinstance(incoming, Applied) and receiver.length is not None and incoming.length is not None:
                    result = Applied("array", receiver.item, receiver.length + incoming.length)
            else:
                incoming = Applied("array", incoming)
            return callable_origins(result, incoming, merge=True) if has_callback(receiver) else result
        if key in ("put", "add") and has_callback(receiver):
            incoming = Nominal(receiver.name, tuple(pair[1] for _, pair in args))
            return callable_origins(receiver, incoming, merge=True)
        if key == "union" and has_callback(receiver):
            return callable_origins(receiver, args[0][1][1], merge=True)
        return method[1]
    return NotImplemented


def primitive_call(checker, node, key, args, partial):
    if key == "fetchText":
        if len(args) != 1 or args[0][0] not in (None, "url"):
            checker.fail(node, "fetchText requires a String URL")
        checker.require(node, "String", args[0][1][1])
        return Applied("Task", "String") if not partial else None
    if key in MATH_CALLS and key not in checker.vm.functions:
        count = 3 if key == "approxEqual" else 1
        if (len(args) != count or partial or any(k for k, _ in args[:2])
                or (count == 3 and args[2][0] not in (None, "tolerance"))):
            checker.fail(node, f"{key} expects {count} numeric arguments")
        for _, (expr, got) in args:
            checker.numeric(expr, got)
        if key in ("sqrt", "approxEqual"):
            check = args[-1][1][0]
            if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:r|f|f32|f64)?", "".join(check.words())):
                checker.domain_checks.add(id(node))
        elif key in ("f32", "f64") and args[0][1][1] != key:
            checker.overflow_checks.add(id(node))
        return {"sqrt": "real", "approxEqual": "bool"}.get(key, key)
    if key in ("min", "max"):
        if not args:
            checker.fail(node, f"{key} requires arguments")
        if len(args) == 1:
            item = checker.element(node, args[0][1][1])
            if item != "String":
                checker.numeric(node, item)
            return item
        result = args[0][1][1]
        for _, (expr, typ) in args:
            if expr:
                if typ != "String":
                    checker.numeric(expr, typ)
                result = checker.join(node, result, typ)
        return None if partial else result
    if key in ("println", "abs", "int"):
        if len(args) != 1:
            checker.fail(node, f"{key} requires one argument")
        typ = args[0][1][1]
        result = checker.builtin_result(node, key, typ)
        if partial:
            return Signature((None,), result, Node("builtin", [key], node.offset))
        if key == "int" and checker.int_source(typ) == "String":
            checker.domain_checks.add(id(node))
        return result
    return NotImplemented
