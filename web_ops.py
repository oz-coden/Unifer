"""Extra operations in unifer.web/1. Independent of the source compiler."""
from ir_c import index, require

FORMAT = "unifer.web/1"
ITEMS = ("int", "bool", "String")
ARRAYS = tuple(f"Array<{item}>" for item in ITEMS)
SETS = tuple(f"Set<{t}>" for t in ITEMS)
MAPS = tuple(f"Map<{k}, {v}>" for k in ITEMS for v in ITEMS)
OPTIONS = tuple(f"Option<{t}>" for t in ITEMS)


def fields(t):
    return t[1:-1].split(", ")


def product(t):
    return (isinstance(t, str) and t.startswith("(") and t.endswith(")") and
            len(fields(t)) >= 2 and all(x in ITEMS + ARRAYS for x in fields(t)))


def array(t):
    return t in ARRAYS or (isinstance(t, str) and t.startswith("Array<") and t.endswith(">")
                           and product(t[6:-1]))


def valid(t):
    return t == "None" or t in ITEMS + SETS + MAPS + OPTIONS or product(t) or array(t)


def schema(t):
    """A small structural descriptor for validating JS and browser arguments."""
    if t == "None":
        return "None"
    if t in ITEMS:
        return {"int": "bigint", "bool": "boolean", "String": "string"}[t]
    if product(t):
        return ["Tuple", *map(schema, fields(t))]
    kind, args = t[:-1].split("<", 1)
    return [kind, *map(schema, args.split(", ") if kind == "Map" else [args])]


def collection(op, types):
    receiver, *args = types
    if receiver in SETS:
        key = receiver[4:-1]
        methods = {"toArray": ([], f"Array<{key}>"), "add": ([key], receiver),
                   **{k: ([receiver], receiver) for k in ("union", "intersection", "difference")}}
    else:
        key, val = receiver[4:-1].split(", ")
        methods = {"get": ([key], f"Option<{val}>"), "put": ([key, val], receiver),
                   "keys": ([], f"Array<{key}>"), "values": ([], f"Array<{val}>"),
                   "entries": ([], f"Array<({key}, {val})>")}
    methods.update({"contains": ([key], "bool"), "size": ([], "int"),
                    "isEmpty": ([], "bool"), "remove": ([key], receiver)})
    require(op in methods and args == methods[op][0], "collection method")
    return methods[op][1]


COLLECTIONS = ("size", "add", "remove", "union", "intersection", "difference", "toArray",
               "put", "get", "keys", "values", "entries")
TEXT = {
    "length": ([], "int"), "isEmpty": ([], "bool"),
    "lower": ([], "String"), "upper": ([], "String"), "trim": ([], "String"),
    "lines": ([], "Array<String>"), "chars": ([], "Array<String>"),
    "split": (["String"], "Array<String>"), "indexOf": (["String"], "int"),
    "replace": (["String", "String"], "String"), "substring": (["int", "int"], "String"),
    "contains": (["String"], "bool"), "startsWith": (["String"], "bool"),
    "endsWith": (["String"], "bool"),
}
CALLBACKS = ("find", "partition", "map", "mapIndexed", "flatMap", "filter", "fold", "scan", "any", "all",
             "count", "takeWhile", "dropWhile")


def handles(op):
    return op in TEXT or op in CALLBACKS or op in COLLECTIONS or op in (
        "tuple", "field", "newMap", "newSet", "none", "some", "isSome", "unwrap", "orElse",
        "text", "format", "join", "concat", "display", "array", "index", "in")


def check(op, args, read, funcs):
    if op == "none":
        require(not args, "none")
        return "None"
    if op in ("newMap", "newSet"):
        require(args and args[0] in {"newMap": MAPS, "newSet": SETS}[op], "constructor")
        t = args[0]
        if len(args) > 1:
            require(len(args) == 2, "constructor arity")
            elem = t[4:-1] if op == "newSet" else "(" + t[4:-1] + ")"
            require(read(args[1]) == f"Array<{elem}>", "constructor items")
        return t
    if op == "field":
        require(len(args) == 2 and product(read(args[0])), "tuple")
        slots = fields(read(args[0]))
        require(index(args[1], len(slots)), "tuple index")
        return slots[args[1]]
    if op == "tuple":
        result = "(" + ", ".join(read(r) for r in args) + ")"
        require(product(result), "tuple fields")
        return result
    if op == "some":
        require(len(args) == 1 and read(args[0]) in ITEMS, "option value")
        return f"Option<{read(args[0])}>"
    if op == "orElse" and len(args) == 2 and read(args[0]) == "None":
        require(read(args[1]) in ITEMS, "fallback type")
        return read(args[1])
    if op in ("isSome", "unwrap", "orElse"):
        require(len(args) == (2 if op == "orElse" else 1) and read(args[0]) in OPTIONS, "option")
        item = read(args[0])[7:-1]
        require(op != "orElse" or read(args[1]) == item, "fallback type")
        return "bool" if op == "isSome" else item
    if op == "text":
        require(len(args) == 1 and isinstance(args[0], str), "text literal")
        return "String"
    if op == "array":
        require(args and (args[0] in ITEMS or product(args[0])), "array element type")
        item = args[0]
        for pair in args[1:]:
            require(isinstance(pair, list) and len(pair) == 2 and type(pair[0]) is bool, "array item")
            require(read(pair[1]) == (f"Array<{item}>" if pair[0] else item), "array item type")
        return f"Array<{item}>"
    if op in CALLBACKS:
        require(len(args) >= 2 and index(args[0], len(funcs)), "callback")
        fn, seq = funcs[args[0]], read(args[1])
        require(array(seq), "callback receiver")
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
            require(array(out), "flatMap result")
            return out
        if op in ("map", "mapIndexed", "scan"):
            require(out in ITEMS or product(out), "callback result")
            return f"Array<{out}>"
        require(out == "bool", "predicate")
        if op in ("find", "partition"):
            require(seq in ARRAYS, "predicate element type")
            return f"Option<{seq[6:-1]}>" if op == "find" else f"({seq}, {seq})"
        return {"any": "bool", "all": "bool", "count": "int"}.get(op, seq)
    types = [read(r) for r in args]
    if op in COLLECTIONS or op in ("contains", "isEmpty") and types and types[0] in MAPS + SETS:
        require(types and types[0] in MAPS + SETS, "collection receiver")
        return collection(op, types)
    if op in TEXT:
        params, out = TEXT[op]
        require(types == ["String", *params], "text method")
        return out
    if op == "index":
        require(len(types) == 2 and (array(types[0]) or types[0] == "String") and types[1] == "int", "index")
        return "String" if types[0] == "String" else types[0][6:-1]
    if op == "in":
        require(len(types) == 2 and (types == ["String", "String"] or
                                     types[1] in (f"Array<{types[0]}>", f"Set<{types[0]}>") or
                                     types[1].startswith(f"Map<{types[0]}, ")), "membership")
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
