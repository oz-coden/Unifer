"""Conservative, pre-execution checks for the interpreter's supported subset.

None means that the prototype cannot yet infer the type. It never denotes void.
"""
import standard_values as std
from dataclasses import dataclass, field
import re

from grammar.parser import Node
from objects import Fault, Unsupported
from valueops import FILES
import npm_bridge
import library_ops as lib
from numeric import APPROX, CONVERSIONS, EXACT, NUMERIC, literal, literal_type, result_type

MATH_CALLS = (*CONVERSIONS, "sqrt", "approxEqual")
ARRAY_OPS = ("parallelMap", "parallelFilter", "map", "filter", "fold", "any", "all", "count", "find", "flatMap",
             "partition", "takeWhile", "dropWhile", "mapIndexed", "scan",
             "sortedBy", "sortedByDescending", "uniqueBy", "groupBy", "countBy", "sumOf")


class StaticError(Unsupported):
    pass


@dataclass(frozen=True, eq=False)
class PendingNew:
    """An argument whose constructor target depends on the enclosing call."""
    node: Node
    args: list
    probes: dict = field(default_factory=dict)

    def __str__(self):
        return "new(...)"


@dataclass(frozen=True)
class Candidates:
    name: str
    fixed: tuple = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class Product:
    fields: tuple
    labels: tuple = ()

    def __str__(self):
        parts = [str(t) if t is not None else "?" for t in self.fields]
        for i, label in enumerate(self.labels):
            if label:
                parts[i] += " " + label
        return "(" + ", ".join(parts) + ")"


@dataclass(frozen=True)
class Nominal:
    name: str
    args: tuple

    def __str__(self):
        return self.name + "<" + ", ".join("?" if x is None else str(x) for x in self.args) + ">"


def base(typ):
    return typ.name if isinstance(typ, Nominal) else typ


@dataclass(frozen=True)
class Applied:
    name: str
    item: object
    length: int | None = None

    def __str__(self):
        if self.name == "range":
            return "Range"
        name = "Array" if self.name == "array" else self.name
        size = "" if self.length is None else f", {self.length}"
        return f"{name}<{self.item if self.item is not None else '?'}{size}>"


@dataclass(frozen=True)
class Signature:
    inputs: tuple
    output: object
    def __str__(self):
        return "(" + ", ".join(map(str, self.inputs)) + ") -> " + str(self.output)

    # Keep call provenance separate from structural function type identity.
    target: object = field(default=None, compare=False, repr=False)
    alternatives: tuple = field(default=(), compare=False, repr=False)

    def targets(self):
        return (self.target,) if self.target else self.alternatives


def substitute(typ, bindings):
    if isinstance(typ, Nominal):
        return Nominal(typ.name, tuple(substitute(t, bindings) for t in typ.args))
    if isinstance(typ, Applied):
        return Applied(typ.name, substitute(typ.item, bindings), typ.length)
    if isinstance(typ, Product):
        return Product(tuple(substitute(t, bindings) for t in typ.fields), typ.labels)
    if isinstance(typ, Signature):
        return Signature(tuple(substitute(t, bindings) for t in typ.inputs),
                         substitute(typ.output, bindings), typ.target, typ.alternatives)
    return bindings.get(typ, typ)


def has_callback(typ):
    if isinstance(typ, Signature):
        return True
    if isinstance(typ, Applied):
        return has_callback(typ.item)
    if isinstance(typ, Product):
        return any(map(has_callback, typ.fields))
    if isinstance(typ, Nominal):
        return any(map(has_callback, typ.args))
    return False


def refine_evidence(left, right):
    """Fill holes such as Option<?> and forget unequal inferred array lengths.
    The later require() pass checks all original arguments against this type.
    """
    if left is None:
        return right
    if isinstance(left, Nominal) and isinstance(right, Nominal) and left.name == right.name:
        return Nominal(left.name, tuple(map(refine_evidence, left.args, right.args)))
    if isinstance(left, Applied) and isinstance(right, Applied) and left.name == right.name:
        return Applied(left.name, refine_evidence(left.item, right.item),
                       left.length if left.length == right.length else None)
    if isinstance(left, Product) and isinstance(right, Product) and len(left.fields) == len(right.fields):
        return Product(tuple(map(refine_evidence, left.fields, right.fields)), left.labels)
    return left


def callable_origins(declared, actual, *, merge=False):
    """Keep the declared type. Copy origins on binding, union them on updates."""
    def nested(d, a):
        return callable_origins(d, a, merge=merge)

    if isinstance(declared, Signature) and isinstance(actual, Signature):
        if not merge or (declared.target is not None and declared.target is actual.target):
            return Signature(declared.inputs, declared.output, actual.target, actual.alternatives)
        # An unknown arm must not disappear behind a statically known callback.
        choices = ()
        if declared.targets() and actual.targets():
            choices = tuple({id(fn): fn for fn in declared.targets() + actual.targets()}.values())
        return Signature(declared.inputs, declared.output, alternatives=choices)
    if isinstance(declared, Applied) and isinstance(actual, Applied) and declared.name == actual.name:
        length = declared.length if merge else actual.length
        return Applied(declared.name, nested(declared.item, actual.item), length)
    if isinstance(declared, Product) and isinstance(actual, Product):
        if len(declared.fields) == len(actual.fields):
            return Product(tuple(map(nested, declared.fields, actual.fields)), declared.labels)
    if isinstance(declared, Nominal) and isinstance(actual, Nominal) and declared.name == actual.name:
        return Nominal(declared.name, tuple(map(nested, declared.args, actual.args)))
    return declared


def signature(fn):
    params = fn.get("parameters").all("parameter")
    return Signature(tuple(typename(p.get("type")) for p in params), typename(fn.get("type")), fn)


def unwrap(node):
    while len(node.parts) == 1 and isinstance(node.parts[0], Node):
        node = node.parts[0]
    return node


def typename(node):
    if not node:
        return "void"
    typ = unwrap(node)
    if typ.kind == "simpleType" and typ.parts[0] == "typeOf":
        raise StaticError("typeOf requires a binding declaration")
    if typ.kind == "namedType" and typ.parts[0] == "Range":
        if typ.all("typeArg"):
            raise StaticError("Range takes no type arguments")
        return Applied("range", "int")
    if typ.kind == "namedType" and typ.parts[0] in ("Task", "Running", "Sequence", "Stream"):
        args = typ.all("typeArg")
        if len(args) != 1 or not args[0].get("type"):
            raise StaticError(f"{typ.parts[0]} requires one type argument")
        return Applied(typ.parts[0], typename(args[0].get("type")))
    if typ.kind == "namedType" and typ.parts[0] == "Array" and typ.all("typeArg"):
        args = typ.all("typeArg")
        if (not args[0].get("type") or len(args) > 2 or
                (len(args) == 2 and args[1].get("type"))):
            raise StaticError("expected Array<T> or Array<T, N>")
        return Applied("array", typename(args[0].get("type")),
                       int(args[1].parts[0]) if len(args) == 2 else None)
    if typ.kind == "namedType" and typ.all("typeArg"):
        return Nominal(typ.parts[0], tuple(typename(t.get("type")) for t in typ.all("typeArg")))
    if typ.kind == "functionType":
        return Signature(tuple(typename(t) for t in typ.all("type")), typename(typ.parts[-1]))
    if typ.kind == "tupleType":
        items = typ.all("element")
        labels = tuple(x.parts[1] if len(x.parts) > 1 else None for x in items)
        names = [label for label in labels if label is not None]
        if len(names) != len(set(names)):
            raise StaticError("duplicate tuple label")
        return Product(tuple(typename(x.get("type")) for x in items), labels)
    if len(typ.parts) == 1 and typ.kind in ("simpleType", "namedType"):
        return typ.parts[0]
    return None


def collection_type(name, args, explicit):
    if not explicit and len(args) == 1:
        seq = args[0][1][1]
        if isinstance(seq, Applied) and seq.name == "array":
            if name == "Set":
                explicit = (seq.item,)
            elif isinstance(seq.item, Product):
                explicit = seq.item.fields
    if len(explicit) != (1 if name == "Set" else 2) or None in explicit:
        return None
    return Nominal(name, explicit)


def opt(item):
    return Nominal("Option", (item,))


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


class Checker:
    def __init__(self, machine):
        self.vm = machine
        self.type_arguments = {}
        self.classes = machine.objects.layouts
        # Call sites are keyed by syntax node identity, not by identifier spelling.
        self.calls = {}
        self.expr_types = {}
        self.step_types = {}
        self.suffix_types = {}
        self.tuple_indices = set()
        self.task_effects = {}
        self.await_sites = set()
        self.callbacks = {}
        self.restricted_callbacks = {}
        self.lazy_forces = set()
        self.domain_checks = set()
        self.overflow_checks = set()
        self.composition_scopes = {}
        self.lambda_scopes = {}
        self.local_functions = {}
        self.pending_lambda = False
        self.pending_news = {}
        self.fields = {}
        self.cases = {}
        self.variables = {"Map": ("K", "V"), "Set": ("T",)}
        self.globals = {}
        self.owner = None
        self.generic = set()
        self.comparable = set()

    def fail(self, node, message):
        self.vm.offset = node.offset
        raise StaticError(message)

    def accessible(self, node, key):
        if self.vm.project:
            self.vm.offset = node.offset
            self.vm.project.require(key, node.offset)

    def package_access(self, node, owner, mode):
        project = self.vm.project
        if project and mode in ("internal", "package"):
            path = project.origin(self.vm.objects.decls[owner].offset)[0]
            here = project.origin(node.offset)[0]
            if project.owners[path] != project.owners[here] or (mode == "package" and path.parent != here.parent):
                self.fail(node, f"{mode} member of {owner}")

    def instance(self, name, mapping):
        keys = self.variables.get(name, ())
        return Nominal(name, tuple(mapping.get(k) for k in keys)) if keys else name

    def bindings(self, typ):
        return dict(zip(self.variables[typ.name], typ.args)) if isinstance(typ, Nominal) else {}

    def as_base(self, typ, owner):
        """Substitute each inheritance edge, including renamed parameters."""
        name = base(typ)
        if name == owner:
            return typ
        if name not in self.classes:
            return None
        decl = self.vm.objects.decls[name]
        for ref in self.vm.objects.bases(decl):
            parent = substitute(typename(ref), self.bindings(typ))
            found = self.as_base(parent, owner)
            if found is not None:
                return found
        return None

    def owner_bindings(self, typ, owner):
        return self.bindings(self.as_base(typ, owner))

    def fits(self, want, got):
        if want is None or got is None:
            return True
        if isinstance(want, Applied) and isinstance(got, Applied):
            return (want.name == got.name and (want.length is None or want.length == got.length)
                    and self.fits(want.item, got.item))
        if want == got or (want == "rat" and got in EXACT) or (want == "real" and got in NUMERIC):
            return True
        if want in self.generic or got in self.generic:
            return False
        if want == "int" and got == "nat":
            return True
        if base(want) in self.classes and base(got) in self.classes and base(want) != base(got):
            projected = self.as_base(got, base(want))
            return projected is not None and self.fits(want, projected)
        if isinstance(want, Nominal) and isinstance(got, Nominal):
            # A case such as None carries no evidence about the missing type.
            return (want.name == got.name and len(want.args) == len(got.args)
                    and all(self.fits(a, b) and self.fits(b, a) for a, b in zip(want.args, got.args)))
        if isinstance(want, Signature) and isinstance(got, Signature):
            return (len(want.inputs) == len(got.inputs)
                    and all(self.fits(actual, expected) for expected, actual in zip(want.inputs, got.inputs))
                    and self.fits(want.output, got.output))
        if isinstance(want, Product) and isinstance(got, Product):
            if any(want.labels) and any(got.labels) and want.labels != got.labels:
                return False
            return len(want.fields) == len(got.fields) and all(
                self.fits(x, y) for x, y in zip(want.fields, got.fields))
        while got in self.classes:
            got = self.classes[got].parent
            if want == got:
                return True
        return False

    def finish_arguments(self):
        if self.pending_news:
            self.fail(next(iter(self.pending_news.values())), "new(...) requires a known class type")

    def require(self, node, want, got):
        if isinstance(got, PendingNew):
            got = self.contextual_new(got.node, want, got.args)

        if want == "nat" and got == "int":
            raw = list(node.words())
            if len(raw) == 1 and raw[0].isdigit():
                return
        if has_callback(want) and has_callback(got):
            self.check_callback_types(node, want, got)
        if not self.fits(want, got):
            self.fail(node, f"expected {want}, got {got}")
        if node.kind == "expr" and want != got and (want in CONVERSIONS or isinstance(want, (Product, Applied))):
            self.vm.coercions[id(node)] = want

    def check_callback_types(self, node, want, got):
        # Validate the constraint before a type annotation hides an open input.
        if isinstance(want, Signature) and isinstance(got, Signature):
            resolved = self.resolve_builtins(node, got, want.inputs)
            if not self.fits(want, resolved):
                self.fail(node, f"expected {want}, got {resolved}")
        elif isinstance(want, Applied) and isinstance(got, Applied):
            self.check_callback_types(node, want.item, got.item)
        elif isinstance(want, Product) and isinstance(got, Product):
            for d, a in zip(want.fields, got.fields):
                self.check_callback_types(node, d, a)
        elif isinstance(want, Nominal) and isinstance(got, Nominal) and want.name == got.name:
            for d, a in zip(want.args, got.args):
                self.check_callback_types(node, d, a)

    def builtin_result(self, node, key, typ):
        if key == "abs":
            self.numeric(node, typ)
            return typ
        if key == "int":
            source = self.int_source(typ)
            if source is not None and source != "String" and source not in NUMERIC:
                self.fail(node, f"{typ} cannot be used as a number")
            return "int"
        if typ == "void":
            self.fail(node, "cannot print a void result")
        return "void"

    def int_source(self, typ):
        seen = set()
        while typ in self.vm.aliases:
            if typ in seen:
                self.fail(self.vm.aliases[typ], f"cyclic distinct type {typ}")
            seen.add(typ)
            typ = typename(self.vm.aliases[typ].get("type"))
        return typ

    def resolve_builtins(self, node, sig, inputs):
        # Built-ins such as abs(_) have an input-dependent result. Their origin
        # travels with the signature through projections, joins and substitution.
        if len(inputs) != 1 or len(sig.inputs) != 1:
            return sig
        source = sig.inputs[0] or inputs[0]
        if source is None:
            return sig
        results = [self.builtin_result(node, fn.parts[0], source)
                   for fn in sig.targets() if fn.kind == "builtin"]
        if not results:
            return sig
        output = results[0]
        for result in results[1:]:
            output = self.join(node, output, result)
        if sig.output is not None:
            if not self.fits(sig.output, output):
                self.fail(node, f"expected {sig.output}, got {output}")
            output = sig.output
        return Signature((source,), output, sig.target, sig.alternatives)

    def numeric(self, node, typ, integer=False):
        if not self.fits("int" if integer else "real", typ):
            expected = "an integer" if integer else "a number"
            self.fail(node, f"expected {expected}, got {typ}")

    def join(self, node, left, right):
        if left is None or right is None:
            return None
        if isinstance(left, Applied) and isinstance(right, Applied) and left.name == right.name == "array":
            length = left.length if left.length == right.length else None
            item = left.item if right.item is None else right.item if left.item is None else self.join(node, left.item, right.item)
            return Applied("array", item, length)
        if left in NUMERIC and right in NUMERIC and left != right:
            return result_type(left, right)
        if isinstance(left, Signature) and isinstance(right, Signature):
            # A concrete arm constrains an open built-in in either order.
            left = self.resolve_builtins(node, left, right.inputs)
            right = self.resolve_builtins(node, right, left.inputs)
        if self.fits(left, right):
            common = left
        elif self.fits(right, left):
            common = right
        else:
            self.fail(node, f"incompatible branches: {left} and {right}")
        # Structural equality of function types does not prove identical effects.
        if isinstance(common, Signature):
            return callable_origins(common, right if common is left else left, merge=True)
        if isinstance(common, Nominal):
            left = self.as_base(left, common.name)
            right = self.as_base(right, common.name)
            return Nominal(common.name, tuple(
                b if a is None else a if b is None else self.join(node, a, b)
                for a, b in zip(left.args, right.args)))
        if isinstance(common, Applied):
            return Applied(common.name, self.join(node, left.item, right.item))
        if isinstance(common, Product):
            return Product(tuple(self.join(node, a, b) for a, b in zip(left.fields, right.fields)),
                           common.labels)
        return common

    def check_type_uses(self, node, scope=frozenset(), parent=None):
        if params := node.get("typeParams"):
            scope = scope.union(params.parts[1:-1:2])
        if node.kind == "type" and len(node.parts) > 1:
            self.fail(node, "union types are not implemented")
        if node.kind == "namedType":
            name = node.parts[0]
            args = node.all("typeArg")
            if name in self.variables:
                expected = len(self.variables[name])
                if len(args) != expected and not (parent == "creation" and not args):
                    self.fail(node, f"{name} expects {expected} type arguments")
                for arg in args:
                    typ = typename(arg.get("type"))
                    if not arg.get("type") or typ is None:
                        self.fail(node, f"unsupported type argument to {name}")
                    if (isinstance(typ, str) and typ not in self.variables and typ not in scope
                            and typ not in self.vm.aliases and typ not in NUMERIC
                            and typ not in ("String", "bool", "Failure", "Self", "Json", "Random", *std.CONSTRUCTORS)):
                        self.fail(arg, f"unknown type argument {typ}")
            elif name in ("Array", "Task", "Running", "Sequence", "Stream"):
                if not args:
                    self.fail(node, f"{name} requires a type argument")
                typename(node)
            elif name == "Comparable" and parent == "contracts":
                if len(args) != 1 or not args[0].get("type"):
                    self.fail(node, "Comparable requires a type argument")
            elif args:
                self.fail(node, f"unknown generic type {name}")
            elif name not in scope and name not in self.vm.aliases and name not in NUMERIC | {"String", "bool", "Failure", "Range", "Json", "Random", *std.CONSTRUCTORS}:
                self.fail(node, f"unknown type {name}")
        for part in node.parts:
            if isinstance(part, Node):
                self.check_type_uses(part, scope, node.kind)

    def run(self, root):
        for decl in root.parts:
            d = decl.parts[-1]
            if d.kind in ("classDecl", "enumDecl"):
                name = d.parts[1]
                params = d.get("typeParams")
                keys = tuple(params.parts[1:-1:2]) if params else ()
                if name in ("Range", "Random", "Json", "Sequence", "Stream", *std.CONSTRUCTORS) or name in self.variables or len(keys) != len(set(keys)):
                    self.fail(d, f"duplicate type or type parameter in {name}")
                self.variables[name] = keys
            for v in d.all("variant"):
                tag = v.parts[0]
                self.cases[tag] = [typename(t) for t in v.all("type")]
                if not self.cases[tag]:
                    self.globals[tag] = self.instance(d.parts[1], {})
            if d.kind == "classDecl":
                name = d.parts[1]
                primary = d.get("primary")
                if primary:
                    for arg in primary.all("fieldParam"):
                        if arg.get("access"):
                            p = arg.get("parameter")
                            self.fields[name, p.parts[1]] = typename(p.get("type"))
                for m in d.all("member"):
                    if f := m.get("field"):
                        self.fields[name, f.parts[1]] = typename(f.get("type"))
        self.check_type_uses(root)
        main = self.vm.functions.get("main")
        if main and (main.get("typeParams") or main.get("parameters").all("parameter")):
            self.fail(main, "main must have no arguments or type parameters")
        names = set()
        for decl in root.parts:
            if c := decl.get("constant") or decl.get("binding"):
                self.binding(c, self.globals, names)
        for name, alias in self.vm.aliases.items():
            seen = {name}
            typ = typename(alias.get("type"))
            current = typ
            while current in self.vm.aliases:
                if current in seen:
                    self.fail(alias, f"cyclic distinct type {name}")
                seen.add(current)
                current = typename(self.vm.aliases[current].get("type"))
            self.conditions(alias, {**self.globals, "value": typ})
        for group in self.vm.groups.values():
            for fn in group:
                self.function(fn, self.globals)
        for name, d in self.vm.objects.decls.items():
            self.owner = name
            layout = self.classes[name]
            self.generic = set(self.variables[name])
            this = self.instance(name, {k: k for k in self.generic})
            parent = self.as_base(this, layout.parent) if layout.parent else None
            env = {**self.globals, "this": this, "super": parent}
            for k, (owner, mode) in layout.fields.items():
                if owner != name and mode == "private":
                    continue
                if owner != name and mode in ("internal", "package") and self.vm.project:
                    try:
                        self.package_access(d, owner, mode)
                    except StaticError:
                        continue
                env[k] = substitute(self.fields[owner, k], self.owner_bindings(this, owner))
            init = self.globals.copy()
            if primary := d.get("primary"):
                self.params([p.get("parameter") for p in primary.all("fieldParam")], init)
            if layout.parent:
                self.construct(d, layout.parent, init)
                for key, (origin, _) in layout.fields.items():
                    if origin != name and key in env:
                        init.setdefault(key, env[key])
            for member in d.all("member"):
                if f := member.get("function"):
                    self.check_override(this, f)
                    self.function(f, env)
                if ctor := member.get("constructor"):
                    self.check_constructor(ctor, d, env)
                if field := member.get("field"):
                    if expr := field.get("expr"):
                        expected = typename(field.get("type"))
                        self.require(expr, expected, self.infer(expr, init, expected))
                        init.setdefault(field.parts[1], expected)
                    elif d.get("primary") or not self.vm.objects.constructors[name]:
                        self.fail(field, f"uninitialized field {field.parts[1]} in primary constructor"
                                  if d.get("primary") else f"uninitialized field {field.parts[1]}")
                    self.conditions(field, env)
                self.conditions(member, env)
            self.check_delegations(name)
        self.owner = None
        self.generic = set()

    def check_delegations(self, name):
        objects = self.vm.objects
        done = set()
        for ctor in objects.constructors[name]:
            path = set()
            while id(ctor) not in done and id(ctor) in objects.delegations:
                if id(ctor) in path:
                    self.fail(ctor, f"cyclic constructor delegation in {name}")
                path.add(id(ctor))
                call = objects.delegations[id(ctor)]
                ctor = objects.selected_ctors[id(call)]
            done.update(path)

    def check_constructor(self, ctor, decl, env):
        # Every constructor must initialize its own fields exactly once.
        local = self.globals.copy()
        self.params(ctor.get("parameters").all("parameter"), local)
        for rule in ctor.get("contracts").all("contract"):
            if "return" in rule.words():
                self.fail(rule, "constructor postcondition")
            self.condition(rule, local)
        statements = ctor.get("block").all("statement")
        if len(statements) == 1 and statements[0].get("expr") is statements[0].parts[0]:
            call = unwrap(statements[0].get("expr"))
            if (call.kind == "postfix" and len(call.parts) == 2 and call.get("arguments")
                    and tuple(call.parts[0].words()) == ("this",)):
                self.construct(call, self.owner, local, self.variables[self.owner])
                self.vm.objects.delegations[id(ctor)] = call
                return
        if decl.get("primary"):
            self.fail(ctor, "secondary constructor must delegate with this(...)")
        missing = set()
        for member in decl.all("member"):
            field = member.get("field")
            if field and not field.get("expr"):
                missing.add(field.parts[1])
        for key in self.classes[self.owner].fields.keys() - missing:
            if key in env:
                local.setdefault(key, env[key])
        for stmt in statements:
            if stmt.parts[0] != "this":
                self.fail(stmt, "constructor requires this.field assignments")
            key = stmt.parts[2]
            if key not in missing:
                self.fail(stmt, f"invalid initialization of {key}")
            expr = stmt.get("expr")
            self.require(expr, env[key], self.infer(expr, local, env[key]))
            missing.remove(key)
            if key in env:
                local.setdefault(key, env[key])
        if missing:
            self.fail(ctor, f"uninitialized fields of {self.owner}: {sorted(missing)}")

    def check_override(self, this, fn):
        def shape(method, mapping):
            generics = method.get("typeParams")
            params = []
            for param in method.get("parameters").all("parameter"):
                default = param.get("expr")
                params.append((param.parts[1], substitute(typename(param.get("type")), mapping),
                               tuple(default.words()) if default else ()))
            return (generics.parts if generics else []), params

        for owner, previous in self.vm.objects.parents.get(id(fn), ()):
            mapping = self.owner_bindings(this, owner)
            if shape(previous, mapping) != shape(fn, {}):
                self.fail(fn, f"incompatible parameters for {fn.parts[1]}")
            expected = substitute(typename(previous.get("type")), mapping)
            actual = typename(fn.get("type"))
            if expected is None or actual is None:
                self.fail(fn, "unsupported override return type")
            if expected != actual and not (base(expected) in self.classes and
                    base(actual) in self.classes and self.fits(expected, actual)):
                self.fail(fn, f"incompatible override return: expected {expected}, got {actual}")

    def params(self, params, env):
        seen = set()
        optional = False
        for p in params:
            key = p.parts[1]
            if key in seen:
                self.fail(p, f"duplicate parameter {key}")
            seen.add(key)
            typ = typename(p.get("type"))
            if default := p.get("expr"):
                optional = True
                self.require(default, typ, self.infer(default, env, typ))
            elif optional:
                self.fail(p, "required parameter after default")
            env[key] = typ

    def function(self, fn, scope):
        env = scope.copy()
        tp = fn.get("typeParams")
        outer = self.generic
        keys = tuple(tp.parts[1:-1:2]) if tp else ()
        self.generic = outer.union(keys)
        if len(self.generic) != len(outer) + len(keys):
            self.fail(tp, "duplicate type parameter")
        outer_bounds = self.comparable
        self.comparable = outer_bounds.copy()
        contracts = fn.get("contracts").parts
        for i, entry in enumerate(contracts):
            if entry != ":":
                continue
            var, bound = contracts[i-1], contracts[i+1]
            if (var not in keys or bound.parts[0] != "Comparable" or not bound.all("typeArg")
                    or typename(bound.all("typeArg")[0].get("type")) != var):
                self.fail(bound, "expected a type parameter T constrained by Comparable<T>")
            self.comparable.add(var)
        self.params(fn.get("parameters").all("parameter"), env)
        result = typename(fn.get("type"))
        if result == "Self":
            if not self.owner:
                self.fail(fn, "Self requires a receiver")
            result = env["this"]
        for c in fn.get("contracts").all("contract"):
            if result == "void" and "return" in c.words():
                self.fail(c, "void has no return value")
            self.condition(c, {**env, "return": result})
        if not self.vm.objects.is_abstract(fn):
            if expr := fn.get("expr"):
                self.require(expr, result, self.infer(expr, env, result))
            elif not self.block(fn.get("block"), env, result) and result != "void":
                self.fail(fn, f"missing return of {result}")
        self.generic = outer
        self.comparable = outer_bounds

    def condition(self, c, env):
        expr = c.get("expr")
        self.require(expr, "bool", self.infer(expr, env))

    def conditions(self, node, env):
        for c in node.all("condition"):
            self.condition(c, env)

    def binding(self, node, env, names):
        expr = node.get("expr")
        typ = None
        if node.get("type"):
            target = unwrap(node.get("type"))
            if target.kind == "simpleType" and target.parts[0] == "typeOf":
                typ = self.infer(target.get("expr"), env)
                if typ == "void" or (typ is None and not self.pending_lambda):
                    self.fail(target, "typeOf requires a known value type")
            else:
                typ = typename(node.get("type"))
        got = self.infer(expr, env, typ)
        if got == "void" and node.kind == "constant":
            self.fail(expr, "void expression or output in const")
        if got == "void":
            self.fail(expr, "cannot bind void")
        if unpack := node.get("unpack"):
            keys = [x.parts[0] for x in unpack.all("slot")]
            items = got.fields if isinstance(got, Product) else [None] * len(keys)
            if len(keys) != len(items) or got is not None and not isinstance(got, Product):
                self.fail(unpack, "tuple arity mismatch")
        else:
            keys = [node.parts[node.parts.index("=")-1]]
            if node.get("type"):
                if isinstance(typ, Product):
                    self.vm.tuple_types[id(node)] = typ
                if isinstance(typ, Signature) and isinstance(got, Candidates):
                    got = self.select_value(expr, got, typ.inputs)
                if isinstance(typ, Signature) and unwrap(expr).kind == "lambda":
                    got = self.lambda_type(unwrap(expr), env, typ.inputs)
                self.require(expr, typ, got)
                got = callable_origins(typ, got)
            items = [got]
        # Resolve partial-call metadata in the initializer's scope, before shadowing.
        partial = None
        if not node.get("unpack"):
            value = unwrap(expr)
            while value.kind == "group" and len(value.parts) == 3:
                value = unwrap(value.parts[1])
            if value.kind == "nameUse":
                partial = env.get(("@partial", value.parts[0]))
            elif value.kind in ("postfix", "creation", "genericCall") and isinstance(value.parts[-1], Node):
                call = self.calls.get(id(value.parts[-1] if value.kind == "postfix" else value))
                if call and any(x is None for _, (x, _) in call[1]):
                    partial = call
        for key, typ in zip(keys, items):
            if key == "_":
                continue
            if key in names or (env is self.globals and (key in self.vm.functions or key in self.vm.tags)):
                self.fail(node, f"duplicate binding {key}")
            names.add(key)
            env[key] = typ
            env.pop(("@partial", key), None)
            if partial is not None and not (isinstance(typ, Signature) and
                                            any(t.kind == "builtin" for t in typ.targets())):
                env["@partial", key] = partial
        self.conditions(node, env)

    def field(self, node, receiver, key):
        if base(receiver) not in self.classes:
            return None
        fields = self.classes[base(receiver)].fields
        if key not in fields:
            self.fail(node, f"unknown field {receiver}.{key}")
        owner, visibility = fields[key]
        self.package_access(node, owner, visibility)
        self.vm.objects.visible(owner, visibility, self.owner)
        return substitute(self.fields[owner, key], self.owner_bindings(receiver, owner))

    def element(self, node, seq):
        if seq is None:
            return None
        if seq == "String":
            return "String"
        if isinstance(seq, Applied) and seq.name in ("array", "range"):
            return seq.item
        if isinstance(seq, Nominal) and seq.name in ("Map", "Set"):
            return seq.args[0]
        self.fail(node, f"expected iterable, got {seq}")

    def block(self, block, env, result):
        names = set()
        returned = False
        for stmt in block.all("statement"):
            if fn := stmt.get("function"):
                key = fn.parts[1]
                if key in names:
                    self.fail(fn, f"duplicate binding {key}")
                names.add(key)
                env[key] = signature(fn)
                env.pop(("@partial", key), None)
                self.local_functions[id(fn)] = fn
                self.function(fn, env)
            elif binding := stmt.get("binding") or stmt.get("constant"):
                self.binding(binding, env, names)
            elif loop := stmt.get("loopStmt"):
                states = loop.all("loopState")
                for state in states:
                    self.binding(state, env, names)
                    key = state.parts[1]
                    if key == "_":
                        self.fail(state, "loop state must have a name")
                    typ = env[key]
                    if isinstance(typ, Applied) and typ.name == "array":
                        length = getattr(typename(state.get("type")), "length", None) if state.get("type") else None
                        env[key] = typ = Applied("array", typ.item, length)
                    if typ is None or has_callback(typ) or "?" in str(typ):
                        self.fail(state, "loop state requires a concrete data type")
                    self.vm.loop_types[id(state)] = typ
                self.condition(loop, env)
                body = loop.get("loopBody")
                local = env.copy()
                if self.block(body, local, result):
                    self.fail(body, "loop body must reach continue")
                updates = body.all("expr")
                if len(updates) != len(states):
                    self.fail(body, "continue must provide every loop state")
                for state, expr in zip(states, updates):
                    want = env[state.parts[1]]
                    self.require(expr, want, self.infer(expr, local, want))
            elif loop := stmt.get("foreachStmt"):
                seq = self.infer(loop.get("expr"), env)
                if isinstance(seq, Applied) and seq.name == "Sequence":
                    typ = seq.item
                    self.lazy_forces.add(id(loop))
                else:
                    typ = self.element(loop, seq)
                if loop.get("type"):
                    declared = typename(loop.get("type"))
                    self.require(loop, declared, typ)
                    typ = declared
                self.block(loop.get("block"), {**env, loop.parts[3]: typ}, result)
            elif stmt.parts[0] == "return":
                expr = stmt.get("expr")
                typ = self.infer(expr, env, None if isinstance(result, list) else result) if expr else "void"
                if isinstance(result, list):
                    result.append(typ)
                else:
                    self.require(stmt, result, typ)
                returned = True
            elif expr := stmt.get("expr"):
                value = self.infer(expr, env)
                if stmt.parts[0] == "this":
                    self.fail(stmt, "this.field assignment is only allowed during construction")
                elif stmt.parts[0] != "_" and value not in (None, "void"):
                    self.fail(stmt, "discard non-void result with _ =")
        return returned

    def arguments(self, node, env):
        args = []
        if node:
            for part in node.parts:
                if isinstance(part, Node):
                    for a in part.all("arg") + part.all("namedArg"):
                        expr = a.get("expr")
                        key = a.parts[0] if a.kind == "namedArg" else None
                        arg = unwrap(expr) if expr else None
                        if arg and arg.kind == "creation" and not arg.get("namedType"):
                            # Check inner expressions once, before testing overload candidates.
                            typ = PendingNew(arg, self.arguments(arg.get("arguments"), env))
                            self.pending_news[id(arg)] = arg
                        else:
                            typ = self.infer(expr, env) if expr else None
                        if "..." not in a.parts:
                            args.append((key, (expr, typ)))
                        elif isinstance(typ, Product):
                            args.extend((None, (expr, t)) for t in typ.fields)
                        elif isinstance(typ, Applied) and typ.name == "array" and typ.length is not None:
                            if typ.length > 65536:
                                self.fail(a, "too many arguments to expand")
                            args.extend((None, (expr, typ.item)) for _ in range(typ.length))
                        else:
                            self.fail(a, "argument spread requires a statically known array or tuple length")
        return args

    def validate(self, node, name, params, args, mapping):
        keys = [p.parts[1] for p in params]
        self.vm.offset = node.offset
        given = self.vm.bind_args(name, keys, args)
        for p, key in zip(params, keys):
            if key not in given:
                if not p.get("expr"):
                    self.fail(node, f"missing argument {key} to {name}")
                continue
            arg, got = given[key]
            if arg:
                self.require(arg, substitute(typename(p.get("type")), mapping), got)

    def construct(self, node, name, env, explicit=()):
        args = self.arguments(node.get("arguments"), env)
        return self.construct_args(node, name, args, explicit)

    def contextual_new(self, node, expected, args):
        name = base(expected)
        if name not in self.classes and name not in ("Map", "Set", "Random", *std.CONSTRUCTORS):
            self.fail(node, "new(...) requires a known class type")
        names = self.vm.objects.creation_names
        if names.get(id(node), name) != name:
            self.fail(node, "conflicting new(...) targets in a shared expression")
        names[id(node)] = name
        self.pending_news.pop(id(node), None)
        explicit = expected.args if isinstance(expected, Nominal) else ()
        resolved = self.construct_args(node, name, args, explicit)
        self.expr_types[id(node)] = resolved
        return resolved

    def construct_args(self, node, name, args, explicit):
        self.accessible(node, name)
        if name in std.CONSTRUCTORS:
            self.native_call(node, name, args, std.CONSTRUCTORS[name])
            return name
        if name == "Random":
            self.native_call(node, name, args, ("int",))
            return "Random"
        if name in ("Map", "Set"):
            if named := node.get("namedType"):
                explicit = tuple(typename(t.get("type")) for t in named.all("typeArg"))
            typ = collection_type(name, args, explicit)
            if not typ:
                self.fail(node, f"{name} requires type arguments or a typed source array")
            item = typ.args[0] if name == "Set" else Product(typ.args)
            self.native_call(node, name, args, (Applied("array", item),) if args else ())
            return typ
        decl = self.vm.objects.decls.get(name)
        if not decl:
            self.fail(node, f"unknown class {name}")
        if node.kind == "creation" and name in self.vm.objects.abstract:
            self.fail(node, f"cannot instantiate abstract type {name}")
        params = []
        if named := node.get("namedType"):
            explicit = tuple(typename(t.get("type")) for t in named.all("typeArg"))
        if any(expr is None for _, (expr, _) in args) and (node.kind != "creation" or not named):
            self.fail(node, "constructor delegation and new(...) require complete arguments")
        target = decl
        ctors = self.vm.objects.constructors[name]
        if ctors:
            from overloads import choose, inputs
            target = ctors[0] if len(ctors) == 1 else choose(self, node, name, ctors, args, explicit)
            if target is None:
                self.fail(node, f"ambiguous constructor for {name}")
            self.remember(self.vm.objects.selected_ctors, node, target)
            params = inputs(target)
        self.calls[id(node)] = (target, args)
        fields = [p.parts[1] for p in params]
        given = self.vm.bind_args(name, fields, args)
        patterns = [(p.parts[1], typename(p.get("type"))) for p in params]
        mapping = self.infer_arguments(node, name, explicit, patterns, given)
        if len(mapping) < len(self.variables[name]):
            self.fail(node, f"cannot infer type arguments for {name}")
        self.validate(node, name, params, args, mapping)
        return self.instance(name, mapping) if all(x for _, (x, _) in args) else None

    def infer_arguments(self, node, name, explicit, patterns, given):
        keys = self.variables[name]
        if explicit and len(keys) != len(explicit):
            self.fail(node, f"{name} expects {len(keys)} type arguments")
        mapping = dict(zip(keys, explicit))
        pairs = ((pattern, given[key][1]) for key, pattern in patterns if key in given)
        self.solve_arguments(node, pairs, keys, mapping)
        return mapping

    def lambda_type(self, node, env, expected=()):
        params = [(node.parts[0], None)] if node.parts[0] != "(" else [
            (p.parts[-1], typename(p.get("type")) if p.get("type") else None)
            for p in node.all("lambdaArg")]
        if len({key for key, _ in params}) != len(params):
            self.fail(node, "duplicate lambda parameter")
        # A nested lambda can first be visited while outer parameter types are pending.
        # Refresh its lexical snapshot only at the definition, never at a call site.
        if not expected or id(node) not in self.lambda_scopes:
            self.lambda_scopes[id(node)] = env.copy()
        local = self.lambda_scopes[id(node)].copy()
        inputs = []
        for i, (key, declared) in enumerate(params):
            inferred = expected[i] if i < len(expected) else None
            local.pop(("@partial", key), None)
            local[key] = declared or inferred
            inputs.append(local[key])
        body = node.get("expr")
        previous = self.pending_lambda
        self.pending_lambda = previous or (not expected and None in inputs)
        if body:
            output = self.infer(body, local)
        else:
            returns = []
            if not self.block(node.get("block"), local, returns):
                returns.append("void")
            output = returns[0]
            for other in returns[1:]:
                output = self.join(node, output, other)
        self.pending_lambda = previous
        return Signature(tuple(inputs), output, node)

    def solve_arguments(self, node, pairs, variables, mapping):
        # Gather independent evidence for each inferred variable. Explicit
        # arguments, including fixed lengths, remain binding throughout.
        inferred = set(variables) - mapping.keys()
        for pattern, actual in sorted(pairs, key=lambda pair: isinstance(pair[1], PendingNew)):
            self.solve(node, pattern, actual, variables, mapping, inferred)

    def solve(self, node, pattern, actual, variables, mapping, inferred=()):
        if isinstance(actual, PendingNew):
            # A formal Box<T> supplies the class even when T is not yet known.
            unknown = {k: None for k in variables if k not in mapping}
            if not isinstance(pattern, Nominal) or substitute(pattern, unknown) == pattern:
                return
            from overloads import probe_new
            actual = probe_new(self, actual, pattern.name)
        if actual is None:
            return
        if pattern in variables:
            if pattern in mapping:
                if pattern in inferred:
                    mapping[pattern] = refine_evidence(mapping[pattern], actual)
                mapping[pattern] = callable_origins(mapping[pattern], actual, merge=True)
            else:
                mapping[pattern] = actual
        elif isinstance(pattern, Nominal):
            projected = self.as_base(actual, pattern.name)
            if isinstance(projected, Nominal):
                for a, b in zip(pattern.args, projected.args):
                    self.solve(node, a, b, variables, mapping, inferred)
        elif isinstance(pattern, Applied) and isinstance(actual, Applied):
            self.solve(node, pattern.item, actual.item, variables, mapping, inferred)
        elif isinstance(pattern, Product) and isinstance(actual, Product):
            for a, b in zip(pattern.fields, actual.fields):
                self.solve(node, a, b, variables, mapping, inferred)
        elif isinstance(pattern, Signature) and isinstance(actual, Signature):
            for a, b in zip(pattern.inputs, actual.inputs):
                self.solve(node, a, b, variables, mapping, inferred)
            self.solve(node, pattern.output, actual.output, variables, mapping, inferred)

    def specialize(self, node, fn, args, env, explicit, outer=None):
        tp = fn.get("typeParams")
        variables = tuple(tp.parts[1:-1:2]) if tp else ()
        if explicit and len(explicit) != len(variables):
            self.fail(node, f"expected {len(variables)} type arguments, got {len(explicit)}")
        mapping = dict(outer or {})
        mapping.update(zip(variables, explicit))
        params = fn.get("parameters").all("parameter")
        names = [p.parts[1] for p in params]
        given = self.vm.bind_args(fn.parts[1], names, args)
        pairs = []
        for p in params:
            key = p.parts[1]
            if key not in given:
                if not p.get("expr"):
                    self.fail(node, f"missing argument {key} to {fn.parts[1]}")
                continue
            expr, actual = given[key]
            want = substitute(typename(p.get("type")), outer or {})
            pairs.append((key, expr, want, actual))
        # Collect constraints from ordinary arguments before contextualizing lambdas.
        ordinary = ((want, actual) for _, expr, want, actual in pairs if expr and not isinstance(want, Signature))
        self.solve_arguments(node, ordinary, variables, mapping)
        checked = []
        contextual = {}
        for key, expr, want, actual in pairs:
            if not expr:
                continue
            if isinstance(want, Signature):
                expected = tuple(substitute(t, mapping) if t not in variables or t in mapping
                                 else None for t in want.inputs)
                if isinstance(actual, Candidates):
                    actual = self.select_value(expr, actual, expected)
                origin = actual.target if isinstance(actual, Signature) else None
                if origin and origin.kind == "shift" and len(expected) == 1:
                    actual = self.composition(origin, env, expected[0])
                elif origin and origin.kind == "lambda":
                    actual = self.lambda_type(origin, env, expected)
                elif origin and origin.get("typeParams"):
                    # The callback has its own type variables, independent of the caller's.
                    inner = tuple(origin.get("typeParams").parts[1:-1:2])
                    resolved = {}
                    for param, arg in zip(actual.inputs, expected):
                        self.solve(expr, param, arg, inner, resolved)
                    if set(inner) - resolved.keys():
                        self.fail(expr, "cannot infer generic callback")
                    self.check_bounds(expr, origin, resolved)
                    self.type_arguments[id(expr)] = resolved
                    actual = substitute(actual, resolved)
                if isinstance(actual, Signature):
                    actual = self.resolve_builtins(expr, actual, expected)
                    contextual[key] = actual
                self.solve(node, want, actual, variables, mapping)
            checked.append((expr, want, actual))
        for expr, want, actual in checked:
            self.require(expr, substitute(want, mapping), actual)
        if contextual:
            # Keep the resolved callbacks on this invocation, including the
            # binding site of a partial. Nested calls can reuse parameter names.
            typed = [(key, (expr, contextual.get(key or names[i], typ)))
                     for i, (key, (expr, typ)) in enumerate(args)]
            self.calls[id(node)] = (fn, typed)
        self.check_bounds(node, fn, mapping)
        holes = []
        for i, (key, (expr, _)) in enumerate(args):
            if expr is None:
                param = params[names.index(key) if key else i]
                holes.append(substitute(typename(param.get("type")), mapping))
        missing = set(variables) - mapping.keys()
        if missing:
            self.fail(node, "cannot infer type argument " + ", ".join(sorted(missing)))
        if variables:
            self.type_arguments[id(node)] = {k: mapping[k] for k in variables}
        result = substitute(typename(fn.get("type")), mapping)
        if holes:
            # The remaining inputs are already specialized. Retain fixed
            # arguments for effectOf without re-instantiating the full function.
            return Signature(tuple(holes), result, Node("bound", [fn, node], node.offset))
        return result

    def check_bounds(self, node, fn, mapping):
        contracts = fn.get("contracts").parts
        for i, entry in enumerate(contracts):
            if entry == ":":
                var, bound = contracts[i-1:i+2:2]
                concrete = mapping.get(var)
                if bound.parts[0] != "Comparable":
                    self.fail(bound, "unsupported type constraint " + bound.parts[0])
                if concrete is not None and concrete not in NUMERIC | {"String"} | self.comparable:
                    self.fail(node, f"{concrete} does not satisfy Comparable")

    def invoke_value(self, node, sig, args):
        if len(args) != len(sig.inputs) or any(k for k, _ in args):
            self.fail(node, "callback arity or named argument mismatch")
        for (_, (expr, actual)), expected in zip(args, sig.inputs):
            if not expr:
                self.fail(node, "cannot partially bind this function value")
            self.require(expr, expected, actual)
        sig = self.resolve_builtins(node, sig, tuple(t for _, (_, t) in args))
        self.calls[id(node)] = (sig.alternatives or sig.target, args)
        return sig.output

    def record_selection(self, node, fn):
        self.remember(self.vm.selected, node, fn)

    def remember(self, table, node, fn):
        # A shared lambda body has one dispatch table, even when checked repeatedly.
        if table.get(id(node), fn) is not fn:
            self.fail(node, "conflicting overloads in a shared expression")
        table[id(node)] = fn

    def select_value(self, expr, group, inputs):
        from overloads import choose
        if group.fixed and any(x is not None for _, (x, _) in group.fixed):
            self.fail(expr, "call partially fixed overloads directly")
        args = [(None, (expr, t)) for t in inputs]
        candidates = [fn for fn in self.vm.groups[group.name] if len(signature(fn).inputs) == len(inputs)]
        fn = choose(self, expr, group.name, candidates, args)
        self.record_selection(expr, fn)
        return signature(fn)

    def callback(self, node, sig, inputs, env):
        if isinstance(sig, Candidates):
            sig = self.select_value(node, sig, inputs)
        if not isinstance(sig, Signature) or len(sig.inputs) != len(inputs):
            self.fail(node, f"expected callback with {len(inputs)} arguments")
        origin = sig.target
        if origin and origin.kind == "lambda":
            sig = self.lambda_type(origin, env, inputs)
        elif origin and origin.kind == "shift":
            sig = self.composition(origin, env, inputs[0])
        elif origin and origin.get("typeParams"):
            keys = tuple(origin.get("typeParams").parts[1:-1:2])
            mapping = {}
            for formal, actual in zip(sig.inputs, inputs):
                self.solve(node, formal, actual, keys, mapping)
            if set(keys) - mapping.keys():
                self.fail(node, "cannot infer generic callback")
            self.check_bounds(node, origin, mapping)
            self.type_arguments[id(node)] = mapping
            sig = substitute(sig, mapping)
        for want, got in zip(sig.inputs, inputs):
            self.require(node, want, got)
        return self.resolve_builtins(node, sig, inputs)

    def composition(self, node, env, initial=None):
        # Recontextualizing a lambda must not rebind captured names at the call site.
        scope = self.composition_scopes.setdefault(id(node), env.copy())
        stages = []
        for expr in node.parts[::2]:
            sig = self.infer(expr, scope)
            expected = stages[-1][1].output if stages else initial
            if expected == "void":
                self.fail(expr, "cannot pass void to the next function")
            if (expected is None and isinstance(sig, Signature) and len(sig.inputs) == 1
                    and sig.target and sig.target.get("typeParams")):
                sig = Signature((None,), None, sig.target)
            else:
                sig = self.callback(expr, sig, (expected,), scope)
            stages.append((expr, sig))
        self.callbacks[id(node)] = stages
        return Signature(stages[0][1].inputs, stages[-1][1].output, node)

    def array_call(self, node, key, args, env):
        seeded = key in ("fold", "scan")
        arity = 3 if seeded else 2
        if len(args) != arity or any(k or not expr for k, (expr, _) in args):
            self.fail(node, f"{key} requires {arity} positional arguments")
        seq = args[0][1][1]
        if not isinstance(seq, Applied) or seq.name != "array":
            self.fail(node, f"{key} requires an array")
        expr, sig = args[-1][1]
        inputs = (args[1][1][1], seq.item) if seeded else (seq.item,)
        if key == "mapIndexed":
            inputs = ("int", seq.item)
        sig = self.callback(expr, sig, inputs, env)
        self.callbacks[id(node)] = [(expr, sig)]
        if sig.output == "void":
            self.fail(expr, f"{key} callback cannot return void")
        if key in ("parallelMap", "parallelFilter"):
            self.restricted_callbacks[id(node)] = (node, key)
            if self.pending_lambda and (seq.item is None or sig.output is None):
                return None
            if seq.item is None or sig.output is None:
                self.fail(expr, f"{key} requires known element and result types")
            if key == "parallelFilter":
                self.require(expr, "bool", sig.output)
                return Applied("array", seq.item)
            return Applied("array", sig.output, seq.length)
        if key in ("sortedBy", "sortedByDescending"):
            if sig.output not in NUMERIC and sig.output != "String":
                self.fail(expr, f"{key} needs a numeric or String key")
            return seq
        if key == "uniqueBy":
            return Applied("array", seq.item)
        if key in ("groupBy", "countBy"):
            if sig.output is None or seq.item is None:
                self.fail(expr, f"{key} needs known key and element types")
            value = "int" if key == "countBy" else Applied("array", seq.item)
            return Nominal("Map", (sig.output, value))
        if key == "sumOf":
            if sig.output not in NUMERIC:
                self.fail(expr, "sumOf needs a numeric result")
            return self.aggregate_type(node, result_type(sig.output, sig.output))
        if key == "flatMap":
            if not isinstance(sig.output, Applied) or sig.output.name != "array":
                self.fail(expr, "flatMap callback must return an array")
            return Applied("array", sig.output.item)
        if key in ("filter", "any", "all", "count", "find", "partition", "takeWhile", "dropWhile"):
            self.require(expr, "bool", sig.output)
            if key == "find":
                return Nominal("Option", (seq.item,))
            if key == "partition":
                group = Applied("array", seq.item)
                return Product((group, group))
            if key in ("filter", "takeWhile", "dropWhile"):
                return Applied("array", seq.item)
            return "int" if key == "count" else "bool"
        if seeded:
            self.require(node, inputs[0], sig.output)
            if key == "scan":
                length = None if seq.length is None else seq.length + 1
                return Applied("array", inputs[0], length)
            return inputs[0]
        return Applied("array", sig.output, seq.length)

    def overloaded(self, node, key, args, env, explicit=()):
        self.accessible(node, key)
        from overloads import choose
        if self.pending_lambda and any(expr is not None and t is None for _, (expr, t) in args):
            self.calls[id(node)] = (None, args)
            return None
        fn = choose(self, node, key, self.vm.groups[key], args, explicit)
        if fn is None:
            # choose() has verified that all remaining overloads agree on fixed inputs.
            self.calls[id(node)] = (key, args)
            return Candidates(key, tuple(args))
        self.calls[id(node)] = (fn, args)
        self.record_selection(node, fn)
        return self.specialize(node, fn, args, env, explicit)

    def case_method(self, node, key, receiver, args, env):
        is_result = receiver.name == "Result"
        if key == "mapError" and not is_result:
            self.fail(node, "mapError requires Result")
        arity = 2 if is_result and key == "filter" else 1
        if len(args) != arity or any(label or not e for label, (e, _) in args):
            self.fail(node, f"{key} expects {arity} positional arguments")
        primary = receiver.args[0]
        error = receiver.args[1] if is_result else None
        item = error if key == "mapError" else primary
        expr, callback = args[0][1]
        sig = self.callback(expr, callback, (item,), env)
        self.callbacks[id(node)] = [(expr, sig)]
        self.vm.native[id(node)] = key
        out = sig.output
        if out == "void":
            self.fail(expr, f"{key} cannot return void")
        if key == "filter":
            self.require(expr, "bool", out)
            if is_result:
                other, got = args[1][1]
                self.require(other, error, got)
                error = got if error is None else callable_origins(error, got, merge=True)
                return Nominal("Result", (primary, error))
            return receiver
        if key == "mapError":
            return Nominal("Result", (primary, out))
        if key == "flatMap":
            if not isinstance(out, Nominal) or out.name != receiver.name:
                self.fail(expr, f"flatMap requires a {receiver.name} result")
            if is_result:
                got = out.args[1]
                if not self.fits(got, error) or not self.fits(error, got):
                    self.fail(expr, "flatMap error types must match")
                error = got if error is None else callable_origins(error, got, merge=True)
            out = out.args[0]
        return Nominal("Result", (out, error)) if is_result else opt(out)

    def random_call(self, node, name, args, seeded):
        if name == "nextInt":
            self.native_call(node, name, args, ("int", "int"))
            self.domain_checks.add(id(node))
            out = "int"
        else:
            seq = args[0][1][1] if args else None
            if not isinstance(seq, Applied) or seq.name != "array" or seq.item is None:
                self.fail(node, f"{name} needs a typed array")
            self.native_call(node, name, args, (seq,))
            out = opt(seq.item) if name == "choice" else seq
        if not seeded:
            self.calls[id(node)] = ("native.Random." + name, args)
        return Product((out, "Random")) if seeded else out

    def deferred_call(self, node, key, args, env, receiver):
        if any(label or not arg for label, (arg, _) in args):
            self.fail(node, f"{key} requires positional arguments")
        if self.pending_lambda:
            return None
        if key == "memoize":
            if len(args) not in (1, 2):
                self.fail(node, "memoize expects a function and optional capacity")
            expr, sig = args[0][1]
            if (not isinstance(sig, Signature) or None in sig.inputs or sig.output in (None, "void")
                    or sig.target and sig.target.get("typeParams")):
                self.fail(expr, "memoize requires a concrete function with known inputs and result")
            if len(args) == 2:
                self.require(args[1][1][0], "int", args[1][1][1])
                raw = "".join(args[1][1][0].words())
                if not raw.isdigit() or not raw.strip("0"):
                    self.domain_checks.add(id(node))
            result = sig
        else:
            if len(args) != (2 if receiver is None else 1):
                self.fail(node, f"wrong number of arguments to {key}")
            item = args[0][1][1] if receiver is None else receiver.item
            if item is None or item == "void" or isinstance(item, PendingNew):
                self.fail(node, f"{key} requires a known input type")
            expr, callback = args[-1][1]
            sig = self.callback(expr, callback, (item,), env)
            out = sig.output
            if out is None or out == "void":
                self.fail(expr, f"{key} needs a known callback result")
            if key == "generate":
                if not self.fits(item, out) or not self.fits(out, item):
                    self.fail(expr, f"generate step must preserve state type {item}")
                result = Applied("Stream", item)
            elif key == "unfold":
                pair = out.args[0] if isinstance(out, Nominal) and out.name == "Option" else None
                if not isinstance(pair, Product) or len(pair.fields) != 2:
                    self.fail(expr, "unfold expects Option<(value, nextState)>")
                state = pair.fields[1]
                if not self.fits(item, state) or not self.fits(state, item):
                    self.fail(expr, f"unfold step must preserve state type {item}")
                result = Applied("Stream", pair.fields[0])
            elif key in ("filter", "takeWhile"):
                self.require(expr, "bool", out)
                result = receiver
            elif key == "flatMap":
                if not isinstance(out, Applied) or out.name != "array" or out.item is None:
                    self.fail(expr, "flatMap requires a typed array result")
                result = Applied(receiver.name, out.item)
            else:
                result = Applied(receiver.name, out)
        self.vm.native[id(node)] = key
        self.callbacks[id(node)] = [(expr, sig)]
        self.restricted_callbacks[id(node)] = (node, key)
        return result

    def standard_call(self, node, key, args):
        inputs, out = {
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
        }[key]
        self.native_call(node, key, args, inputs)
        if key == "assertEqual" and any(t == "void" for _, (_, t) in args):
            self.fail(node, "assertEqual needs two values")
        if inputs == (None,):
            expr, got = args[0][1]
            if got == "void":
                self.fail(expr, f"{key} needs a value")
            if key in ("floor", "ceil", "round"):
                self.numeric(expr, got)
            if key == "average":
                if not (isinstance(got, Applied) and got.name == "array" and got.item in NUMERIC):
                    self.fail(expr, "average requires a numeric array")
                out = opt(result_type(got.item, "rat"))
        if key == "factorial":
            self.domain_checks.add(id(node))
        return out

    def aggregate_type(self, node, kind):
        # The identity for an empty sum or product has this numeric type too.
        self.vm.aggregate_types[id(node)] = kind
        if kind in APPROX:
            self.overflow_checks.add(id(node))
        return kind

    def native_call(self, node, name, args, inputs):
        if len(args) != len(inputs) or any(label or not e for label, (e, _) in args):
            self.fail(node, f"{name} expects {len(inputs)} positional arguments")
        for want, (_, (expr, got)) in zip(inputs, args):
            self.require(expr, want, got)
        self.calls[id(node)] = ("native." + name, args)
        self.vm.native[id(node)] = name

    def call(self, node, key, args, env, receiver=None, explicit=()):
        self.calls[id(node)] = (key, args)
        if not key:
            return None
        partial = any(x is None for _, (x, _) in args)
        if receiver is None and self.owner and key in self.classes[self.owner].methods:
            receiver = env["this"]
        if key in npm_bridge.for_vm(self.vm).calls and receiver is None:
            if not self.vm.project or not self.vm.project.allowed(key, node.offset):
                self.fail(node, "npm call requires an import in this file")
            method = npm_bridge.for_vm(self.vm).calls[key]
            if method.promise and id(node) not in self.await_sites:
                self.fail(node, f"Promise result requires direct await: {method.signature()}")
            params = method.parameters(len(args))
            if params is None or partial or any(k for k, _ in args):
                self.fail(node, f"expected positional arguments for {method.signature()}")
            if params[0] != "array":
                def concrete(kind):
                    if isinstance(kind, npm_bridge.Record):
                        return Product(tuple(concrete(t) for _, t in kind.fields),
                                       tuple(name for name, _ in kind.fields))
                    return Applied("array", "String") if kind == "Array<String>" else kind
                callbacks = []
                for kind, (_, (expr, typ)) in zip(params, args):
                    if isinstance(kind, npm_bridge.Callback):
                        sig = self.callback(expr, typ, (kind.argument,), env)
                        self.require(expr, kind.result, sig.output)
                        callbacks.append((expr, sig))
                    else:
                        self.require(expr, concrete(kind), typ)
                if callbacks:
                    self.callbacks[id(node)] = callbacks
                result = concrete(method.result)
                return Applied("NpmPromise", result) if method.promise else result
            item = None
            for kind, (_, (expr, typ)) in zip(params, args):
                if kind == "index?":
                    self.require(expr, "int", typ)
                    continue
                if (not isinstance(typ, Applied) or typ.name != "array" or
                        (typ.item not in ("int", "String", "bool") and typ.item not in self.generic)):
                    self.fail(expr, f"{key} requires Array<int>, Array<String> or Array<bool>")
                if item is not None and item != typ.item:
                    self.fail(expr, f"{key} requires arrays of the same element type")
                item = typ.item
            if method.result == "option":
                return Nominal("Option", (item,))
            return Applied("array", item)
        if key in FILES and receiver is None:
            self.native_call(node, key, args, ("String",) if key == "readText" else ("String", "String"))
            return Nominal("Result", ("String" if key == "readText" else "int", "String"))
        if receiver is None and key in lib.FUNCTIONS and key not in self.vm.functions:
            if key in ("generate", "unfold", "memoize"):
                return self.deferred_call(node, key, args, env, None)
            return self.standard_call(node, key, args)
        if isinstance(receiver, Applied) and receiver.name in ("Stream", "Sequence"):
            if key in ("map", "filter", "flatMap", "takeWhile"):
                return self.deferred_call(node, key, args, env, receiver)
            if receiver.name == "Stream" and key == "toArray":
                self.fail(node, "use take(n) before collecting an unbounded Stream")
            if key in ("take", "drop") and not (len(args) == 1 and args[0][1][0]
                    and "".join(args[0][1][0].words()).isdigit()):
                self.domain_checks.add(id(node))
            if key in ("first", "toArray"):
                self.lazy_forces.add(id(node))
        if isinstance(receiver, Nominal) and receiver.name in ("Option", "Result") and key in lib.CASE_CALLS:
            return self.case_method(node, key, receiver, args, env)
        if receiver == "Random" and key in lib.RANDOM:
            return self.random_call(node, key, args, True)
        if isinstance(receiver, Applied) and receiver.name == "array":
            if key == "zip":
                other = args[0][1][1] if args else None
                if (not isinstance(other, Applied) or other.name != "array" or
                        other.item is None or receiver.item is None):
                    self.fail(node, "zip requires two typed arrays")
                self.native_call(node, key, args, (other,))
                n = None if None in (receiver.length, other.length) else min(receiver.length, other.length)
                return Applied("array", Product((receiver.item, other.item)), n)
            if key in ("chunked", "windowed") and receiver.item is not None:
                count = 2 if key == "windowed" and len(args) == 2 else 1
                self.native_call(node, key, args, ("int",) * count)
                self.domain_checks.add(id(node))
                return Applied("array", Applied("array", receiver.item))
        method = native_methods(receiver).get(key)
        if method:
            self.native_call(node, key, args, method[0])
            if isinstance(receiver, Applied) and receiver.name == "range":
                if key == "step":
                    raw = "".join(args[0][1][0].words())
                    if not raw.isdigit() or not raw.strip("0"):
                        self.domain_checks.add(id(node))
                if key == "toArray":
                    self.overflow_checks.add(id(node))
                return method[1]
            if key in ("sum", "product"):
                return self.aggregate_type(node, method[1])
            if isinstance(receiver, Applied) and key in ("updated", "updatedAll", "append", "prepend", "concat"):
                if receiver.item is None:
                    self.fail(node, f"{key} needs a known array element type")
                result = method[1]
                incoming = args[-1][1][1]
                if key == "concat":
                    if isinstance(incoming, Applied) and receiver.length is not None and incoming.length is not None:
                        result = Applied("array", receiver.item, receiver.length + incoming.length)
                else:
                    incoming = Applied("array", incoming)
                return callable_origins(result, incoming, merge=True) if has_callback(receiver) else result
            if key in ("put", "add") and has_callback(receiver):
                incoming = Nominal(receiver.name, tuple(pair[1] for _, pair in args))
                return callable_origins(receiver, incoming, merge=True)
            if key == "union" and has_callback(receiver):
                return callable_origins(receiver, args[0][1][1], merge=True)
            return method[1]
        outer = {}
        if base(receiver) in self.classes and key in self.classes[base(receiver)].methods:
            self.vm.offset = node.offset
            from overloads import choose
            if partial:
                self.fail(node, "use a lambda for partial method calls")
            group = self.classes[base(receiver)].methods[key]
            selected = None
            if len(group) > 1:
                if self.pending_lambda and any(e is not None and t is None for _, (e, t) in args):
                    return None
                bindings = {id(f): self.owner_bindings(receiver, owner) for owner, _, f in group.values()}
                selected = choose(self, node, key, [f for _, _, f in group.values()], args,
                                  explicit, lambda f: bindings[id(f)])
                if selected is None:
                    self.fail(node, f"ambiguous method {key}")
            owner, fn = self.vm.objects.resolve_method(base(receiver), key, self.owner, selected)
            for origin, visibility, method in group.values():
                if method is fn:
                    self.package_access(node, origin, visibility)
            self.remember(self.vm.objects.selected_methods, node, fn)
            if isinstance(receiver, Nominal) and has_callback(receiver):
                # A method may return an argument in place of a stored callback.
                mapping = self.bindings(receiver)
                symbolic = self.instance(receiver.name, {v: v for v in mapping})
                declared = self.owner_bindings(symbolic, owner)
                params = fn.get("parameters").all("parameter")
                supplied = self.vm.bind_args(key, [p.parts[1] for p in params], args)
                for param in params:
                    if param.parts[1] in supplied:
                        pattern = substitute(typename(param.get("type")), declared)
                        actual = supplied[param.parts[1]][1]
                        self.solve(node, pattern, actual, tuple(mapping), mapping)
                receiver = self.instance(receiver.name, mapping)
            outer = self.owner_bindings(receiver, owner)
        elif len(self.vm.groups.get(key, ())) > 1:
            if receiver is not None:
                args = [(None, (node, receiver))] + args
            return self.overloaded(node, key, args, env, explicit)
        elif receiver is None and key in self.vm.tags:
            fields = self.vm.enums[self.vm.tags[key]][key]
            if not fields:
                if args:
                    self.fail(node, f"{key} takes no arguments")
                name = self.vm.tags[key]
                mapping = self.infer_arguments(node, name, explicit, (), {})
                return self.instance(name, mapping)
            given = self.vm.bind_args(key, fields, args)
            if len(given) != len(fields):
                self.fail(node, f"missing argument to {key}")
            name = self.vm.tags[key]
            mapping = self.infer_arguments(node, name, explicit, zip(fields, self.cases[key]), given)
            for label, typ in zip(fields, self.cases[key]):
                x, got = given[label]
                if x:
                    self.require(x, substitute(typ, mapping), got)
            return None if partial else self.instance(name, mapping)
        elif receiver is None and key in self.vm.aliases:
            if len(args) != 1:
                self.fail(node, f"{key} requires one argument")
            self.require(node, typename(self.vm.aliases[key].get("type")), args[0][1][1])
            return None if partial else key
        elif receiver is None and key == "fetchText":
            if len(args) != 1 or args[0][0] not in (None, "url"):
                self.fail(node, "fetchText requires a String URL")
            self.require(node, "String", args[0][1][1])
            return Applied("Task", "String") if not partial else None
        elif receiver is None and key in MATH_CALLS and key not in self.vm.functions:
            count = 3 if key == "approxEqual" else 1
            if (len(args) != count or partial or any(k for k, _ in args[:2])
                    or (count == 3 and args[2][0] not in (None, "tolerance"))):
                self.fail(node, f"{key} expects {count} numeric arguments")
            for _, (expr, got) in args:
                self.numeric(expr, got)
            if key in ("sqrt", "approxEqual"):
                check = args[-1][1][0]
                if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:r|f|f32|f64)?", "".join(check.words())):
                    self.domain_checks.add(id(node))
            elif key in ("f32", "f64") and args[0][1][1] != key:
                self.overflow_checks.add(id(node))
            return {"sqrt": "real", "approxEqual": "bool"}.get(key, key)
        elif receiver is None and key in ("min", "max"):
            if not args:
                self.fail(node, f"{key} requires arguments")
            if len(args) == 1:
                item = self.element(node, args[0][1][1])
                if item != "String":
                    self.numeric(node, item)
                return item
            result = args[0][1][1]
            for _, (expr, typ) in args:
                if expr:
                    if typ != "String":
                        self.numeric(expr, typ)
                    result = self.join(node, result, typ)
            return None if partial else result
        elif receiver is None and key in ("println", "abs", "int"):
            if len(args) != 1:
                self.fail(node, f"{key} requires one argument")
            typ = args[0][1][1]
            result = self.builtin_result(node, key, typ)
            if partial:
                return Signature((None,), result, Node("builtin", [key], node.offset))
            if key == "int" and self.int_source(typ) == "String":
                self.domain_checks.add(id(node))
            return result
        elif receiver is None and key in self.vm.functions:
            fn = self.vm.functions[key]
        elif receiver is None and args and base(args[0][1][1]) in self.classes:
            return self.call(node, key, args[1:], env, args[0][1][1])
        elif key in ARRAY_OPS and key not in self.vm.functions:
            if receiver is not None:
                args = [(None, (node, receiver))] + args
            return self.array_call(node, key, args, env)
        elif receiver is not None and key in self.vm.functions:
            self.accessible(node, key)
            fn = self.vm.functions[key]
            args = [(None, (node, receiver))] + args
        else:
            if receiver is not None:
                self.fail(node, f"unknown method {receiver}.{key}")
            self.fail(node, f"unknown function {key}")
        self.calls[id(node)] = (fn, args)
        result = self.specialize(node, fn, args, env, explicit, outer)
        return receiver if result == "Self" else result

    def call_only(self, key):
        return (key in lib.FUNCTIONS or key == "Random" or key in npm_bridge.for_vm(self.vm).calls or key in self.vm.tags or key in self.vm.aliases or key in ARRAY_OPS or key in MATH_CALLS
                or key in ("println", "fetchText", "String", "abs", "min", "max", "int")
                or any(key in layout.methods for layout in self.classes.values()))

    def postfix(self, node, env):
        atom = node.parts[0]
        name = atom.get("nameUse")
        key = name.parts[0] if name and not name.get("genericCall") else None
        direct = key in FILES and key not in env
        if direct and getattr(node.parts[1], "kind", "") != "arguments":
            self.fail(atom, "file operations must be called directly")
        if key and key not in env and key not in self.vm.functions and self.call_only(key):
            self.accessible(name, key)
            if (getattr(node.parts[1], "kind", "") != "arguments"
                    and not (key == "Random" and node.parts[1] == "." and node.parts[2].parts[0] in lib.RANDOM)
                    and not (key == "String" and node.parts[1] == "." and node.parts[2].parts[0] == "format")):
                self.fail(atom, f"{key} requires a call")
            direct = True
        value = None if direct else self.infer(atom, env)
        partial = env.get(("@partial", key))
        if isinstance(value, Candidates) and value.fixed:
            partial = (value.name, value.fixed)
        if key in env and not (key in self.vm.tags and base(value) == self.vm.tags[key]):
            key = None
        rest = iter(node.parts[1:])
        for suffix in rest:
            site = suffix
            if suffix == "[":
                index = site = next(rest)
                next(rest)
                self.require(index, "int", self.infer(index, env))
                if isinstance(value, Product):
                    self.tuple_indices.add(id(index))
                    literal = "".join(index.words())
                    if not re.fullmatch(r"[+-]?[0-9]+", literal):
                        self.fail(index, "tuple index must be an integer literal")
                    i = int(literal)
                    if not -len(value.fields) <= i < len(value.fields):
                        self.fail(index, "tuple index out of bounds")
                    value = value.fields[i]
                elif isinstance(value, Applied) and value.name == "array":
                    value = value.item
                elif value is not None and value != "String":
                    self.fail(index, f"cannot index {value}")
            elif suffix == ".":
                member = site = next(rest)
                if member == "with":
                    if value is not None and base(value) not in self.classes:
                        self.fail(node, "with requires an instance")
                    updated = set()
                    next(rest)
                    for update in rest:
                        if update == ")":
                            break
                        if isinstance(update, Node):
                            site = update
                            if update.parts[0] in updated:
                                self.fail(update, f"duplicate update {update.parts[0]}")
                            updated.add(update.parts[0])
                            if hasattr(self, "observe_member"):
                                self.observe_member(update, value)
                            typ = self.field(update, value, update.parts[0])
                            expr = update.get("expr")
                            actual = self.infer(expr, env, typ)
                            self.require(expr, typ, actual)
                            if isinstance(value, Nominal) and has_callback(value):
                                mapping = self.bindings(value)
                                symbolic = self.instance(value.name, {v: v for v in mapping})
                                pattern = self.field(update, symbolic, update.parts[0])
                                self.solve(update, pattern, actual, tuple(mapping), mapping)
                                value = self.instance(value.name, mapping)
                else:
                    if member.get("genericCall"):
                        self.fail(member, "explicit type arguments require a free function call")
                    label = member.parts[0]
                    if hasattr(self, "observe_member"):
                        self.observe_member(member, value)
                    if isinstance(value, Product) and label in value.labels:
                        value = value.fields[value.labels.index(label)]
                    elif base(value) in self.classes and label in self.classes[base(value)].fields:
                        value = self.field(member, value, label)
                    else:
                        args_node = next(rest, None)
                        if not isinstance(args_node, Node) or args_node.kind != "arguments":
                            if args_node is not None and value is not None:
                                self.fail(member, f"cannot apply a suffix to uncalled member {label}")
                            if label in native_methods(value) or (key == "String" and label == "format"):
                                self.fail(member, f"{label} requires a method call")
                            if base(value) in self.classes and label in self.classes[base(value)].methods:
                                self.vm.offset = member.offset
                                owner, fn = self.vm.objects.resolve_method(base(value), label, self.owner)
                                for origin, visibility, method in self.classes[base(value)].methods[label].values():
                                    if method is fn:
                                        self.package_access(member, origin, visibility)
                                self.remember(self.vm.objects.selected_methods, member, fn)
                                sig = substitute(signature(fn), self.owner_bindings(value, owner))
                                return Signature(sig.inputs, value if sig.output == "Self" else sig.output, fn)
                            if isinstance(value, Product):
                                self.fail(member, f"unknown tuple label {label}")
                            if value is not None:
                                self.fail(member, f"unknown member {value}.{label}")
                            return None
                        site = args_node
                        args = self.arguments(args_node, env)
                        self.calls[id(args_node)] = (None, args)
                        if label == "orElse" and base(value) in ("Option", "Result") and isinstance(value, Nominal):
                            self.calls[id(args_node)] = ("Result.orElse", args)
                            if len(args) != 1 or args[0][0] or not args[0][1][0]:
                                self.fail(args_node, "orElse requires one positional argument")
                            fallback = args[0][1][1]
                            primary = value.args[0]
                            if (isinstance(primary, Applied) and isinstance(fallback, Applied)
                                    and primary.name == fallback.name == "array"):
                                self.require(args_node, primary.item, fallback.item)
                                if fallback.item is None and primary.item is not None:
                                    self.require(args[0][1][0], Applied("array", primary.item), fallback)
                                value = self.join(args_node, primary, fallback)
                            else:
                                self.require(args_node, primary, fallback)
                                # Either arm can supply a callable, possibly nested in a tuple.
                                value = (self.join(args_node, primary, fallback)
                                         if primary is not None and fallback is not None else
                                         fallback if primary is None else primary)
                        elif key == "Random" and direct and label in lib.RANDOM:
                            value = self.random_call(args_node, label, args, False)
                            self.vm.native[id(member)] = label
                        elif key == "String" and label == "format":
                            if not args or any(k or x is None for k, (x, _) in args):
                                self.fail(args_node, "String.format requires a template and positional arguments")
                            self.require(args_node, "String", args[0][1][1])
                            if any(typ == "void" for _, (_, typ) in args):
                                self.fail(args_node, "cannot format a void result")
                            self.calls[id(args_node)] = ("String.format", args)
                            value = "String"
                        elif value is not None:
                            value = self.call(args_node, label, args, env, value)
                            if id(args_node) in self.vm.native:
                                self.vm.native[id(member)] = label
                            method = self.vm.objects.selected_methods.get(id(args_node))
                            if method and tuple(atom.words()) == ("super",) and self.vm.objects.is_abstract(method):
                                self.fail(member, f"cannot call abstract method {label}")
            else:
                args = self.arguments(suffix, env)
                if partial:
                    target, fixed = partial
                    if len(args) != sum(x is None for _, (x, _) in fixed) or any(k for k, _ in args):
                        self.fail(suffix, "partial application arity")
                    fill = iter(args)
                    merged = [(k, next(fill)[1] if pair[0] is None else pair) for k, pair in fixed]
                    if isinstance(value, Candidates):
                        value = self.overloaded(suffix, value.name, merged, env)
                    elif isinstance(target, str):
                        value = self.call(suffix, target, merged, env)
                    else:
                        value = self.invoke_value(suffix, value, args) if isinstance(value, Signature) else None
                        self.calls[id(suffix)] = (target, merged)
                elif isinstance(value, Candidates):
                    value = self.overloaded(suffix, value.name, args, env)
                elif isinstance(value, Signature) and key is None:
                    origin = value.target
                    if origin and origin.kind == "shift" and len(args) == 1:
                        value = self.composition(origin, env, args[0][1][1])
                    if origin and origin.kind == "lambda" and None in value.inputs:
                        value = self.lambda_type(origin, env, tuple(pair[1] for _, pair in args))
                    if origin and (origin.get("typeParams") or id(origin) in self.local_functions):
                        self.calls[id(suffix)] = (origin, args)
                        value = self.specialize(suffix, origin, args, env, ())
                    else:
                        value = self.invoke_value(suffix, value, args)
                else:
                    if key is None and value is not None:
                        self.fail(suffix, f"not callable: {value}")
                    value = self.call(suffix, key, args, env)
            if not self.pending_lambda:
                previous = self.suffix_types.get(id(site), value)
                self.suffix_types[id(site)] = value if previous == value else None
            key = None
            partial = None
        return value

    def match(self, node, env):
        subject = self.infer(node.get("expr"), env)
        if base(subject) in self.vm.enums:
            self.vm.check_arms(node, base(subject))
        elif subject is not None:
            self.fail(node, "match currently requires an enum value")
        mapping = self.bindings(subject)
        results = []
        for arm in node.all("arm"):
            pattern = arm.get("pattern")
            local = env.copy()
            items = self.cases.get(pattern.parts[0], [])
            for slot, typ in zip(pattern.all("pattern"), items):
                local[slot.parts[0]] = substitute(typ, mapping)
            if guard := arm.get("conditional"):
                self.require(guard, "bool", self.infer(guard, local))
            results.append(self.infer(arm.get("expr"), local))
        value = results[0]
        for other in results[1:]:
            value = self.join(node, value, other)
        return value

    def infer(self, node, env, expected=None):
        term = unwrap(node)
        typ = self.infer_value(term, env, expected)
        # A shared lambda can be specialized at several unrelated call sites.
        # Never label its common body with only the last inferred type.
        if not self.pending_lambda:
            previous = self.expr_types.get(id(node), typ)
            self.expr_types[id(node)] = typ if previous == typ else None
        # Branches and collection literals can join values of different numeric types.
        if term.kind in ("conditional", "matchExpr", "array", "postfix", "genericCall"):
            if typ in CONVERSIONS or isinstance(typ, (Product, Applied)):
                self.vm.coercions[id(node)] = typ
        return typ

    def infer_value(self, node, env, expected=None):
        k, p = node.kind, node.parts
        if k == "genericCall":
            key = p[0]
            self.accessible(node, key)
            if key not in self.vm.tags and (key not in self.vm.functions or key in env):
                self.fail(node, "expected a generic function: " + key)
            types = tuple(typename(t.get("type")) if t.get("type") else None
                          for t in node.all("typeArg"))
            if None in types:
                self.fail(node, "expected type argument")
            for typ in types:
                if (isinstance(typ, str) and typ not in NUMERIC | {"String", "bool", "Failure", "Json", "Random", *std.CONSTRUCTORS} | self.generic
                        and typ not in self.classes and typ not in self.vm.enums and typ not in self.vm.aliases):
                    self.fail(node, "unknown type argument " + typ)
            args = self.arguments(node.get("arguments"), env)
            return self.call(node, key, args, env, explicit=types)
        if k == "nameUse":
            key = p[0]
            if key not in env or key in self.globals:
                self.accessible(node, key)
            if key in env:
                return env[key]
            if key in self.vm.functions:
                if len(self.vm.groups[key]) > 1:
                    return Candidates(key)
                return signature(self.vm.functions[key])
            if key == "pi":
                return "real"
            if self.call_only(key):
                self.fail(node, f"{key} requires a call")
            self.fail(node, "unknown identifier " + key)
        if k == "atom":
            word = p[0]
            if word in ("true", "false"):
                return "bool"
            if word.startswith('"'):
                return "String"
            if word.isdigit():
                return "int"
            if word[0].isdigit():
                kind = literal_type(word)
                if kind in ("f32", "f64"):
                    try:
                        literal(word, self.vm.context)
                    except Fault as error:
                        self.fail(node, f"{kind} literal: {error}")
                return kind
            if word == "this" and "this" not in env:
                self.fail(node, "this is unavailable before initialization")
            if word == "super" and not env.get("super"):
                self.fail(node, "no superclass")
            return env.get(word)
        if k == "lambda":
            return self.lambda_type(node, env)
        if k == "creation":
            if typ := node.get("namedType"):
                return self.construct(node, typ.parts[0], env)
            return self.contextual_new(node, expected, self.arguments(node.get("arguments"), env))
        if k == "postfix":
            return self.postfix(node, env)
        if k == "matchExpr":
            return self.match(node, env)
        if k == "interpolated":
            for x in node.all("expr"):
                self.infer(x, env)
            return "String"
        if k == "group":
            items = tuple(self.infer(e, env) for e in node.all("expr"))
            return items[0] if len(items) == 1 else Product(items)
        if k == "array":
            item = None
            length = 0
            for part in node.all("argValue"):
                typ = self.infer(part.get("expr"), env)
                if "..." not in part.parts:
                    types, size = (typ,), 1
                elif isinstance(typ, Product):
                    types, size = typ.fields, len(typ.fields)
                elif isinstance(typ, Applied) and typ.name == "array":
                    types, size = (typ.item,), typ.length
                else:
                    self.fail(part, "spread requires an array or tuple")
                length = length + size if length is not None and size is not None else None
                for other in types:
                    if other is not None:
                        item = other if item is None else self.join(part, item, other)
            return Applied("array", item, length)
        if k == "conditional":
            self.require(p[0], "bool", self.infer(p[0], env))
            return self.join(node, self.infer(p[2], env), self.infer(p[4], env))
        if k in ("conjunction", "disjunction"):
            for x in p[::2]:
                self.require(x, "bool", self.infer(x, env))
            return "bool"
        if k == "prefix":
            if p[0] == "await":
                operand = unwrap(p[1])
                if operand.kind == "postfix" and getattr(operand.parts[-1], "kind", None) == "arguments":
                    self.await_sites.add(id(operand.parts[-1]))
            typ = self.infer(p[1], env)
            if p[0] == "await" and isinstance(typ, Applied) and typ.name == "NpmPromise":
                self.task_effects[id(node)] = {"Npm"}
                return typ.item
            if p[0] == "try":
                return Nominal("Result", (typ, "Failure"))
            if p[0] in ("await", "spawn"):
                if not isinstance(typ, Applied) or typ.name not in ("Task", "Running"):
                    self.fail(node, f"{p[0]} expects a task, got {typ}")
                if p[0] == "spawn" and typ.name == "Running":
                    self.fail(node, "cannot spawn a running handle")
                effects = {"Network"} if typ.name == "Task" else set()
                if p[0] == "await":
                    effects.update(("NetworkError", "PermissionDenied"))
                self.task_effects[id(node)] = effects
                return Applied("Running", typ.item) if p[0] == "spawn" else typ.item
            if p[0] == "!":
                self.require(node, "bool", typ)
                return "bool"
            if p[0] in ("-", "+"):
                self.numeric(node, typ)
                return "int" if typ == "nat" and p[0] == "-" else typ
            return None
        if k == "comparison" and len(p) == 2:
            left = self.infer(p[0], env)
            for right in p[1].parts[1::2]:
                other = self.infer(right, env)
                common = self.join(right, left, other)
                if common is not None and common not in NUMERIC | {"String"} | self.comparable:
                    if common in self.generic:
                        self.fail(right, f"ordering requires where {common}: Comparable<{common}>")
                    self.fail(right, f"values of type {common} are not ordered")
                left = other
            return "bool"
        if k in ("sum", "product", "power", "rangeExpr", "comparison", "equality", "shift"):
            left = self.infer(p[0], env)
            for op, right in zip(p[1::2], p[2::2]):
                other = self.infer(right, env)
                if k == "equality":
                    if "bool" in (left, other):
                        self.require(node, "bool", other if left == "bool" else left)
                    return "bool"
                if op == "in":
                    self.require(node, self.element(right, other), left)
                    return "bool"
                if op == "..":
                    self.require(node, "int", left)
                    self.require(right, "int", other)
                    return Applied("range", "int")
                if k == "shift":
                    if isinstance(left, Signature) or isinstance(other, Signature):
                        if not all(o == ">>" for o in p[1::2]):
                            self.fail(node, "function composition uses >>")
                        return self.composition(node, env)
                    self.numeric(node, left, integer=True)
                    self.numeric(right, other, integer=True)
                    if not "".join(right.words()).isdigit():
                        self.domain_checks.add(id(node))
                    left = "int"
                    self.step_types[id(right)] = left
                    continue
                if self.pending_lambda and (left is None or other is None) and k in ("sum", "product", "power"):
                    left = None
                    continue
                if k in ("sum", "product", "power") and (base(left) in self.classes or base(other) in self.classes):
                    key = "operator " + op
                    args = [(None, (node, left)), (None, (right, other))]
                    from overloads import rank
                    member = self.classes[base(left)].methods.get(key) if base(left) in self.classes else None
                    if member and any(rank(self, f, args[1:], (), self.owner_bindings(left, owner))
                                      is not None for owner, _, f in member.values()):
                        if key in self.vm.groups:
                            if any(rank(self, fn, args, (), {}) is not None for fn in self.vm.groups[key]):
                                self.fail(right, f"ambiguous member and free {key}")
                        left = self.call(right, key, args[1:], env, left)
                        self.vm.operators[id(right)] = key
                    elif key in self.vm.groups:
                        left = self.overloaded(right, key, args, env)
                        self.vm.operators[id(right)] = self.vm.selected[id(right)]
                    else:
                        self.fail(right, f"no matching {key}")
                    self.step_types[id(right)] = left
                    continue
                if op == "+" and left == other == "String":
                    self.step_types[id(right)] = left
                    continue
                self.numeric(node, left, integer=op in ("//", "%"))
                # A nested power returns a rat, even for 3 ** 2. Verify integrality at runtime.
                self.numeric(right, other, integer=op in ("//", "%"))
                if op == "**" and other in ("rat", *APPROX):
                    words = tuple(right.words())
                    if len(words) == 1 and words[0][0].isdigit():
                        exponent = literal(words[0], self.vm.context)
                        if exponent != int(exponent):
                            self.fail(right, "expected an integral exponent")
                    else:
                        self.domain_checks.add(id(node))
                if left is None or other is None:
                    left = None
                else:
                    left = result_type(left, other, op)
                    self.step_types[id(right)] = left
                    if left in ("f32", "f64") or (op == "**" and left == "real"):
                        self.overflow_checks.add(id(node))
            return left
        return None


def mark_tail_calls(checker, root):
    """Only direct self calls with no outstanding conversion, handler or postcondition."""
    vm = checker.vm

    def walk(node):
        yield node
        for child in node.parts:
            if isinstance(child, Node):
                yield from walk(child)

    def tail(node):
        if node is None:
            return
        if id(node) in vm.coercions and vm.coercions[id(node)] != checker.expr_types.get(id(node)):
            return
        if node.kind == "conditional" and len(node.parts) > 1:
            for branch in node.all("expr"):
                yield from tail(branch)
        elif node.kind == "matchExpr":
            for arm in node.all("arm"):
                yield from tail(arm.get("expr"))
        elif node.kind == "group" and len(node.all("expr")) == 1:
            yield from tail(node.get("expr"))
        elif node.kind == "postfix" and len(node.parts) == 2 and node.get("arguments"):
            yield node.get("arguments")
        elif node.kind == "genericCall":
            yield node
        elif len(node.parts) == 1 and isinstance(node.parts[0], Node):
            yield from tail(node.parts[0])

    for decl in root.parts:
        fn = decl.get("function")
        if not fn:
            continue
        required = "tailrec" in decl.parts
        post = any("return" in c.words() for c in fn.get("contracts").all("contract"))
        direct = {id(site) for site in walk(fn) if checker.calls.get(id(site), (None,))[0] is fn}
        sites = set()
        if direct and not post:
            block = fn.get("block")
            results = [s.get("expr") for s in block.all("statement") if s.parts[0] == "return"] if block else [fn.get("expr")]
            for result in results:
                for site in tail(result):
                    if id(site) in direct and all(expr for _, (expr, _) in checker.calls[id(site)][1]):
                        sites.add(id(site))
        if required and (not sites or direct != sites):
            checker.fail(fn, "tailrec requires direct tail calls without pending work")
        vm.tail_sites.update(dict.fromkeys(sites, fn))
