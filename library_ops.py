"""Value operations for the standard library. Host I/O is isolated in console()."""
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
import json
import math
import random
import re
import sys

import numeric
from diagnostics import Fault, Unsupported
from valueops import Case, Collection, TupleValue

CONSOLE = ("print", "readInt", "readLine")
MATH = ("gcd", "lcm", "factorial", "floor", "ceil", "round", "average")
FUNCTIONS = ("memoize", "generate", "unfold", "utcNow", "assert", "assertEqual", *CONSOLE, *MATH, "toIntOrNone", "toRatOrNone", "toString", "parseJson", "toJson")
RANDOM = ("nextInt", "choice", "shuffle")
CASE_CALLS = ("map", "flatMap", "filter", "mapError")
INTEGER = re.compile(r"[+-]?[0-9]+")
RATIONAL = re.compile(r"[+-]?[0-9]+(?:[.][0-9]+|/[0-9]+)?")


def option(value):
    return Case("Option", "None", ()) if value is None else Case("Option", "Some", (value,))


def result(value, error=False):
    return Case("Result", "Err" if error else "Ok", (value,))


def parse_number(text, rat=False):
    text = text.strip()
    if not (RATIONAL if rat else INTEGER).fullmatch(text):
        return option(None)
    try:
        return option(numeric.read_rational(text) if rat else numeric.read_integer(text))
    except (ValueError, ZeroDivisionError):
        return option(None)


def console(name, args, display):
    if name == "print":
        print(display(args[0]), end="", flush=True)
        return
    text = sys.stdin.readline()
    if not text:
        return option(None)
    if name == "readInt":
        return parse_number(text)
    return option(text.removesuffix("\n").removesuffix("\r"))


def math_call(name, args, context):
    if name == "average":
        xs = args[0]
        if not xs:
            return option(None)
        kind = "rat"
        for x in xs:
            kind = numeric.result_type(kind, numeric.KINDS[type(x)])
        mean = sum(map(Fraction, xs), Fraction()) / len(xs)
        return option(numeric.convert(mean, kind, context))
    if name == "factorial" and args[0] < 0:
        raise Fault("DomainError")
    if name == "round":
        return round(args[0])
    return getattr(math, name)(*args)


def case_call(vm, value, name, args):
    if name in ("isSome", "isNone", "isOk", "isErr"):
        return name[2:] == value.tag
    if name not in CASE_CALLS:
        raise Unsupported(f"unknown case operation {name}")
    if (value.tag == "Err" if name == "mapError" else value.tag in ("Ok", "Some")):
        output = vm.call(args[0], [(None, value.fields[0])])
        if name == "flatMap":
            return output
        if name == "filter":
            if vm.boolean(output):
                return value
            return option(None) if value.enum == "Option" else result(args[1], True)
        return Case(value.enum, value.tag, (output,))
    return value


def sequence(xs, name, args):
    if name == "get":
        i = args[0]
        return option(xs[i] if -len(xs) <= i < len(xs) else None)
    if name in ("last", "first"):
        return option(xs[-1 if name == "last" else 0] if xs else None)
    if name == "zip":
        return [TupleValue(pair) for pair in zip(xs, args[0])]
    if name == "unzip":
        return TupleValue(tuple([pair.items[i] for pair in xs] for i in (0, 1)))
    if name in ("chunked", "windowed"):
        size = args[0]
        step = size if name == "chunked" else args[1] if len(args) == 2 else 1
        if size <= 0 or step <= 0:
            raise Fault("DomainError")
        stop = len(xs) if name == "chunked" else len(xs) - size + 1
        return [xs[i:i + size] for i in range(0, stop, step)]
    raise Unsupported(f"unknown sequence operation {name}")


MASK = (1 << 64) - 1


@dataclass(frozen=True)
class Generator:
    """Immutable SplitMix64 stream for games and simulations."""
    state: int

    def block(self):
        seed = (self.state + 0x9e3779b97f4a7c15) & MASK
        x = seed
        x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9 & MASK
        x = (x ^ (x >> 27)) * 0x94d049bb133111eb & MASK
        return x ^ (x >> 31), Generator(seed)

    def below(self, n):
        bits = (n - 1).bit_length()
        stream = self
        while True:
            x = 0
            for offset in range(0, bits, 64):
                word, stream = stream.block()
                x |= word << offset
            x &= (1 << bits) - 1
            if x < n:
                return x, stream


def draw(receiver, name, args):
    seeded = isinstance(receiver, Generator)
    stream = receiver if seeded else Generator(random.getrandbits(64))
    if name == "nextInt":
        low, high = args
        if high < low:
            raise Fault("DomainError")
        offset, stream = stream.below(high - low + 1)
        value = low + offset
    elif name == "choice":
        xs = args[0]
        if xs:
            index, stream = stream.below(len(xs))
            value = option(xs[index])
        else:
            value = option(None)
    elif name == "shuffle":
        value = args[0].copy()
        for i in range(len(value) - 1, 0, -1):
            j, stream = stream.below(i + 1)
            value[i], value[j] = value[j], value[i]
    else:
        raise Unsupported(f"unknown random operation {name}")
    return TupleValue((value, stream)) if seeded else value


def json_key(x):
    if isinstance(x, list):
        return (list, tuple(map(json_key, x)))
    if isinstance(x, dict):
        return (dict, frozenset((k, json_key(v)) for k, v in x.items()))
    # JSON numbers share a domain, but booleans are never numeric.
    return (int if type(x) is Decimal else type(x), x)


@dataclass(frozen=True, eq=False)
class Json:
    """Validated JSON with no public mutation operations."""
    value: object

    def __str__(self):
        return encode(self.value)

    def __hash__(self):
        return hash(json_key(self.value))

    def __eq__(self, other):
        return isinstance(other, Json) and json_key(self.value) == json_key(other.value)


def object_pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate JSON key")
        out[k] = v
    return out


def invalid_number(token):
    raise ValueError("invalid JSON number")


def parse_json(text):
    try:
        value = json.loads(text, object_pairs_hook=object_pairs, parse_float=Decimal, parse_int=numeric.read_integer,
                           parse_constant=invalid_number)
        encode(value)  # Reject unpaired surrogates in keys and values.
        return result(Json(value))
    except (ValueError, ArithmeticError, RecursionError):
        return result("InvalidJson", True)


def encode(x):
    if isinstance(x, Json):
        return encode(x.value)
    if isinstance(x, Collection):
        if x.kind != "Map":
            raise ValueError("ExpectedStringMap")
        x = dict(x.pairs)
    if isinstance(x, dict):
        if not all(isinstance(k, str) for k in x):
            raise ValueError("ExpectedStringMap")
        return "{" + ",".join(encode(k) + ":" + encode(v) for k, v in x.items()) + "}"
    if isinstance(x, list):
        return "[" + ",".join(map(encode, x)) + "]"
    if type(x) is int:
        return numeric.integer_text(x)
    if isinstance(x, Decimal) and x.is_finite():
        return str(x)
    if isinstance(x, Fraction):
        # Emit only terminating decimals. Never round an exact rational via float.
        den = x.denominator
        for p in (2, 5):
            while den % p == 0:
                den //= p
        if den != 1:
            raise ValueError("NonTerminatingDecimal")
        whole, rem = divmod(abs(x.numerator), x.denominator)
        digits = []
        while rem:
            digit, rem = divmod(10 * rem, x.denominator)
            digits.append(str(digit))
        return ("-" if x < 0 else "") + numeric.integer_text(whole) + ("." + "".join(digits) if digits else "")
    if isinstance(x, str):
        x.encode("utf-8")
    return json.dumps(x, ensure_ascii=False, allow_nan=False)


def to_json(x):
    try:
        return result(encode(x))
    except (ValueError, TypeError, RecursionError, ArithmeticError) as e:
        return result(str(e) if str(e) in ("NonTerminatingDecimal", "ExpectedStringMap") else "InvalidJsonValue", True)


def json_call(value, name, args):
    x = value.value
    if name == "isNull":
        return x is None
    if name == "get":
        return option(Json(x[args[0]]) if isinstance(x, dict) and args[0] in x else None)
    if name == "at":
        i = args[0]
        return option(Json(x[i]) if isinstance(x, list) and -len(x) <= i < len(x) else None)
    if name == "asArray":
        return option(list(map(Json, x)) if isinstance(x, list) else None)
    if name == "asString":
        return option(x if isinstance(x, str) else None)
    if name == "asBool":
        return option(x if type(x) is bool else None)
    if name == "asInt":
        return option(x if type(x) is int else None)
    if name == "asRat":
        if isinstance(x, Decimal) and abs(x.as_tuple().exponent) > 10000:
            return option(None)
        return option(Fraction(x) if type(x) in (int, Decimal) else None)
    raise Unsupported(f"unknown Json operation {name}")
