"""Extra operations in unifer.web/1. Independent of the source compiler."""
from ir_c import index, require
import npm_bridge

FORMAT = "unifer.web/1"
ITEMS = ("int", "bool", "String")
ARRAYS = tuple(f"Array<{item}>" for item in ITEMS)
SETS = tuple(f"Set<{t}>" for t in ITEMS)
MAPS = tuple(f"Map<{k}, {v}>" for k in ITEMS for v in ITEMS + ARRAYS)
OPTIONS = tuple(f"Option<{t}>" for t in ITEMS + ARRAYS)
GROUPS = tuple(f"Array<{t}>" for t in ARRAYS)


def fields(t):
    return t[1:-1].split(", ")


def product(t):
    return (isinstance(t, str) and t.startswith("(") and t.endswith(")") and
            len(fields(t)) >= 2 and all(x in ITEMS + ARRAYS for x in fields(t)))


def array(t):
    return t in ARRAYS + GROUPS or (isinstance(t, str) and t.startswith("Array<") and t.endswith(">")
                           and product(t[6:-1]))


def valid(t):
    return t in ("None", "Range") or t in ITEMS + SETS + MAPS + OPTIONS or product(t) or array(t)


def schema(t):
    """A small structural descriptor for validating JS and browser arguments."""
    if t == "Range":
        return "IntRange"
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
    "repeat": (["int"], "String"), "replaceFirst": (["String", "String"], "String"),
    "replaceRange": (["int", "int", "String"], "String"),
    "padStart": (["int", "String"], "String"), "padEnd": (["int", "String"], "String"),
    "toIntOrNone": ([], "Option<int>"),
    "length": ([], "int"), "isEmpty": ([], "bool"),
    "lower": ([], "String"), "upper": ([], "String"), "trim": ([], "String"),
    "lines": ([], "Array<String>"), "chars": ([], "Array<String>"),
    "split": (["String"], "Array<String>"), "indexOf": (["String"], "int"),
    "replace": (["String", "String"], "String"), "substring": (["int", "int"], "String"),
    "contains": (["String"], "bool"), "startsWith": (["String"], "bool"),
    "endsWith": (["String"], "bool"),
}
STANDARD = ("gcd", "lcm", "factorial", "floor", "ceil", "round", "toIntOrNone", "toString")
OPTION_CALLBACKS = ("option.map", "option.flatMap", "option.filter")
CALLBACKS = (*OPTION_CALLBACKS, "find", "partition", "map", "mapIndexed", "flatMap", "filter", "fold", "scan", "any", "all",
             "count", "takeWhile", "dropWhile", "sortedBy", "sortedByDescending", "uniqueBy",
             "groupBy", "countBy", "sumOf")


RANGE_METHODS = {
    "..": (["int", "int"], "Range"), "range.length": (["Range"], "int"),
    "range.sum": (["Range"], "int"),
    "range.size": (["Range"], "int"), "range.isEmpty": (["Range"], "bool"),
    "range.contains": (["Range", "int"], "bool"), "range.step": (["Range", "int"], "Range"),
    "range.reversed": (["Range"], "Range"), "range.toArray": (["Range"], "Array<int>"),
}


ARRAY_METHODS = {
    "array.get": (("int",), "Option<T>"), "array.last": ((), "Option<T>"),
    "array.first": ((), "Option<T>"),
    "array.sorted": ((), "A"), "array.sortedDescending": ((), "A"),
    "array.sum": ((), "int"), "array.product": ((), "int"),
    "array.minOrNone": ((), "Option<T>"), "array.maxOrNone": ((), "Option<T>"),
    "array.unique": ((), "A"), "array.frequencies": ((), "Map<T, int>"),
    "array.length": ((), "int"), "array.size": ((), "int"), "array.isEmpty": ((), "bool"),
    "array.indices": ((), "Array<int>"), "array.contains": (("T",), "bool"),
    "array.indexOf": (("T",), "int"), "array.append": (("T",), "A"),
    "array.prepend": (("T",), "A"), "array.concat": (("A",), "A"),
    "array.reversed": ((), "A"), "array.take": (("int",), "A"), "array.drop": (("int",), "A"),
    "array.slice": (("int", "int"), "A"), "array.updated": (("int", "T"), "A"),
    "array.updatedAll": (("Array<int>", "T"), "A"),
}


def handles(op):
    return op in ("array.zip", "array.unzip", "array.chunked", "array.windowed", "isNone") or op in STANDARD or op in RANGE_METHODS or op in ARRAY_METHODS or op in TEXT or op in CALLBACKS or op in COLLECTIONS or op in (
        "npm", "tuple", "field", "newMap", "newSet", "none", "some", "isSome", "unwrap", "orElse",
        "text", "format", "join", "concat", "display", "array", "index", "in")


def check(op, args, read, funcs, npm=npm_bridge.DEFAULT):
    if op == "npm":
        method = npm.resolve(args[0]) if args else None
        require(method is not None, "npm operation")
        regs = args[1:]
        params = method.parameters(len(regs))
        require(params is not None, "npm arity")
        if params[0] != "array":
            for kind, reg in zip(params, regs):
                if isinstance(kind, npm_bridge.Callback):
                    require(isinstance(reg, list) and reg and index(reg[0], len(funcs)), "npm callback")
                    fn = funcs[reg[0]]
                    inputs = [kind.argument, *map(read, reg[1:])]
                    require(fn["types"][:fn["params"]] == inputs and fn["returns"] == kind.result,
                            "npm callback signature")
                else:
                    expected = kind.layout() if isinstance(kind, npm_bridge.Record) else kind
                    require(read(reg) == expected, "npm argument types")
            result = method.result
            return result.layout() if isinstance(result, npm_bridge.Record) else result
        t = read(regs[0])
        require(t in ARRAYS and all(read(r) == (t if kind == "array" else "int")
                                    for kind, r in zip(params, regs)), "npm argument types")
        return "Option" + t[5:] if method.result == "option" else t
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
        require(len(args) == 1 and read(args[0]) in ITEMS + ARRAYS, "option value")
        return f"Option<{read(args[0])}>"
    if op == "orElse" and len(args) == 2 and read(args[0]) == "None":
        require(read(args[1]) in ITEMS + ARRAYS, "fallback type")
        return read(args[1])
    if op in ("isSome", "isNone"):
        require(len(args) == 1 and read(args[0]) in (*OPTIONS, "None"), "option tag")
        return "bool"
    if op in ("unwrap", "orElse"):
        require(len(args) == (2 if op == "orElse" else 1) and read(args[0]) in OPTIONS, "option")
        item = read(args[0])[7:-1]
        require(op != "orElse" or read(args[1]) == item, "fallback type")
        return item
    if op == "text":
        require(len(args) == 1 and isinstance(args[0], str), "text literal")
        return "String"
    if op == "array":
        require(args and (args[0] in ITEMS + ARRAYS or product(args[0])), "array element type")
        item = args[0]
        for pair in args[1:]:
            require(isinstance(pair, list) and len(pair) == 2 and type(pair[0]) is bool, "array item")
            require(read(pair[1]) == (f"Array<{item}>" if pair[0] else item), "array item type")
        return f"Array<{item}>"
    if op in CALLBACKS:
        require(len(args) >= 2 and index(args[0], len(funcs)), "callback")
        fn, seq = funcs[args[0]], read(args[1])
        if op in OPTION_CALLBACKS:
            require(seq in OPTIONS, "option receiver")
            require(fn["types"][:fn["params"]] == [seq[7:-1], *map(read, args[2:])], "option callback")
            out = fn["returns"]
            if op == "option.filter":
                require(out == "bool", "option predicate")
                return seq
            if op == "option.flatMap":
                require(out in OPTIONS, "option flatMap")
                return out
            require(out in ITEMS + ARRAYS, "option map")
            return f"Option<{out}>"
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
        if op in ("sortedBy", "sortedByDescending"):
            require(out in ("int", "String"), "sort key")
            return seq
        if op == "uniqueBy":
            require(out in ITEMS or product(out) or array(out), "unique key")
            return seq
        if op in ("groupBy", "countBy"):
            require(out in ITEMS and (op == "countBy" or seq in ARRAYS), "group types")
            value = seq if op == "groupBy" else "int"
            return f"Map<{out}, {value}>"
        if op == "sumOf":
            require(out == "int", "sumOf result")
            return "int"
        if op == "fold":
            return out
        if op == "flatMap":
            require(array(out), "flatMap result")
            return out
        if op in ("map", "mapIndexed", "scan"):
            require(out in ITEMS + ARRAYS or product(out), "callback result")
            return f"Array<{out}>"
        require(out == "bool", "predicate")
        if op in ("find", "partition"):
            require(seq in ARRAYS, "predicate element type")
            return f"Option<{seq[6:-1]}>" if op == "find" else f"({seq}, {seq})"
        return {"any": "bool", "all": "bool", "count": "int"}.get(op, seq)
    types = [read(r) for r in args]
    if op in ("gcd", "lcm", "factorial", "floor", "ceil", "round"):
        require(types == ["int"] * (2 if op in ("gcd", "lcm") else 1), "integer math")
        return "int"
    if op == "toString":
        require(len(types) == 1, "toString")
        return "String"
    if op == "array.zip":
        require(len(types) == 2 and all(t in ARRAYS for t in types), "zip")
        return f"Array<({types[0][6:-1]}, {types[1][6:-1]})>"
    if op == "array.unzip":
        require(len(types) == 1 and array(types[0]) and product(types[0][6:-1]), "unzip")
        pair = fields(types[0][6:-1])
        require(len(pair) == 2 and all(t in ITEMS for t in pair), "unzip pair")
        return f"(Array<{pair[0]}>, Array<{pair[1]}>)"
    if op in ("array.windowed", "array.chunked"):
        require(len(types) in ((2, 3) if op == "array.windowed" else (2,)) and
                types[0] in ARRAYS and all(t == "int" for t in types[1:]), "windows")
        return f"Array<{types[0]}>"
    if op in RANGE_METHODS:
        params, out = RANGE_METHODS[op]
        require(types == params, "range arguments")
        return out
    if op in ARRAY_METHODS:
        require(types and array(types[0]), "array receiver")
        bindings = {"A": types[0], "T": types[0][6:-1]}
        params, out = ARRAY_METHODS[op]
        require(types[1:] == [bindings.get(p, p) for p in params], "array method arguments")
        item = bindings["T"]
        if op in ("array.sorted", "array.sortedDescending", "array.minOrNone", "array.maxOrNone"):
            require(item in ("int", "String"), "ordered elements")
        if op in ("array.sum", "array.product"):
            require(item == "int", "numeric elements")
        if op == "array.frequencies":
            require(item in ITEMS, "frequency keys")
        return bindings.get(out, out.replace("T", item))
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
        require(len(types) == 2 and (types in (["String", "String"], ["int", "Range"]) or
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


def accepts(want, got):
    return got == "None" and want in OPTIONS


CLASS_OPS = ("instance", "slot", "replaceFields", "dispatch", "guard", "minInt", "maxInt")
FAULTS = ("PreconditionViolation", "PostconditionViolation", "InvariantViolation")


def class_tag(name):
    if not name.startswith("@") or len(name) > 1024:
        return False
    head, sep, args = name[1:].partition("<")
    if not head.isidentifier() or not sep:
        return head.isidentifier()
    depth = 1
    for i, c in enumerate(args):
        if c == "<":
            depth += 1
        elif c == ">":
            depth -= 1
            if depth == 0:
                return i > 0 and i == len(args) - 1
        elif not (c.isalnum() or c in "_ ,()"):
            return False
    return False


class ClassDialect:
    """Verify nominal references and the complete set of dispatch targets per call."""
    FORMAT = FORMAT

    def __init__(self, classes, npm=npm_bridge.DEFAULT):
        self.npm = npm
        self.classes = classes
        require(isinstance(classes, dict), "class table")
        for name, info in classes.items():
            require(isinstance(name, str) and class_tag(name)
                    and isinstance(info, dict) and type(info.get("concrete")) is bool, "class name")
            bases, slots = info.get("bases"), info.get("slots")
            require(isinstance(bases, list) and all(isinstance(b, str) and b in classes for b in bases)
                    and name not in bases and len(bases) == len(set(bases)), "ancestors")
            require(isinstance(slots, list) and all(self.valid(t) for t in slots), "field types")
        for info in classes.values():
            for base in info["bases"]:
                parent = classes[base]
                require(set(parent["bases"]).issubset(info["bases"]) and
                        info["slots"][:len(parent["slots"])] == parent["slots"], "inherited layout")

    def valid(self, t):
        return isinstance(t, str) and (t in self.classes or valid(t))

    def accepts(self, want, got):
        return accepts(want, got) or (got in self.classes and want in self.classes[got]["bases"])

    def kinds(self, typ):
        return [k for k, v in self.classes.items() if v["concrete"] and (k == typ or typ in v["bases"])]

    @staticmethod
    def handles(op):
        return op in CLASS_OPS or handles(op)

    def check(self, op, args, read, funcs):
        def fits(want, got):
            return want == got or self.accepts(want, got)

        if op not in CLASS_OPS:
            return check(op, args, read, funcs, self.npm)
        if op == "guard":
            require(len(args) == 2 and read(args[0]) == "bool" and args[1] in FAULTS, "condition")
            return "void"
        if op in ("minInt", "maxInt"):
            require(args and all(read(r) == "int" for r in args), "integer comparison")
            return "int"
        if op == "instance":
            require(args and isinstance(args[0], str) and args[0] in self.classes
                    and self.classes[args[0]]["concrete"], "concrete class")
            slots = self.classes[args[0]]["slots"]
            require(len(slots) == len(args)-1 and all(fits(t, read(r)) for t, r in zip(slots, args[1:])),
                    "initial fields")
            return args[0]
        require(len(args) >= 2 and read(args[0]) in self.classes, "receiver")
        receiver = read(args[0])
        slots = self.classes[receiver]["slots"]
        if op == "slot":
            require(len(args) == 2 and index(args[1], len(slots)), "field index")
            return slots[args[1]]
        if op == "replaceFields":
            seen = set()
            for pair in args[1:]:
                require(isinstance(pair, list) and len(pair) == 2 and index(pair[0], len(slots))
                        and pair[0] not in seen and fits(slots[pair[0]], read(pair[1])), "field update")
                seen.add(pair[0])
            return receiver
        require(len(args) >= 3 and (self.valid(args[1]) or args[1] == "void"), "method result")
        _, result, table, *regs = args
        require(isinstance(table, dict) and table and set(table) == set(self.kinds(receiver)), "dispatch coverage")
        for kind, i in table.items():
            require(index(i, len(funcs)), "method index")
            target = funcs[i]
            params = target["types"][:target["params"]]
            require(len(params) == len(regs)+1 and params[0] == kind
                    and all(fits(t, read(r)) for t, r in zip(params[1:], regs))
                    and fits(result, target["returns"]), "method signature")
        return result


def dialect(program, npm=npm_bridge.DEFAULT):
    if "classes" in program or npm is not npm_bridge.DEFAULT:
        return ClassDialect(program.get("classes", {}), npm)
    import sys
    return sys.modules[__name__]


def async_functions(funcs, npm):
    """Infer suspended callers from verified instructions, including recursion."""
    callers = [set() for _ in funcs]
    pending, synchronous = set(), set()
    for i, fn in enumerate(funcs):
        for op, _, *args in fn["code"]:
            if op == "call":
                callers[args[0]].add(i)
            elif op == "dispatch":
                for target in args[2].values():
                    callers[target].add(i)
            elif op == "npm":
                method = npm.resolve(args[0])
                if method.promise:
                    pending.add(i)
                for kind, arg in zip(method.params, args[1:]):
                    if isinstance(kind, npm_bridge.Callback):
                        synchronous.add(arg[0])
            elif op in CALLBACKS:
                synchronous.add(args[0])
    result = set()
    while pending:
        index = pending.pop()
        result.add(index)
        pending.update(callers[index] - result)
    require(not result.intersection(synchronous), "async function used as synchronous callback")
    return result
