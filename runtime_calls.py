"""Host-backed and standard calls, separate from user-defined dispatch."""
from decimal import Decimal
from fractions import Fraction
from diagnostics import Fault, Unsupported
from intrinsics import ARRAY_OPS, MATH_CALLS
import lazy_ops
import library_ops as lib
import numeric
from objects import Instance
from runtime_values import Function, display, equal, format_string
import standard_values as std
from taskhost import Task
from valueops import (FILES, Case, Collection, TupleValue, array_call, range_call,
                      text_call, underlying)


def bound_call(vm, fn, args, site, transfer):
    key = fn.member.parts[0]
    receiver = fn.receiver
    if fn.kind == "extension":
        return vm.call(Function(key), [(None, receiver)] + args, site, transfer=transfer)
    if fn.kind == "orElse":
        if len(args) != 1:
            raise Unsupported("orElse requires one argument")
        return receiver.fields[0] if receiver.tag in ("Some", "Ok") else args[0][1]
    vm.offset = fn.member.offset
    values = [v for _, v in args]
    if key == "toString":
        return display(receiver)
    if key == "lazy" and isinstance(receiver, (list, range)):
        return lazy_ops.Pipeline(receiver, item=vm.checked.lazy_items.get(id(site)))
    if isinstance(receiver, lazy_ops.Pipeline):
        return receiver.invoke(vm, key, values, vm.checked.lazy_items.get(id(site)))
    if isinstance(receiver, Case):
        return lib.case_call(vm, receiver, key, values)
    if isinstance(receiver, std.VALUES):
        return std.invoke(vm, receiver, key, values, Case)
    if isinstance(receiver, str) and (key in std.TEXT or key == "findAll"):
        if vm.constant and key in std.REGEX:
            raise Unsupported("regular expressions require a runtime call")
        return std.text(receiver, key, values)
    if isinstance(receiver, lib.Json):
        return lib.json_call(receiver, key, values)
    if isinstance(receiver, lib.Generator) or receiver == Function("Random"):
        if vm.constant and not isinstance(receiver, lib.Generator):
            raise Unsupported("ambient random operation in const")
        return lib.draw(receiver, key, values)
    if isinstance(receiver, str) and key in ("toIntOrNone", "toRatOrNone"):
        return lib.parse_number(receiver, key == "toRatOrNone")
    if isinstance(receiver, Collection):
        if transfer:
            owner = transfer.incoming[1] if transfer.owns(receiver) else object()
            result = receiver.invoke(key, values, equal, Case, TupleValue, owner=owner)
            return transfer.publish(result, owner)
        return receiver.invoke(key, values, equal, Case, TupleValue)
    if isinstance(receiver, range):
        return range_call(receiver, key, values)
    if isinstance(receiver, list) and key != "join":
        if key in ("zip", "unzip", "chunked", "windowed", "first", "last", "get"):
            return lib.sequence(receiver, key, values)
        if key == "average":
            return lib.math_call(key, [receiver], vm.context)
        if key in ("sum", "product"):
            return vm.aggregate(key, receiver, site)
        return array_call(receiver, key, values, equal)
    return text_call(receiver, key, values)


def builtin_call(vm, name, args, values, site, transfer):
    if name in lib.FUNCTIONS and name not in vm.functions:
        if name in ("generate", "unfold"):
            return lazy_ops.Pipeline(values[0], name, values[1], item=vm.checked.lazy_items.get(id(site)))
        if name == "memoize":
            return lazy_ops.Memo(*values)
        if name == "utcNow":
            if vm.constant or vm.checked.native.get(id(site)) != name:
                raise Unsupported("clock operations require a direct runtime call")
            return std.utc_now()
        if name in ("assert", "assertEqual"):
            if not (values[0] if name == "assert" else equal(*values)):
                raise Fault("AssertionError")
            return None
        if name in lib.CONSOLE:
            if vm.constant or vm.checked.native.get(id(site)) != name:
                raise Unsupported("console operations require a direct runtime call")
            return lib.console(name, values, display)
        if name in lib.MATH:
            return lib.math_call(name, values, vm.context)
        if name == "parseJson":
            return lib.parse_json(values[0])
        if name == "toJson":
            return lib.to_json(values[0])
        if name == "toString":
            return display(values[0])
        return lib.parse_number(values[0], name == "toRatOrNone")
    if name in FILES:
        if vm.constant or vm.checked.native.get(id(site)) != name:
            raise Unsupported("file operations require a direct runtime call")
        return vm.text_files.invoke(name, values, Case)
    if name == "fetchText":
        if len(values) != 1 or not isinstance(values[0], str):
            raise Unsupported("fetchText requires a String URL")
        return Task(values[0])
    if name == "println":
        if vm.constant:
            raise Unsupported("output in const")
        print(display(*values))
        return None
    if name in MATH_CALLS and name not in vm.functions:
        if name == "sqrt":
            return numeric.sqrt(values[0], vm.context)
        if name == "approxEqual":
            x, y, tolerance = map(Fraction, values)
            if tolerance < 0:
                raise Fault("DomainError")
            return abs(x - y) <= tolerance
        return numeric.convert(values[0], name, vm.context)
    builtins = {"String.format": format_string, "abs": abs, "int": int, "min": min, "max": max}
    if name in builtins:
        if name == "int":
            values[0] = underlying(values[0])
        if name != "String.format" and any(type(v) is bool for v in values):
            raise Unsupported("bool cannot be used as a number")
        if name in ("min", "max") and len(values) == 1:
            seq = values[0]
            if not seq:
                raise Fault("IndexOutOfBounds")
            if isinstance(seq, list) and any(type(v) is bool for v in seq):
                raise Unsupported("bool cannot be used as a number")
        if name == "abs" and isinstance(values[0], Decimal):
            return values[0].copy_abs()
        if name == "int" and isinstance(values[0], str):
            try:
                return numeric.read_integer(values[0])
            except ValueError as exc:
                raise Fault("DomainError") from exc
        return builtins[name](*values)
    if name in ARRAY_OPS and name not in vm.functions:
        if values and isinstance(values[0], Instance):
            return vm.call(vm.objects.member(values[0], name, None), args[1:], site)
        return vm.array_call(name, values, transfer, site)
    if name not in vm.functions:
        raise Unsupported("unknown function " + name)
    return vm.invoke(vm.functions[name], args, vm.globals.copy(), transfer=transfer)
