"""Typed IR scalar arithmetic. Encode exact finite values as pairs of integers."""
import re
from ir_schema import require, COMPARE

KINDS = ("real", "f64", "f32", "rat")
VALUES = KINDS + ("int",)
OPS = ("intText", "truncateNumber", "shift", "minNumber", "maxNumber", "num", "convertNumber", "numberOp", "numberTest", "numberNeg", "sqrt", "approxEqual")


def check(op, args, read):
    if op in ("intText", "truncateNumber"):
        source = ("String",) if op == "intText" else KINDS
        require(len(args) == 1 and read(args[0]) in source, "integer conversion")
        return "int"
    if op == "shift":
        require(len(args) == 3 and args[0] in ("<<", ">>") and all(read(r) == "int" for r in args[1:]),
                "shift operands")
        return "int"
    if op in ("minNumber", "maxNumber"):
        require(args and read(args[0]) in KINDS and all(read(r) == read(args[0]) for r in args),
                "numeric comparison")
        return read(args[0])
    if op == "num":
        require(len(args) == 3 and args[0] in KINDS and all(isinstance(q, str) for q in args[1:])
                and re.fullmatch(r"-?[0-9]+", args[1]) and re.fullmatch(r"[1-9][0-9]*", args[2]),
                "number literal")
        return args[0]
    if op == "convertNumber":
        require(len(args) == 2 and args[0] in KINDS and read(args[1]) in VALUES, "number conversion")
        return args[0]
    if op in ("sqrt", "approxEqual", "numberNeg"):
        require(len(args) == (3 if op == "approxEqual" else 1) and all(read(r) in VALUES for r in args),
                "number arguments")
        return {"sqrt": "real", "approxEqual": "bool", "numberNeg": read(args[0])}[op]
    require(len(args) == 3 and all(read(r) in VALUES for r in args[1:]), "numeric operands")
    symbol, lhs, rhs = args
    if op == "numberTest":
        require(isinstance(symbol, str) and symbol in COMPARE, "numeric comparison")
        return "bool"
    types = (read(lhs), read(rhs))
    require(symbol in ("+", "-", "*", "/", "**") and (types != ("int", "int") or symbol in ("/", "**")),
            "numeric operator")
    return next((t for t in KINDS if t in types), "rat")
