"""Unifer numeric representations. Decimal contexts belong to the interpreter."""
from decimal import Context, Decimal, DecimalException, MAX_EMAX, MIN_EMIN, ROUND_HALF_EVEN, localcontext
from fractions import Fraction
from functools import lru_cache
import math
import unicodedata

from diagnostics import Fault

EXACT = {"nat", "int", "rat"}
APPROX = ("real", "f64", "f32")
NUMERIC = EXACT.union(APPROX)
CONVERSIONS = ("rat", *APPROX)
DEFAULT_PRECISION = 34


class Float32(float):
    """Binary32 value, widened exactly for storage in a Python float."""


KINDS = {int: "int", Fraction: "rat", Decimal: "real", float: "f64", Float32: "f32"}


def context(precision):
    if not 1 <= precision <= 10000:
        raise ValueError("precision must be between 1 and 10000")
    return Context(prec=precision, rounding=ROUND_HALF_EVEN, Emin=MIN_EMIN, Emax=MAX_EMAX)


def literal_type(text):
    for suffix, typ in (("f32", "f32"), ("f64", "f64"), ("r", "rat"), ("f", "real")):
        if text.endswith(suffix):
            return typ
    return "real" if "." in text else "int"


def result_type(a, b, op=None):
    for kind in APPROX:
        if kind in (a, b):
            return kind
    if op in ("/", "**") or "rat" in (a, b):
        return "rat"
    return "int"


def binary32(value):
    # Round exact input directly to 24 significant bits, including subnormals.
    x = Fraction(value)
    if not x:
        return Float32(0)
    n, d = abs(x.numerator), x.denominator
    e = n.bit_length() - d.bit_length()
    if (n < d << e if e >= 0 else n << -e < d):
        e -= 1
    if e > 127:
        raise Fault("Overflow")
    shift = max(e - 23, -149)
    units = round(Fraction(n, d << shift) if shift >= 0 else Fraction(n << -shift, d))
    if shift == 104 and units == 1 << 24:
        raise Fault("Overflow")
    return Float32(math.ldexp(-units if x < 0 else units, shift))


def convert(value, kind, ctx):
    if KINDS.get(type(value)) == kind or kind not in CONVERSIONS:
        return value
    try:
        if kind == "rat":
            return Fraction(value)
        if kind == "real":
            if isinstance(value, Fraction):
                return ctx.divide(Decimal(value.numerator), Decimal(value.denominator))
            return ctx.create_decimal(Decimal(value))
        if kind == "f32":
            return binary32(value)
        x = float(value)
        if math.isfinite(x):
            return x
    except (OverflowError, DecimalException):
        pass
    raise Fault("Overflow")


def integer_text(n):
    """Render exact integers without changing the host's digit limit."""
    return str(n) if n.bit_length() < 2048 else format(Decimal(n), "f")


@lru_cache(maxsize=1)
def decimal_zeros():
    """Unicode decimal digits form contiguous runs of ten, starting at zero."""
    return tuple(cp for cp in range(0x110000) if unicodedata.decimal(chr(cp), None) == 0)


def read_integer(text):
    # Preserve int()'s grammar. Decimal must never receive exponent notation
    # from a string cast, since that could expand a short input arbitrarily.
    raw = text.strip()
    if len(raw) < 640:
        return int(raw)
    digits = raw[1:] if raw.startswith(("+", "-")) else raw
    if not digits.isdecimal():
        if not all(part.isdecimal() for part in digits.split("_")):
            raise ValueError("invalid integer")
        raw = raw.replace("_", "")
    return int(Decimal(raw))


def read_rational(text):
    """Read an already syntax-checked literal or library argument."""
    if len(text) < 640:
        return Fraction(text)
    if "/" in text:
        a, b = text.split("/")
        return Fraction(read_integer(a), read_integer(b))
    return Fraction(Decimal(text))


def literal(text, ctx):
    kind = literal_type(text)
    if kind == "int":
        return read_integer(text)
    raw = text[:-3] if kind in ("f32", "f64") else text.rstrip("rf")
    if kind == "rat":
        return read_rational(raw)
    if kind == "real":
        return ctx.create_decimal(raw)
    return convert(read_rational(raw), kind, ctx)


def approximate_op(op, a, b, kind, ctx):
    try:
        if kind == "real":
            a = convert(a, kind, ctx)
            b = Decimal(b) if op == "**" else convert(b, kind, ctx)
            return {"+": ctx.add, "-": ctx.subtract, "*": ctx.multiply,
                    "/": ctx.divide, "**": ctx.power}[op](a, b)
        a = convert(a, kind, ctx)
        if op == "**":
            value = float(a) ** b
            if not math.isfinite(value):
                raise Fault("Overflow")
            return convert(value, kind, ctx)
        # Round the exact result of one operation once to the requested width.
        a, b = Fraction(a), Fraction(convert(b, kind, ctx))
        value = {"+": Fraction.__add__, "-": Fraction.__sub__, "*": Fraction.__mul__,
                 "/": Fraction.__truediv__}[op](a, b)
        return convert(value, kind, ctx)
    except ZeroDivisionError as exc:
        raise Fault("DivisionByZero") from exc
    except (OverflowError, DecimalException) as exc:
        raise Fault("Overflow") from exc


@lru_cache(maxsize=16)
def pi(precision):
    # Gauss-Legendre iteration roughly doubles the number of correct digits per step.
    with localcontext(context(precision)) as work:
        work.prec += 12
        a, b, t, factor = Decimal(1), Decimal("0.5").sqrt(), Decimal("0.25"), 1
        for _ in range(work.prec.bit_length() + 1):
            mid = (a + b) / 2
            t -= factor * (a - mid) ** 2
            a, b, factor = mid, (a * b).sqrt(), factor * 2
        result = (a + b) ** 2 / (4 * t)
        work.prec = precision
        return +result


def sqrt(value, ctx):
    if value < 0:
        raise Fault("DomainError")
    with localcontext(ctx) as work:
        work.prec += 12
        x = value if isinstance(value, Decimal) else convert(value, "real", work)
        return ctx.sqrt(x)
