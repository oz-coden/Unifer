"""Standard signatures shared by the checker, effect inference and editor."""
from numeric import CONVERSIONS, NUMERIC, result_type
from type_model import Applied, Nominal, Product, opt
import standard_values as std

MATH_CALLS = (*CONVERSIONS, "sqrt", "approxEqual")
ARRAY_OPS = ("parallelMap", "parallelFilter", "map", "filter", "fold", "any", "all", "count", "find", "flatMap",
             "partition", "takeWhile", "dropWhile", "mapIndexed", "scan",
             "sortedBy", "sortedByDescending", "uniqueBy", "groupBy", "countBy", "sumOf")


SIGNATURES = {
    "utcNow": ((), "DateTime"), "assert": (("bool",), "void"),
    "assertEqual": ((None, None), "void"),
    "gcd": (("int", "int"), "int"), "lcm": (("int", "int"), "int"),
    "factorial": (("int",), "int"), "floor": ((None,), "int"),
    "ceil": ((None,), "int"), "round": ((None,), "int"),
    "print": ((None,), "void"), "readLine": ((), opt("String")), "readInt": ((), opt("int")),
    "toIntOrNone": (("String",), opt("int")), "toRatOrNone": (("String",), opt("rat")),
    "toString": ((None,), "String"), "average": ((None,), opt("rat")),
    "toJson": ((None,), Nominal("Result", ("String", "String"))),
    "parseJson": (("String",), Nominal("Result", ("Json", "String"))),
}


def native_methods(typ):
    methods = value_methods(typ)
    if (typ in NUMERIC or typ in ("bool", "String", "Json", *std.CONSTRUCTORS) or isinstance(typ, (Applied, Product))
            or isinstance(typ, Nominal) and typ.name in ("Map", "Set", "Option", "Result")):
        methods["toString"] = ((), "String")
    return methods


def value_methods(typ):
    """Method signatures shared by static checking and editor completion."""
    text = "String"
    strings = Applied("array", text)
    if typ in std.METHODS:
        methods = std.METHODS[typ].copy()
        if typ == "Path":
            methods["exists"] = ((), Nominal("Result", ("bool", text)))
            methods["list"] = ((), Nominal("Result", (strings, text)))
        return methods
    if typ == "Json":
        return {"get": (("String",), opt("Json")), "at": (("int",), opt("Json")),
                "asBool": ((), opt("bool")), "asInt": ((), opt("int")), "asRat": ((), opt("rat")),
                "asArray": ((), opt(Applied("array", "Json"))), "asString": ((), opt("String")),
                "isNull": ((), "bool")}
    if typ == "Random":
        return {"nextInt": (("int", "int"), Product(("int", "Random")))}
    if isinstance(typ, Nominal) and typ.name in ("Option", "Result"):
        names = ("isSome", "isNone") if typ.name == "Option" else ("isOk", "isErr")
        return {name: ((), "bool") for name in names}
    if isinstance(typ, Applied) and typ.name in ("Sequence", "Stream"):
        finite = Applied("Sequence", typ.item)
        methods = {"take": (("int",), finite), "drop": (("int",), typ),
                   "first": ((), opt(typ.item))}
        if typ.name == "Sequence":
            methods["toArray"] = ((), Applied("array", typ.item))
        return methods
    if typ == Applied("range", "int"):
        return {"lazy": ((), Applied("Sequence", "int")), "length": ((), "int"), "size": ((), "int"), "isEmpty": ((), "bool"),
                "contains": (("int",), "bool"), "step": (("int",), typ),
                "reversed": ((), typ), "toArray": ((), Applied("array", "int")), "sum": ((), "int")}
    if typ == text:
        return {**std.TEXT, "findAll": ((text,), strings), "toIntOrNone": ((), opt("int")), "toRatOrNone": ((), opt("rat")),
                "length": ((), "int"), "isEmpty": ((), "bool"), "trim": ((), text),
                "upper": ((), text), "lower": ((), text), "lines": ((), strings),
                "chars": ((), strings), "contains": ((text,), "bool"),
                "startsWith": ((text,), "bool"), "endsWith": ((text,), "bool"),
                "indexOf": ((text,), "int"), "split": ((text,), strings),
                "replace": ((text, text), text), "substring": (("int", "int"), text)}
    if isinstance(typ, Applied) and typ.name == "array":
        item = typ.item
        seq = Applied("array", item)
        longer = Applied("array", item, None if typ.length is None else typ.length + 1)
        methods = {
            "lazy": ((), Applied("Sequence", item)),
            "length": ((), "int"), "size": ((), "int"), "isEmpty": ((), "bool"),
            "indices": ((), Applied("array", "int", typ.length)),
            "contains": ((item,), "bool"), "indexOf": ((item,), "int"),
            "append": ((item,), longer), "prepend": ((item,), longer),
            "concat": ((seq,), seq), "reversed": ((), typ),
            "take": (("int",), seq), "drop": (("int",), seq), "slice": (("int", "int"), seq),
            "updated": (("int", item), typ),
            "updatedAll": ((Applied("array", "int"), item), typ),
        }
        if item is not None:
            methods.update(get=(("int",), opt(item)), first=((), opt(item)), last=((), opt(item)),
                           chunked=(("int",), Applied("array", seq)), windowed=(("int",), Applied("array", seq)))
            if isinstance(item, Product) and len(item.fields) == 2:
                methods["unzip"] = ((), Product(tuple(Applied("array", t, typ.length) for t in item.fields)))
            if item in NUMERIC:
                methods["average"] = ((), opt(result_type(item, "rat")))
            methods.update(unique=((), seq), frequencies=((), Nominal("Map", (item, "int"))))
        if item in NUMERIC or item == text:
            optional = opt(item)
            methods.update(sorted=((), typ), sortedDescending=((), typ),
                           minOrNone=((), optional), maxOrNone=((), optional))
        if item in NUMERIC:
            total = result_type(item, item)
            methods.update(sum=((), total), product=((), total))
        if item == text:
            methods["join"] = ((text,), text)
        return methods
    if not isinstance(typ, Nominal) or typ.name not in ("Map", "Set"):
        return {}
    key = typ.args[0]
    shared = {"size": ((), "int"), "isEmpty": ((), "bool"),
              "contains": ((key,), "bool"), "remove": ((key,), typ)}
    if typ.name == "Set":
        return dict(shared, add=((key,), typ), toArray=((), Applied("array", key)),
                    union=((typ,), typ), intersection=((typ,), typ), difference=((typ,), typ))
    value = typ.args[1]
    return dict(shared, put=((key, value), typ), get=((key,), Nominal("Option", (value,))),
                keys=((), Applied("array", key)), values=((), Applied("array", value)),
                entries=((), Applied("array", Product((key, value)))))


BUILTIN_HINTS = {"abs": "N abs(N value)",
                 "print": "void print(T value) where {Console}",
                 "readLine": "Option<String> readLine() where {Console}",
                 "readInt": "Option<int> readInt() where {Console}",
                 "assert": "void assert(bool condition) where {AssertionError}",
                 "assertEqual": "void assertEqual(T expected, U actual) where {AssertionError}",
                 "generate": "Stream<T> generate(T seed, (T) -> T step)",
                 "unfold": "Stream<T> unfold(S seed, (S) -> Option<(T, S)> step)",
                 "memoize": "F memoize(F function, int capacity = 256)",
                 "utcNow": "DateTime utcNow() where {Clock}",
                 "parseJson": "Result<Json, String> parseJson(String text)",
                 "toJson": "Result<String, String> toJson(T value)",
                 "toIntOrNone": "Option<int> toIntOrNone(String text)",
                 "toRatOrNone": "Option<rat> toRatOrNone(String text)",
                 "toString": "String toString(T value)",
                 "gcd": "int gcd(int a, int b)", "lcm": "int lcm(int a, int b)",
                 "factorial": "int factorial(int n) where {DomainError}",
                 "average": "Option<rat> average(Array<int> values)",
                 **{k: f"int {k}(number value)" for k in ("ceil", "floor", "round")},
                 "sqrt": "real sqrt(number x)", "pi": "real pi",
                 "approxEqual": "bool approxEqual(number x, number y, number tolerance)",
                 "readText": "Result<String, String> readText(String name) where {FileRead}",
              "writeText": "Result<int, String> writeText(String name, String text) where {FileWrite}"}


def query_hint(name, typ):
    """Show the relationship between the selector, item and return types."""
    if not isinstance(typ, Applied) or typ.name != "array":
        return None
    item = str(typ.item) if typ.item is not None else "T"
    if name in ("map", "parallelMap"):
        return f"Array<U> {name}(({item}) -> U)"
    if name == "parallelFilter":
        return f"Array<{item}> parallelFilter(({item}) -> bool)"
    result = {"groupBy": f"Map<K, Array<{item}>>", "countBy": "Map<K, int>",
              "uniqueBy": f"Array<{item}>", "sortedBy": str(typ),
              "sortedByDescending": str(typ), "sumOf": "N"}.get(name)
    if result:
        key = "N" if name == "sumOf" else "K"
        return f"{result} {name}(({item}) -> {key})"
    return None
