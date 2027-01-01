"""Value identity, display and primitive expressions for both evaluators."""
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
import operator
import re

from diagnostics import Fault, Unsupported
from failure_types import FailurePattern
from grammar.parser import Node
import lazy_ops
import numeric
from objects import Instance, Method
from taskhost import Task
from valueops import Case, Collection, Distinct, TupleValue, underlying


def checked_arm(vm, arm):
    pattern = arm.get("pattern")
    slots = tuple(vm.checked.failure_patterns.get(id(x), x.parts[0])
                  for x in pattern.all("pattern"))
    return pattern.parts[0], slots, arm.get("conditional"), arm.get("expr")


def select_arm(vm, subject, arms, env, offset):
    vm.offset = offset
    if not isinstance(subject, Case):
        raise Unsupported("match currently requires an enum value")
    for tag, slots, guard, body in arms:
        if tag not in ("_", subject.tag):
            continue
        if slots and isinstance(slots[0], FailurePattern):
            if not slots[0].matches(subject.fields[0]):
                continue
            slots = ()
        local = env.copy()
        local.update((key, field) for key, field in zip(slots, subject.fields) if key != "_")
        if guard is None or boolean(vm.expr(guard, local)):
            return vm.expr(body, local)
    raise Unsupported("no matching case")


class TailCall(Exception):
    """Restart the current direct call after all arguments have been evaluated."""


class Returned(Exception):
    pass


@dataclass
class Function:
    name: str
    fixed: tuple = ()
    target: Node | None = None


@dataclass(frozen=True, slots=True)
class BoundCall:
    kind: str
    receiver: object
    member: Node


@dataclass
class LocalFunction:
    function: Node
    env: dict
    fixed: tuple = ()


@dataclass
class Closure:
    params: list[tuple[str, object]]
    body: Node
    env: dict


@dataclass(frozen=True)
class Composition:
    first: object
    second: object


def spread(value):
    if isinstance(value, TupleValue):
        return value.items
    if isinstance(value, list):
        return value
    raise Unsupported("spread requires an array or tuple")


HOLE = object()


def display(x):
    x = underlying(x)
    if isinstance(x, Collection):
        def show(v):
            return repr(v) if isinstance(v, str) else display(v)
        elements = (show(k) if x.kind == "Set" else show(k) + ": " + show(v) for k,v in x.pairs)
        return x.kind + "{" + ", ".join(elements) + "}"
    if isinstance(x, bool):
        return str(x).lower()
    if isinstance(x, Case):
        return x.tag if not x.fields else x.tag + "(" + ", ".join(map(display, x.fields)) + ")"
    if isinstance(x, TupleValue):
        return "(" + ", ".join(map(display, x.items)) + ")"
    if isinstance(x, Instance):
        return f"<{x.kind}>"
    if isinstance(x, Task):
        return "<Task>" if x.future is None else "<Running>"
    if isinstance(x, Function):
        return f"<function {x.name}>"
    if isinstance(x, (Closure, Composition, Method, LocalFunction, lazy_ops.Memo)):
        return "<function>"
    if isinstance(x, list):
        return "[" + ", ".join(repr(v) if isinstance(v, str) else display(v) for v in x) + "]"
    if type(x) is int:
        return numeric.integer_text(x)
    if isinstance(x, float) and x == 0:
        return "0.0"
    if isinstance(x, Decimal):
        if x.is_zero():
            return "0"
        # Do not normalize using the host process's ambient precision.
        text = str(x)
        return text.rstrip("0").rstrip(".") if "." in text and "E" not in text else text
    if isinstance(x, Fraction):
        # Render only terminating expansions as decimals, without a float round-trip.
        d = x.denominator
        for base in (2, 5):
            while d % base == 0:
                d //= base
        if d == 1 and x.denominator > 1:
            whole, remainder = divmod(abs(x.numerator), x.denominator)
            digits = []
            while remainder:
                digit, remainder = divmod(remainder * 10, x.denominator)
                digits.append(str(digit))
            return ("-" if x < 0 else "") + numeric.integer_text(whole) + "." + "".join(digits)
        numerator = numeric.integer_text(x.numerator)
        return numerator if x.denominator == 1 else numerator + "/" + numeric.integer_text(x.denominator)
    return str(x)


def unescape(s):
    return re.sub(r'\\(.)', lambda m: {"n": "\n", "r": "\r", "t": "\t"}.get(m[1], m[1]), s)


def format_string(template, *values):
    def replace(m):
        if m[0] in ("{{", "}}"):
            return m[0][0]
        index = numeric.read_integer(m[1]) if m[1] else len(values)
        if index >= len(values):
            raise Fault("FormatError")
        return display(values[index])
    return re.sub(r'{{|}}|{([0-9]+)}|[{}]', replace, template)


def boolean(x):
    if type(x) is not bool:
        raise Unsupported("expected bool")
    return x


def equal(a, b, strict=False):
    if isinstance(a, Distinct) or isinstance(b, Distinct):
        if not strict:
            return equal(underlying(a), underlying(b))
        return (isinstance(a, Distinct) and isinstance(b, Distinct)
                and a.name == b.name and equal(a.value, b.value, True))
    # Python bool is an int subclass. Keep it distinct at every nesting level.
    if type(a) is not type(b):
        return not strict and type(a) in numeric.KINDS and type(b) in numeric.KINDS and a == b
    if isinstance(a, Collection):
        return a.same(b, equal, strict)
    if isinstance(a, TupleValue):
        return a.labels == b.labels and equal(a.items, b.items, strict)
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(equal(x, y, strict) for x, y in zip(a, b))
    if isinstance(a, Instance):
        return a.kind == b.kind and all(equal(v, b.fields[k], strict) for k, v in a.fields.items())
    if isinstance(a, Case):
        return a.enum == b.enum and a.tag == b.tag and equal(a.fields, b.fields, strict)
    if isinstance(a, Fault):
        return a.args == b.args
    return a == b


def literal(x, context):
    if x in ("true", "false"):
        return x == "true"
    if x.startswith('"'):
        return unescape(x[1:-1])
    if x[0].isdigit():
        return numeric.literal(x, context)
    raise Unsupported(x)


def unary(op, x):
    if op == "!":
        return not boolean(x)
    if op in ("-", "+"):
        if type(x) is bool:
            raise Unsupported("bool cannot be used as a number")
        if isinstance(x, Decimal):
            return x.copy_negate() if op == "-" else x
        return type(x)(-x) if op == "-" else x
    raise Unsupported(op)


def binary(op, a, b, ctx=None):
    if op == ">>" and isinstance(a, (Closure, Function, Method, Composition, LocalFunction, lazy_ops.Memo)):
        if not isinstance(b, (Closure, Function, Method, Composition, LocalFunction, lazy_ops.Memo)):
            raise Unsupported("composition requires two functions")
        return Composition(a, b)
    if op in (">>", "<<"):
        if type(a) is not int or type(b) is not int:
            raise Unsupported("integer shift requires integers")
        if b < 0:
            raise Fault("DomainError")
        return a >> b if op == ">>" else a << b
    if op == "in":
        if isinstance(b, Collection):
            return b.contains(a, equal)
        if isinstance(b, list):
            return any(equal(a, item) for item in b)
        if (isinstance(b, range) and type(a) is int) or (isinstance(b, str) and isinstance(a, str)):
            return a in b
        raise Unsupported("invalid membership operands")
    if type(a) is bool or type(b) is bool:
        if op not in ("==", "!=", "===", "!==") or type(a) != type(b):
            raise Unsupported("bool cannot be used as a number")
    if op in ("+", "-", "*", "/", "**") and type(a) in numeric.KINDS and type(b) in numeric.KINDS:
        kind = numeric.result_type(numeric.KINDS[type(a)], numeric.KINDS[type(b)], op)
        if op == "**":
            if b != int(b):
                raise Fault("DomainError")
            b = int(b)
            if b == 0:
                return numeric.convert(1, kind, ctx or numeric.context(numeric.DEFAULT_PRECISION))
        if (op == "/" and b == 0) or (op == "**" and a == 0 and b < 0):
            raise Fault("DivisionByZero")
        if kind in numeric.APPROX:
            return numeric.approximate_op(op, a, b, kind, ctx or numeric.context(numeric.DEFAULT_PRECISION))
    if op in ("//", "%") and b == 0:
        raise Fault("DivisionByZero")
    if op == "/":
        return Fraction(a, b)
    if op == "**":
        return Fraction(a) ** b
    if op == "%":
        return a % abs(b)
    if op == "//":
        return (a - a % abs(b)) // b
    if op == "..":
        return range(a, b + 1)
    if op in ("==", "!=", "===", "!=="):
        return equal(a, b, len(op) == 3) == op.startswith("=")
    ops = {"+": operator.add, "-": operator.sub, "*": operator.mul,
           "<": operator.lt,
           "<=": operator.le, ">": operator.gt, ">=": operator.ge}
    if op not in ops:
        raise Unsupported(op)
    return ops[op](a, b)
