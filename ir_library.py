"""Checked Web bindings for standard values, exact arrays and explicit host services."""
from ir_schema import require
import standard_values as std

VALUES = (*std.CONSTRUCTORS, "Random")
TASKS = ("Task<String>", "Running<String>")
GLOBALS = ("fetchText", "readText", "writeText", "assert", "assertEqual", "toRatOrNone", "average")
SIGNATURES = {
    **{"new" + key: (params, key) for key, params in std.CONSTRUCTORS.items()},
    **{kind + "." + name: ((kind, *params), result)
       for kind, methods in std.METHODS.items() for name, (params, result) in methods.items()},
    "newRandom": (("int",), "Random"),
    "Random.nextInt": (("Random", "int", "int"), "(int, Random)"),
    "fetchText": (("String",), "Task<String>"),
    "spawn": (("Task<String>",), "Running<String>"),
    "readText": (("String",), "Result<String, String>"),
    "writeText": (("String", "String"), "Result<int, String>"),
    "assert": (("bool",), "void"),
    "matches": (("String", "String"), "bool"),
    "findAll": (("String", "String"), "Array<String>"),
    "replaceRegex": (("String", "String", "String"), "String"),
    "toRatOrNone": (("String",), "Option<rat>"),
    "ratArray": (("Array<int>",), "Array<rat>"),
    "ratRows": (("Array<Array<int>>",), "Array<Array<rat>>"),
}
OPS = (*SIGNATURES, "Random.choice", "Random.shuffle", "assertEqual", "await", "average", "array.average")


def check(op, types):
    if op in SIGNATURES:
        args, out = SIGNATURES[op]
        require(tuple(types) == args, op + " arguments")
        return out
    if op == "assertEqual":
        require(len(types) == 2 and types[0] == types[1], "assertEqual operands")
        return "void"
    if op == "await":
        require(len(types) == 1 and types[0] in TASKS, "task argument")
        return "String"
    if op in ("average", "array.average"):
        require(len(types) == 1 and types[0] in ("Array<int>", "Array<rat>"), "average arguments")
        return "Option<rat>"
    require(len(types) == 2 and types[0] == "Random" and types[1] in
            ("Array<int>", "Array<String>", "Array<bool>", "Array<rat>"), "random arguments")
    out = types[1] if op == "Random.shuffle" else "Option" + types[1][5:]
    return f"({out}, Random)"
