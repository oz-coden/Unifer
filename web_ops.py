"""Extra operations in unifer.web/1. Independent of the source compiler."""
from ir_c import index, require

FORMAT = "unifer.web/1"
ITEMS = ("int", "bool", "String")
ARRAYS = tuple(f"Array<{item}>" for item in ITEMS)
TYPES = ITEMS + ARRAYS
TEXT = {
    "length": ([], "int"), "isEmpty": ([], "bool"),
    "lower": ([], "String"), "upper": ([], "String"), "trim": ([], "String"),
    "lines": ([], "Array<String>"), "chars": ([], "Array<String>"),
    "split": (["String"], "Array<String>"), "indexOf": (["String"], "int"),
    "replace": (["String", "String"], "String"), "substring": (["int", "int"], "String"),
    "contains": (["String"], "bool"), "startsWith": (["String"], "bool"),
    "endsWith": (["String"], "bool"),
}
CALLBACKS = ("map", "mapIndexed", "flatMap", "filter", "fold", "scan", "any", "all",
             "count", "takeWhile", "dropWhile")


def handles(op):
    return op in TEXT or op in CALLBACKS or op in (
        "text", "format", "join", "concat", "display", "array", "index", "in")


def check(op, args, read, funcs):
    if op == "text":
        require(len(args) == 1 and isinstance(args[0], str), "text literal")
        return "String"
    if op == "array":
        require(args and args[0] in ITEMS, "array element type")
        item = args[0]
        for pair in args[1:]:
            require(isinstance(pair, list) and len(pair) == 2 and type(pair[0]) is bool, "array item")
            require(read(pair[1]) == (f"Array<{item}>" if pair[0] else item), "array item type")
        return f"Array<{item}>"
    if op in CALLBACKS:
        require(len(args) >= 2 and index(args[0], len(funcs)), "callback")
        fn, seq = funcs[args[0]], read(args[1])
        require(seq in ARRAYS, "callback receiver")
        rest = [read(r) for r in args[2:]]
        inputs = [seq[6:-1]]
        out = fn["returns"]
        if op in ("fold", "scan"):
            require(rest and rest[0] == out, "seed")
            inputs.insert(0, rest.pop(0))
        if op == "mapIndexed":
            inputs.insert(0, "int")
        require(fn["types"][:fn["params"]] == inputs + rest, "callback signature")
        if op == "fold":
            return out
        if op == "flatMap":
            require(out in ARRAYS, "flatMap result")
            return out
        if op in ("map", "mapIndexed", "scan"):
            require(out in ITEMS, "callback result")
            return f"Array<{out}>"
        require(out == "bool", "predicate")
        return {"any": "bool", "all": "bool", "count": "int"}.get(op, seq)
    types = [read(r) for r in args]
    if op in TEXT:
        params, out = TEXT[op]
        require(types == ["String", *params], "text method")
        return out
    if op == "index":
        require(len(types) == 2 and types[0] in (*ARRAYS, "String") and types[1] == "int", "index")
        return "String" if types[0] == "String" else types[0][6:-1]
    if op == "in":
        require(len(types) == 2 and (types == ["String", "String"] or
                                     types[1] == f"Array<{types[0]}>"), "membership")
        return "bool"
    if op == "join":
        require(types == ["Array<String>", "String"], "join")
    elif op == "format":
        require(types and types[0] == "String", "format")
    elif op == "display":
        require(len(types) == 1, "display")
    else:
        require(all(t == "String" for t in types), "concat")
    return "String"
