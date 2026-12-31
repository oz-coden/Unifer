"""Experimental tree-walking interpreter for a subset of Unifer."""
import argparse
import operator
import ir
import numeric
import library_ops as lib
import lazy_ops
from decimal import Decimal
import re
import sys
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import cache
import standard_values as std
from valueops import (Case, Collection, Distinct, FILES, TextFiles, TupleValue,
                      array_call, keyed, range_call, text_call, underlying)
from pathlib import Path

from packages import PackageError, command
from modules import Project, ModuleError, SYNTAX
import npm_bridge
from grammar.parser import Node, check, location

from typecheck import ARRAY_OPS, MATH_CALLS, NUMERIC, Applied, Checker, Product, StaticError, typename
from effects import Effects
from declarations import expand_aliases, prepare_constants
from overloads import groups, normalize
from taskhost import Task, TaskScope, fixture_host, https_host
from objects import Fault, Instance, Method, Objects, Super, Unsupported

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
    if isinstance(x, Decimal):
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
            return ("-" if x < 0 else "") + str(whole) + "." + "".join(digits)
    return str(x)


def unescape(s):
    return re.sub(r'\\(.)', lambda m: {"n": "\n", "r": "\r", "t": "\t"}.get(m[1], m[1]), s)


def format_string(template, *values):
    def replace(m):
        if m[0] in ("{{", "}}"):
            return m[0][0]
        if not m[1] or int(m[1]) >= len(values):
            raise Fault("FormatError")
        return display(values[int(m[1])])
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


@cache
def core_declarations():
    path = Path(__file__).with_name("stdlib") / "core.uf"
    return tuple(check(path.read_text(encoding="utf-8"), tree=True).parts)


class Machine:
    equal = staticmethod(equal)
    spread = staticmethod(spread)
    hole = HOLE
    unescape = staticmethod(unescape)
    display = staticmethod(display)
    closure = Closure
    returned = Returned
    local_function = LocalFunction
    function = Function
    binary = staticmethod(binary)
    boolean = staticmethod(boolean)

    def __init__(self, source, debug=False, *, fetch_text=None, precision=numeric.DEFAULT_PRECISION,
                 engine="ir", optimize=True):
        if engine not in ("ast", "ir"):
            raise ValueError("expected ast or ir engine")
        self.engine = engine
        self.optimize = optimize
        self.plans = {}
        self.blocks = {}
        self.context = numeric.context(precision)
        self.coercions = {}
        self.lazy_items = {}
        self.tail_sites = {}
        self.loop_types = {}
        self.native = {}
        self.aggregate_types = {}
        self.text_files = TextFiles()
        self.fetch_text = fetch_text
        self.source, self.debug = source, debug
        self.globals, self.functions, self.aliases = {}, {}, {}
        self.enums, self.tags = {}, {}
        self.offset = 0
        self.project = None
        self.constant = False
        self.tuple_types = {}
        self.constants = {}
        self.selected = {}
        self.operators = {}
        self.objects = Objects(self)

    def resolve(self, root, entry=None, *, interactive=False):
        """Resolve declarations and check a fresh program without evaluating it."""
        if self.project:
            self.project.validate(root, self)
        # Identical local declarations from standalone examples need no second copy.
        local = {tuple(d.words()) for d in root.parts if d.get("enumDecl")}
        root.parts[:0] = [d for d in core_declarations() if tuple(d.words()) not in local]
        expand_aliases(root, entry)
        functions = []
        for decl in root.parts:
            item = decl.parts[-1]
            self.offset = item.offset
            if item.kind in ("function", "operatorDecl"):
                normalize(item)
                name = item.parts[1]
                if name in FILES:
                    raise Unsupported(f"reserved host function: {name}")
                if name == "fetchText":
                    raise Unsupported("reserved host function: fetchText")
                functions.append(item)
            elif item.kind == "classDecl":
                for member in item.all("member"):
                    if op := member.get("operatorDecl"):
                        normalize(op, method=True)
                self.objects.declare(item)
            elif item.kind == "enumDecl":
                self.declare_enum(item)
            elif item.kind == "alias" and item.parts[0] == "distinct":
                name = item.parts[2]
                if name in self.aliases or name in NUMERIC | {"bool", "String", "Array", "Task", "Running", "Failure", "Self"}:
                    raise StaticError(f"conflicting distinct type {name}")
                self.aliases[name] = item
            elif item.kind not in ("binding", "constant", "alias"):
                raise Unsupported(item.kind)
        self.groups = groups(functions, self.objects.decls)
        self.functions = {name: group[0] for name, group in self.groups.items()}
        duplicates = self.aliases.keys() & (self.functions.keys() | self.enums.keys() | self.objects.decls.keys())
        if duplicates:
            raise StaticError(f"conflicting distinct type {min(duplicates)}")
        collisions = self.tags.keys() & (self.functions.keys() | self.aliases.keys())
        if collisions:
            raise Unsupported(f"conflicting enum case: {min(collisions)}")
        for name in self.objects.decls:
            self.objects.layout(name)
        self.objects.check_permits(interactive)
        checker = getattr(self, "checker_class", Checker)(self)
        checker.run(root)
        return checker

    def analyze(self, root, checker, entry=None):
        checker.finish_arguments()
        self.lazy_items.update({site: typ.item for site, typ in checker.suffix_types.items()
                                if isinstance(typ, Applied) and typ.name in ("Stream", "Sequence")})
        from typecheck import mark_tail_calls
        mark_tail_calls(checker, root)
        analysis = Effects(checker)
        self.effects = analysis.run()
        prepare_constants(self, root, entry)
        if self.engine == "ir":
            self.type_arguments = checker.type_arguments
            self.case_types = checker.cases
            self.enum_parameters = {name: checker.variables[name] for name in self.enums}
            self.plans = ir.compile_program(checker, root, entry)
        return analysis

    def ir_listing(self):
        for plan in (*self.blocks.values(), *self.plans.values()):
            yield from plan.listing(self)

    def require_host(self, effects, offset):
        if "Network" in effects and self.fetch_text is None:
            self.offset = offset
            raise Unsupported("Network host unavailable: supply --responses FILE or --allow-url URL")

    @classmethod
    def from_file(cls, path, debug=False, fetch_text=None, buffers=None, packages=None,
                  precision=numeric.DEFAULT_PRECISION, engine="ir", optimize=True, npm=npm_bridge.DEFAULT):
        project = Project(path, buffers, packages, npm=npm)
        vm = cls(project.source, debug, fetch_text=fetch_text, precision=precision, engine=engine, optimize=optimize)
        vm.project = project
        return vm

    def run_suite(self, iterations=None):
        """Run entry-file functions without calling main or timing compilation."""
        from time import perf_counter_ns

        prefix = "test_" if iterations is None else "bench_"
        cases = [(name, f) for name, f in self.functions.items()
                 if name.rsplit("::", 1)[-1].startswith(prefix)
                 and (not self.project or self.project.origin(f.offset)[0] == self.project.entry)]
        if not cases:
            raise Unsupported(f"no {prefix} functions in entry file")
        failures = 0
        for name, f in cases:
            self.offset = f.offset
            try:
                if (len(self.groups[name]) != 1 or f.get("typeParams") or
                        f.get("parameters").all("parameter") or
                        (iterations is None and typename(f.get("type")) != "void")):
                    raise Unsupported(f"expected a single non-generic {prefix} function with no parameters"
                                      + (" returning void" if iterations is None else ""))
                self.require_host(self.effects[name], f.offset)
                with TaskScope(self.fetch_text) as self.tasks:
                    fn = Function(name)
                    self.call(fn, [])
                    if iterations is None:
                        print(f"PASS {name}")
                    else:
                        start = perf_counter_ns()
                        for _ in range(iterations):
                            self.call(fn, [])
                        elapsed = perf_counter_ns() - start
                        print(f"BENCH {name}  {iterations} iterations  {elapsed / iterations:.1f} ns/op")
            except (Fault, Unsupported, ArithmeticError, RecursionError) as exc:
                failures += 1
                pos = self.project.describe(self.offset) if self.project else location(self.source, self.offset)
                print(f"FAIL {name}  {pos}  {exc}")
        print(f"{len(cases) - failures} passed, {failures} failed")
        return failures == 0

    def run(self, check_only=False, *, suite=False):
        root = check(self.source, tree=True)
        self.analyze(root, self.resolve(root))
        if not suite and "main" in self.functions:
            self.require_host(self.effects["main"], self.functions["main"].offset)
        if check_only:
            return
        if "Npm" in self.effects.get("main", ()):
            raise Unsupported("npm calls require --run-js with trusted dependencies or Web export")
        with TaskScope(self.fetch_text) as self.tasks:
            self.call(Function("main"), [])

    def declare_enum(self, item):
        name = item.parts[1]
        if name in self.enums:
            raise Unsupported(f"duplicate enum {name}")
        self.enums[name] = {}
        for variant in item.all("variant"):
            tag = variant.parts[0]
            fields = tuple(variant.parts[3::3])
            if tag in self.tags or len(set(fields)) != len(fields):
                raise Unsupported(f"duplicate case or field in {tag}")
            self.enums[name][tag] = fields
            self.tags[tag] = name
            self.globals[tag] = Function(tag) if fields else Case(name, tag, ())

    def check_arms(self, node, name):
        self.offset = node.offset
        cases = self.enums[name]
        missing = set(cases)
        for arm in node.all("arm"):
            pattern = arm.get("pattern")
            tag = pattern.parts[0]
            if tag == "_":
                if not arm.get("conditional"):
                    missing.clear()
                continue
            if tag not in cases:
                raise Unsupported(f"unknown {name} case: {tag}")
            keys = [p.parts[0] for p in pattern.all("pattern")]
            if len(keys) != len(cases[tag]):
                raise Unsupported(f"wrong pattern arity: {tag}")
            names = [k for k in keys if k != "_"]
            if (len(set(names)) != len(names) or any(
                    not k.isidentifier() or k in self.tags or k in ("true", "false")
                    for k in names) or any(len(p.parts) > 1 for p in pattern.all("pattern"))):
                raise Unsupported("expected distinct bindings or _ in case pattern")
            if not arm.get("conditional"):
                missing.discard(tag)
        if missing:
            raise Unsupported(f"non-exhaustive match on {name}: missing {', '.join(sorted(missing))}")

    def match_expr(self, node, env):
        value = self.expr(node.get("expr"), env)
        if not isinstance(value, Case):
            raise Unsupported("match currently requires an enum value")
        self.check_arms(node, value.enum)
        for arm in node.all("arm"):
            pattern = arm.get("pattern")
            if pattern.parts[0] not in ("_", value.tag):
                continue
            local = env.copy()
            for key, field in zip(pattern.all("pattern"), value.fields):
                if key.parts[0] != "_":
                    local[key.parts[0]] = field
            guard = arm.get("conditional")
            if not guard or boolean(self.expr(guard, local)):
                return self.expr(arm.get("expr"), local)
        raise Unsupported("no matching case")

    @staticmethod
    def bind_args(name, names, args):
        given = {}
        for i, (key, value) in enumerate(args):
            key = key or (names[i] if i < len(names) else None)
            if key not in names or key in given:
                raise Unsupported(f"invalid argument to {name}: {key}")
            given[key] = value
        return given

    def aggregate(self, name, values, site):
        product = name == "product"
        acc = self.coerce(int(product), self.aggregate_types.get(id(site), "int"))
        for x in values:
            acc = binary("*" if product else "+", acc, x, self.context)
        return acc

    def array_call(self, name, values, transfer=None, site=None):
        seeded = name in ("fold", "scan")
        if len(values) != (3 if seeded else 2) or not isinstance(values[0], list):
            raise Unsupported(f"invalid arguments to {name}")
        items, callback = values[0], values[-1]
        if name in ("parallelMap", "parallelFilter"):
            return lazy_ops.parallel(self, name, items, callback)
        if name in ("sortedBy", "sortedByDescending", "uniqueBy", "groupBy", "countBy"):
            return keyed(items, name, lambda x: self.call(callback, [(None, x)]), equal)
        if name == "sumOf":
            return self.aggregate(name, (self.call(callback, [(None, x)]) for x in items), site)
        if transfer and name in ("map", "filter"):
            # Compact towards the front. Never overwrite an unread item.
            reuse = transfer.owns(items)
            result = items if reuse else []
            size = 0
            for item in items:
                value = self.call(callback, [(None, item)])
                if name == "filter":
                    if not boolean(value):
                        continue
                    value = item
                if reuse:
                    result[size] = value
                else:
                    result.append(value)
                size += 1
            if reuse:
                del result[size:]
            return transfer.publish(result, None)
        if seeded:
            acc = values[1]
            history = [acc] if name == "scan" else None
            for item in items:
                acc = self.call(callback, [(None, acc), (None, item)])
                if history is not None:
                    history.append(acc)
            return history if history is not None else acc
        if name == "mapIndexed":
            return [self.call(callback, [(None, i), (None, x)]) for i, x in enumerate(items)]
        if name in ("takeWhile", "dropWhile"):
            end = 0
            for item in items:
                if not boolean(self.call(callback, [(None, item)])):
                    break
                end += 1
            return items[:end] if name == "takeWhile" else items[end:]
        if name == "partition":
            yes, no = [], []
            for item in items:
                matches = boolean(self.call(callback, [(None, item)]))
                (yes if matches else no).append(item)
            return TupleValue((yes, no))
        result = []
        count = 0
        for item in items:
            value = self.call(callback, [(None, item)])
            if name == "map":
                result.append(value)
            elif name == "flatMap":
                result.extend(value)
            elif name == "all":
                if not boolean(value):
                    return False
            elif boolean(value):
                if name == "any":
                    return True
                if name == "find":
                    return Case("Option", "Some", (item,))
                if name == "count":
                    count += 1
                else:
                    result.append(item)
        if name == "find":
            return Case("Option", "None", ())
        if name in ("any", "all"):
            return name == "all"
        return count if name == "count" else result

    def call(self, fn, args, site=None, *, transfer=None):
        if isinstance(fn, lazy_ops.Memo):
            return fn.call(self, args)
        if isinstance(fn, BoundCall):
            key = fn.member.parts[0]
            receiver = fn.receiver
            if fn.kind == "extension":
                return self.call(Function(key), [(None, receiver)] + args, site, transfer=transfer)
            if fn.kind == "orElse":
                if len(args) != 1:
                    raise Unsupported("orElse requires one argument")
                return receiver.fields[0] if receiver.tag in ("Some", "Ok") else args[0][1]
            self.offset = fn.member.offset
            values = [v for _, v in args]
            if key == "toString":
                return display(receiver)
            if key == "lazy" and isinstance(receiver, (list, range)):
                return lazy_ops.Pipeline(receiver, item=self.lazy_items.get(id(site)))
            if isinstance(receiver, lazy_ops.Pipeline):
                return receiver.invoke(self, key, values, self.lazy_items.get(id(site)))
            if isinstance(receiver, Case):
                return lib.case_call(self, receiver, key, values)
            if isinstance(receiver, std.VALUES):
                return std.invoke(self, receiver, key, values, Case)
            if isinstance(receiver, str) and (key in std.TEXT or key == "findAll"):
                if self.constant and key in std.REGEX:
                    raise Unsupported("regular expressions require a runtime call")
                return std.text(receiver, key, values)
            if isinstance(receiver, lib.Json):
                return lib.json_call(receiver, key, values)
            if isinstance(receiver, lib.Generator) or receiver == Function("Random"):
                if self.constant and not isinstance(receiver, lib.Generator):
                    raise Unsupported("ambient random operation in const")
                return lib.draw(receiver, key, values)
            if isinstance(receiver, str) and key in ("toIntOrNone", "toRatOrNone"):
                return lib.parse_number(receiver, key == "toRatOrNone")
            if isinstance(receiver, Collection):
                if transfer:
                    owner = transfer.incoming[1] if transfer.owns(receiver) else object()
                    result = receiver.invoke(key, values, equal, Case, TupleValue, owner=owner)
                    return transfer.publish(result, owner)
                return receiver.invoke(key, values, equal, Case, TupleValue)
            if isinstance(receiver, range):
                return range_call(receiver, key, values)
            if isinstance(receiver, list) and key != "join":
                if key in ("zip", "unzip", "chunked", "windowed", "first", "last", "get"):
                    return lib.sequence(receiver, key, values)
                if key == "average":
                    return lib.math_call(key, [receiver], self.context)
                if key in ("sum", "product"):
                    return self.aggregate(key, receiver, site)
                return array_call(receiver, key, values, equal)
            return text_call(receiver, key, values)
        if isinstance(fn, Function) and id(site) in self.selected:
            fn = replace(fn, target=self.selected[id(site)])
        if isinstance(fn, Composition):
            return self.call(fn.second, [(None, self.call(fn.first, args))])
        if isinstance(fn, Case) and not fn.fields and not args:
            return fn
        if isinstance(fn, Method):
            obj = fn.receiver
            start = obj.parent if isinstance(obj, Super) else obj.kind
            receiver = obj.instance if isinstance(obj, Super) else obj
            selected = self.objects.selected_methods.get(id(site), fn.selected)
            owner, target = self.objects.resolve_method(start, fn.key, fn.caller, selected)
            if self.objects.is_abstract(target):
                raise Unsupported(f"cannot call abstract method {fn.key}")
            return self.invoke(target, args, self.objects.environment(receiver, owner))
        if isinstance(fn, Closure):
            if len(fn.params) != len(args) or any(k for k, _ in args):
                raise Unsupported("lambda arguments")
            # Collection callbacks enter here without a direct argument expression.
            env = fn.env.copy()
            for (name, declared), (_, value) in zip(fn.params, args, strict=True):
                env[name] = self.coerce(value, declared) if declared is not None else value
            if fn.body.kind == "block":
                try:
                    self.block(fn.body, env)
                except Returned as result:
                    return result.args[0]
                return None
            return self.expr(fn.body, env)
        if not isinstance(fn, (Function, LocalFunction)):
            raise Unsupported("expected function")
        if fn.fixed:
            transfer = None
            if len(args) != sum(v is HOLE for _, v in fn.fixed) or any(k for k, _ in args):
                raise Unsupported("partial application arity")
            it = iter(args)
            args = [(k, next(it)[1] if v is HOLE else v) for k, v in fn.fixed]
        if any(v is HOLE for _, v in args):
            return replace(fn, fixed=tuple(args))
        if isinstance(fn, LocalFunction):
            return self.invoke(fn.function, args, fn.env.copy())
        name = fn.name
        target = self.tail_sites.get(id(site))
        if target is not None and (fn.target or self.functions.get(name)) is target:
            raise TailCall(target, args)
        if name.startswith("new ") and name[4:] in std.CONSTRUCTORS:
            return std.construct(name[4:], [v for _, v in args])
        if name == "new Random":
            return lib.Generator(args[0][1] & lib.MASK)
        if name in ("new Map", "new Set"):
            result = Collection(name[4:])
            owner = object() if transfer else None
            for item in args[0][1] if args else []:
                if result.kind == "Set":
                    result = result.put(item, None, equal, owner=owner)
                else:
                    result = result.put(item.items[0], item.items[1], equal, owner=owner)
            return transfer.publish(result, owner) if transfer else result
        if name.startswith("new "):
            return self.objects.construct(name[4:], args, fn.target)
        if fn.target is not None:
            return self.invoke(fn.target, args, self.globals.copy(), transfer=transfer)
        if len(self.groups.get(name, ())) > 1:
            raise Unsupported(f"unresolved overloaded function {name}")
        values = [v for _, v in args]
        if name.startswith("method "):
            if not values or not isinstance(values[0], Instance):
                raise Unsupported("expected method receiver")
            return self.call(self.objects.member(values[0], name[7:], None), args[1:], site)
        if name in self.tags:
            enum = self.tags[name]
            fields = self.enums[enum][name]
            given = self.bind_args(name, fields, args)
            if len(given) != len(fields):
                raise Unsupported(f"missing argument to {name}")
            return Case(enum, name, tuple(given[key] for key in fields))
        if name in self.aliases:
            if len(values) != 1:
                raise Unsupported(f"{name} requires one argument")
            alias = self.aliases[name]
            value = self.coerce(values[0], typename(alias.get("type")))
            self.conditions(alias, dict(self.globals, value=value))
            return Distinct(name, value)
        if name in lib.FUNCTIONS and name not in self.functions:
            if name in ("generate", "unfold"):
                return lazy_ops.Pipeline(values[0], name, values[1], item=self.lazy_items.get(id(site)))
            if name == "memoize":
                return lazy_ops.Memo(*values)
            if name == "utcNow":
                if self.constant or self.native.get(id(site)) != name:
                    raise Unsupported("clock operations require a direct runtime call")
                return std.utc_now()
            if name in ("assert", "assertEqual"):
                if not (values[0] if name == "assert" else equal(*values)):
                    raise Fault("AssertionError")
                return None
            if name in lib.CONSOLE:
                if self.constant or self.native.get(id(site)) != name:
                    raise Unsupported("console operations require a direct runtime call")
                return lib.console(name, values, display)
            if name in lib.MATH:
                return lib.math_call(name, values, self.context)
            if name == "parseJson":
                return lib.parse_json(values[0])
            if name == "toJson":
                return lib.to_json(values[0])
            if name == "toString":
                return display(values[0])
            return lib.parse_number(values[0], name == "toRatOrNone")
        if name in FILES:
            if self.constant or self.native.get(id(site)) != name:
                raise Unsupported("file operations require a direct runtime call")
            return self.text_files.invoke(name, values, Case)
        if name == "fetchText":
            if len(values) != 1 or not isinstance(values[0], str):
                raise Unsupported("fetchText requires a String URL")
            return Task(values[0])
        if name == "println":
            if self.constant:
                raise Unsupported("output in const")
            print(display(*values))
            return None
        if name in MATH_CALLS and name not in self.functions:
            if name == "sqrt":
                return numeric.sqrt(values[0], self.context)
            if name == "approxEqual":
                x, y, tolerance = map(Fraction, values)
                if tolerance < 0:
                    raise Fault("DomainError")
                return abs(x - y) <= tolerance
            return numeric.convert(values[0], name, self.context)
        builtins = {"String.format": format_string, "abs": abs, "int": int, "min": min, "max": max}
        if name in builtins:
            if name == "int":
                values[0] = underlying(values[0])
            if name != "String.format" and any(type(v) is bool for v in values):
                raise Unsupported("bool cannot be used as a number")
            if name in ("min", "max") and len(values) == 1:
                seq = values[0]
                if not seq:
                    raise Fault("IndexOutOfBounds")
                if isinstance(seq, list) and any(type(v) is bool for v in seq):
                    raise Unsupported("bool cannot be used as a number")
            if name == "abs" and isinstance(values[0], Decimal):
                return values[0].copy_abs()
            if name == "int" and isinstance(values[0], str):
                try:
                    return int(values[0])
                except ValueError as exc:
                    raise Fault("DomainError") from exc
            return builtins[name](*values)
        if name in ARRAY_OPS and name not in self.functions:
            if values and isinstance(values[0], Instance):
                return self.call(self.objects.member(values[0], name, None), args[1:], site)
            return self.array_call(name, values, transfer, site)
        if name not in self.functions:
            raise Unsupported("unknown function " + name)
        return self.invoke(self.functions[name], args, self.globals.copy(), transfer=transfer)

    def iterate(self, value):
        return value.iterate(self) if isinstance(value, lazy_ops.Pipeline) else value

    def coerce(self, value, typ):
        if isinstance(value, lazy_ops.Pipeline) and isinstance(typ, Applied):
            return value if typ.item == value.item else value.append("coerce", typ.item, typ.item)
        if type(value) in numeric.KINDS and typ in numeric.CONVERSIONS:
            return numeric.convert(value, typ, self.context)
        if isinstance(value, TupleValue) and isinstance(typ, Product):
            return TupleValue(tuple(self.coerce(v, t) for v, t in zip(value.items, typ.fields, strict=True)),
                              typ.labels or value.labels)
        if (isinstance(value, list) and isinstance(typ, Applied) and typ.name == "array"
                and (typ.item in numeric.CONVERSIONS or isinstance(typ.item, (Product, Applied)))):
            return [self.coerce(v, typ.item) for v in value]
        return value

    def parameters(self, name, params, args, env):
        names = [p.parts[1] for p in params]
        given = self.bind_args(name, names, args)
        for p, key in zip(params, names):
            if key not in given and not p.get("expr"):
                raise Unsupported("missing argument " + key)
            value = given[key] if key in given else self.expr(p.get("expr"), env)
            env[key] = self.coerce(value, typename(p.get("type")))
        return env

    def invoke(self, f, args, env, *, transfer=None):
        steps = 0
        while True:
            try:
                return self.invoke_once(f, args, env, transfer)
            except TailCall as again:
                if again.args[0] is not f:
                    raise
                steps += 1
                if self.constant and steps > 100000:
                    raise Unsupported("constant evaluation step limit")
                args, env, transfer = again.args[1], self.globals.copy(), None

    def invoke_once(self, f, args, env, transfer):
        params = f.get("parameters").all("parameter")
        env = self.parameters(f.parts[1], params, args, env)
        owner = env.get("@owner")
        signatures = list(self.objects.lineage(owner, f))

        def verify(post):
            for scope, signature in reversed(signatures):
                rules = signature.get("contracts").all("contract")
                self.contracts(rules, {**env, "@owner": scope}, post)

        verify(False)
        if transfer and transfer.summary and transfer.summary.function is f:
            # The checked summary covers an expression or a single return.
            value = transfer.summary.body.execute(self, env, transfer)
        elif f.get("block"):
            try:
                self.block(f.get("block"), env.copy())
                value = None
            except Returned as ret:
                value = ret.args[0]
        else:
            value = self.expr(f.get("expr"), env)
        if f.get("type"):
            value = self.coerce(value, typename(f.get("type")))
        if any(sig.get("type") and list(sig.get("type").words()) == ["Self"] for _, sig in signatures):
            if not isinstance(value, Instance) or value.kind != env["this"].kind:
                raise Unsupported("Self must preserve the receiver class")
        env["return"] = value
        verify(True)
        return value

    def contracts(self, rules, env, post):
        for rule in rules:
            debug = "debug" in rule.parts
            if (debug and not self.debug) or ("return" in rule.words()) != post:
                continue
            if not boolean(self.expr(rule.get("expr"), env)):
                self.offset = rule.offset
                if debug:
                    raise Unsupported("debug assertion failed")
                raise Fault("PostconditionViolation" if post else "PreconditionViolation")

    def conditions(self, node, env):
        for condition in node.all("condition"):
            if not boolean(self.expr(condition.get("expr"), env)):
                raise Fault("ConstraintViolation")

    def bind(self, node, env):
        if id(node) in self.constants:
            env[node.parts[node.parts.index("=") - 1]] = self.constants[id(node)]
            return
        saved = self.constant
        self.constant |= node.kind == "constant"
        try:
            value = self.expr(node.get("expr"), env)
            value = self.coerce(value, self.tuple_types.get(id(node)))
            if node.get("unpack"):
                keys = [s.parts[0] for s in node.get("unpack").all("slot")]
                env.update((k, v) for k, v in zip(keys, value.items, strict=True) if k != "_")
            else:
                env[node.parts[node.parts.index("=")-1]] = value
            self.conditions(node, env)
        finally:
            self.constant = saved

    def loop(self, node, env):
        if self.constant:
            raise Unsupported("loop requires a runtime call")
        states = node.all("loopState")
        for state in states:
            self.bind(state, env)
        keys = [state.parts[1] for state in states]
        test = node.get("expr")
        body = node.get("loopBody")
        updates = body.all("expr")
        while boolean(self.expr(test, env)):
            local = env.copy()
            self.block(body, local)
            values = [self.expr(expr, local) for expr in updates]
            env.update(zip(keys, values, strict=True))

    def block(self, block, env):
        if plan := self.blocks.get(id(block)):
            return plan.execute(self, env)
        for stmt in block.all("statement"):
            self.offset = stmt.offset
            if fn := stmt.get("function"):
                key = fn.parts[1]
                local = LocalFunction(fn, env.copy())
                local.env[key] = local
                env[key] = local
            elif stmt.get("binding") or stmt.get("constant"):
                self.bind(stmt.get("binding") or stmt.get("constant"), env)
            elif loop := stmt.get("loopStmt"):
                self.loop(loop, env)
            elif loop := stmt.get("foreachStmt"):
                for value in self.iterate(self.expr(loop.get("expr"), env)):
                    if loop.get("type"):
                        value = self.coerce(value, typename(loop.get("type")))
                    self.block(loop.get("block"), {**env, loop.parts[3]: value})
            elif stmt.parts[0] == "return":
                raise Returned(self.expr(stmt.get("expr"), env) if stmt.get("expr") else None)
            elif stmt.parts[0] == "_" or stmt.parts[0] == stmt.get("expr"):
                value = self.expr(stmt.get("expr"), env)
                if value is not None and stmt.parts[0] != "_":
                    raise Unsupported("discard non-void result with _ =")
            else:
                raise Unsupported("statement")

    def arguments(self, args, env):
        pairs = []
        for group in args.parts[1:-1]:
            if isinstance(group, Node):
                for arg in group.all("arg") + group.all("namedArg"):
                    if "..." in arg.parts:
                        values = spread(self.expr(arg.get("expr"), env))
                        pairs.extend((None, item) for item in values)
                        continue
                    key = arg.parts[0] if arg.kind == "namedArg" else None
                    value = self.expr(arg.get("expr"), env) if arg.get("expr") else HOLE
                    pairs.append((key, value))
        return pairs

    def resolve_member(self, value, member, env):
        key = member.parts[0]
        if (isinstance(value, Super) or isinstance(value, Instance) and
                (key in self.objects.layouts[value.kind].fields or
                 key in self.objects.layouts[value.kind].methods)):
            return self.objects.member(value, key, env.get("@owner"), member)
        if self.native.get(id(member)) == key:
            return BoundCall("native", value, member)
        if isinstance(value, Case) and value.enum in ("Option", "Result") and key == "orElse":
            return BoundCall("orElse", value, member)
        if isinstance(value, TupleValue) and key in value.labels:
            return value.items[value.labels.index(key)]
        if isinstance(key, str) and (key in self.functions or key in ARRAY_OPS):
            return BoundCall("extension", value, member)
        if value == Function("String") and key == "format":
            return Function("String.format")
        raise Unsupported(f"member {key}")

    def postfix(self, node, env):
        value = self.expr(node.parts[0], env)
        rest = iter(node.parts[1:])
        for suffix in rest:
            if suffix == ".":
                member = next(rest)
                if member == "with":
                    next(rest)
                    updates = []
                    for part in rest:
                        if part == ")":
                            break
                        if isinstance(part, Node):
                            updates.append(part)
                    value = self.objects.update(value, updates, env)
                    continue
                value = self.resolve_member(value, member, env)
            elif suffix == "[":
                index_expr = next(rest)
                suffix_offset = index_expr.offset
                index = self.expr(index_expr, env)
                next(rest)
                value = self.index(value, index, suffix_offset)
            else:
                value = self.call(value, self.arguments(suffix, env), suffix)
        return value

    def index(self, value, index, suffix_offset):
        items = value.items if isinstance(value, TupleValue) else value
        if type(index) is not int or not isinstance(items, (list, tuple, str)):
            raise Unsupported("expected an integer index and an indexable value")
        # Negative indices count from the end. Check before normalizing to avoid wrapping twice.
        if not -len(items) <= index < len(items):
            self.offset = suffix_offset
            raise Fault("IndexOutOfBounds")
        return items[index if index >= 0 else len(items) + index]

    def expr(self, node, env):
        plan = self.plans.get(id(node))
        if plan is not None:
            return plan.execute(self, env)
        # Grammar precedence levels with no operation need no Python stack frame.
        # Stop at any conversion, overload selection or separately compiled child.
        while (node.kind != "nameUse" and len(node.parts) == 1 and isinstance(node.parts[0], Node)
               and id(node) not in self.coercions and id(node) not in self.selected
               and id(node.parts[0]) not in self.plans):
            node = node.parts[0]
        value = self.eval_node(node, env)
        typ = self.coercions.get(id(node))
        return self.coerce(value, typ) if typ is not None else value

    def lookup(self, name, env):
        if name in env:
            return env[name]
        if "this" in env:
            layout = self.objects.layouts[env["this"].kind]
            if name in layout.fields or name in layout.methods:
                return self.objects.member(env["this"], name, env["@owner"])
        if name == "pi" and name not in self.functions:
            return numeric.pi(self.context.prec)
        if name in lib.FUNCTIONS or name == "Random" or name in MATH_CALLS or name in self.functions or name in self.aliases or name in ARRAY_OPS or name in FILES or name in (
                "println", "fetchText", "int", "abs", "min", "max", "String"):
            return Function(name)
        if any(name in table.methods for table in self.objects.layouts.values()):
            return Function("method " + name)
        raise Unsupported("unknown identifier " + name)

    def literal(self, x):
        if x in ("true", "false"):
            return x == "true"
        if x.startswith('"'):
            return unescape(x[1:-1])
        if x[0].isdigit():
            return numeric.literal(x, self.context)
        raise Unsupported(x)

    @staticmethod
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

    def super_value(self, env):
        parent = self.objects.layouts[env["@owner"]].parent
        if not parent:
            raise Unsupported("no superclass")
        return Super(env["this"], parent)

    def task_action(self, op, x, offset):
        if self.constant:
            raise Unsupported("task execution in const")
        self.offset = offset
        return self.tasks.start(x) if op == "spawn" else self.tasks.wait(x)

    def operator_call(self, term, value, right, env):
        target = self.operators[id(term)]
        if isinstance(target, str):
            method = self.objects.member(value, target, env.get("@owner"))
            return self.call(method, [(None, right)], term)
        return self.invoke(target, [(None, value), (None, right)], self.globals.copy())

    def eval_node(self, node, env):
        k, p = node.kind, node.parts
        self.offset = node.offset
        if k == "creation":
            cls = node.get("namedType")
            name = cls.parts[0] if cls else self.objects.creation_names[id(node)]
            return self.call(Function("new " + name, target=self.objects.selected_ctors.get(id(node))),
                             self.arguments(node.get("arguments"), env))
        if k == "lambda":
            params = [(p[0], None)] if p[0] != "(" else [
                (arg.parts[-1], typename(arg.get("type")) if arg.get("type") else None)
                for arg in node.all("lambdaArg")]
            return Closure(params, node.get("expr") or node.get("block"), env.copy())
        if k == "matchExpr":
            return self.match_expr(node, env)
        if k == "nameUse":
            if generic := node.get("genericCall"):
                args = self.arguments(generic.get("arguments"), env)
                return self.call(Function(generic.parts[0]), args, generic)
            return self.lookup(p[0], env)
        if k == "interpolated":
            return "".join(display(self.expr(x, env)) if isinstance(x, Node) else unescape(x)
                           for x in p[1:-1] if x not in ("{", "}"))
        if k == "group":
            values = tuple(self.expr(x, env) for x in node.all("expr"))
            return values[0] if len(values) == 1 else TupleValue(values)
        if k == "array":
            items = []
            for part in node.all("argValue"):
                value = self.expr(part.get("expr"), env)
                if "..." in part.parts:
                    items.extend(spread(value))
                else:
                    items.append(value)
            return items
        if k == "atom" and isinstance(p[0], str):
            x = p[0]
            if x == "this":
                return env[x]
            if x == "super":
                return self.super_value(env)
            if x == "return":
                return env[x]
            return self.literal(x)
        if len(p) == 1 and isinstance(p[0], Node):
            value = self.expr(p[0], env)
            if isinstance(value, Function) and id(node) in self.selected:
                return replace(value, target=self.selected[id(node)])
            return value
        if k == "postfix":
            return self.postfix(node, env)
        if k == "prefix":
            if p[0] == "try":
                try:
                    return Case("Result", "Ok", (self.expr(p[1], env),))
                except Fault as failure:
                    return Case("Result", "Err", (failure,))
            x = self.expr(p[1], env)
            if p[0] in ("spawn", "await"):
                return self.task_action(p[0], x, node.offset)
            return self.unary(p[0], x)
        if k == "conditional":
            return self.expr(p[2] if boolean(self.expr(p[0], env)) else p[4], env)
        if k in ("conjunction", "disjunction"):
            tests = (boolean(self.expr(x, env)) for x in p[::2])
            return all(tests) if k == "conjunction" else any(tests)
        if k == "comparison" and len(p) == 2:
            prev = self.expr(p[0], env)
            tail = p[1].parts
            for op, term in zip(tail[::2], tail[1::2]):
                current = self.expr(term, env)
                if not binary(op, prev, current):
                    return False
                prev = current
            return True
        if k in ("product", "sum", "power", "comparison", "rangeExpr", "equality", "shift"):
            value = self.expr(p[0], env)
            for op, term in zip(p[1::2], p[2::2]):
                right = self.expr(term, env)
                self.offset = node.offset
                target = self.operators.get(id(term))
                if target is None:
                    value = binary(op, value, right, self.context)
                else:
                    value = self.operator_call(term, value, right, env)
            return value
        raise Unsupported(k)


if __name__ == "__main__":
    if sys.argv[1:2] in (["add"], ["remove"], ["install"]):
        sys.argv.insert(1, "pkg")
    if sys.argv[1:2] == ["fmt"]:
        from formatter import command as format_command
        sys.exit(format_command(sys.argv[2:]))
    if sys.argv[1:2] == ["pkg"]:
        try:
            command(sys.argv[2:], Machine)
        except (PackageError, OSError, ValueError, SyntaxError, Unsupported, RuntimeError) as exc:
            sys.exit(str(exc))
        sys.exit(0)
    cli = argparse.ArgumentParser(description=__doc__, epilog="Packages: unifer.py pkg --help. Formatting: unifer.py fmt --help")
    cli.add_argument("--precision", type=int, default=numeric.DEFAULT_PRECISION, help="real significant digits (1..10000, default 34)")
    cli.add_argument("--npm-bindings", action="append", type=Path, default=[], metavar="FILE",
                     help="enable an explicitly trusted npm profile for this file (repeatable)")
    cli.add_argument("--locked", action="store_true", help="require matching unifer.lock.json")
    cli.add_argument("file", type=Path, nargs="?", help="Unifer file (default: interactive session)")
    cli.add_argument("--repl", action="store_true", help="start an interactive session")
    cli.add_argument("--engine", choices=("ir", "ast"), default="ir",
                     help="execute checked expression IR (default) or use the tree walker")
    cli.add_argument("--parallel-processes", action="store_true",
                     help="use worker processes for eligible scalar parallel calls in a single file")
    cli.add_argument("--no-opt", action="store_true", help="disable expression IR optimizations")
    exports = cli.add_mutually_exclusive_group()
    exports.add_argument("--emit-ir-json", dest="target", action="store_const", const="json",
                         help="export standalone int/bool IR as JSON")
    exports.add_argument("--emit-c", dest="target", action="store_const", const="c",
                         help="emit a standalone C99 source file using GMP")
    exports.add_argument("--run-native", dest="target", action="store_const", const="run-native",
                         help="compile with the local C99 compiler and GMP, then run")
    exports.add_argument("--run-js", dest="target", action="store_const", const="run-js",
                         help="run generated JavaScript with Node.js and trusted local dependencies")
    for target, description in (("web-ir-json", "Web IR JSON"), ("ts", "TypeScript module"), ("js", "ES2020 module"),
                                ("html", "offline browser runner including entry source")):
        exports.add_argument("--emit-" + target, dest="target", action="store_const", const=target,
                             help="export checked program as " + description)
    cli.add_argument("--emit-ir", action="store_true", help="list checked expression IR without running main")
    cli.add_argument("--effects", action="store_true", help="show inferred body effects without running")
    cli.add_argument("--check", action="store_true", help="check without running")
    cli.add_argument("--debug", action="store_true", help="evaluate where debug")
    runners = cli.add_mutually_exclusive_group()
    runners.add_argument("--test", action="store_true", help="run entry-file test_* functions")
    runners.add_argument("--bench", type=int, metavar="N", help="time N calls to each bench_* function")
    cli.add_argument("--allow-list", type=Path, action="append", default=[], help="allow directory names only")
    cli.add_argument("--allow-read", type=Path, action="append", default=[], help="allow readText by base name")
    cli.add_argument("--allow-write", type=Path, action="append", default=[], help="allow writeText to create a new file by base name")
    hosts = cli.add_mutually_exclusive_group()
    hosts.add_argument("--responses", type=Path, help="read URL responses from a JSON file without network access")
    hosts.add_argument("--allow-url", action="append", help="allow GET of this exact HTTPS URL (repeatable)")
    args = cli.parse_args()
    suite = args.test or args.bench is not None
    if suite and (not args.file or args.target or args.emit_ir or args.check or args.effects):
        cli.error("test and benchmark modes require a file and no other action")
    if args.bench is not None and args.bench < 1:
        cli.error("--bench needs a positive iteration count")
    if not 1 <= args.precision <= 10000:
        cli.error("--precision must be between 1 and 10000")
    if args.npm_bindings and not args.file:
        cli.error("--npm-bindings requires a file")
    try:
        npm = npm_bridge.Registry(args.npm_bindings) if args.npm_bindings else npm_bridge.DEFAULT
    except (OSError, ValueError, RecursionError) as exc:
        cli.error(str(exc))
    if args.repl and args.file:
        cli.error("--repl does not take a file")
    if args.target in ("run-native", "run-js") and args.check:
        cli.error(f"--{args.target} cannot be combined with --check")
    if args.target in ("run-native", "c") and (args.allow_list or args.allow_url or args.responses):
        cli.error("native output does not support directory or network grants")
    if args.target == "c" and (args.allow_read or args.allow_write):
        cli.error("pass --allow-read and --allow-write when running the compiled executable")
    if args.target and (args.emit_ir or args.effects or args.engine != "ir" or not args.file):
        cli.error("code export requires a file, the ir engine and no other listing")
    if args.emit_ir and (not args.file or args.engine != "ir"):
        cli.error("--emit-ir requires a file and the ir engine")
    if not args.file and (args.check or args.effects):
        cli.error("--check and --effects require a file")
    try:
        host = (fixture_host(args.responses) if args.responses else
                https_host(args.allow_url) if args.allow_url else None)
    except (ValueError, OSError) as exc:
        cli.error(str(exc))
    if args.file is None:
        if args.parallel_processes:
            cli.error("--parallel-processes requires a source file")
        if args.locked:
            cli.error("--locked requires a package")
        if args.allow_read or args.allow_write or args.allow_list:
            cli.error("file grants require a source file")
        from repl import interact
        from functools import partial
        sys.exit(interact(partial(Machine, precision=args.precision, engine=args.engine, optimize=not args.no_opt), display, args.debug, host))
    try:
        if args.target in ("js", "ts", "html", "run-js", "web-ir-json"):
            if args.target == "run-js" and (args.allow_url or args.allow_read or args.allow_write or args.allow_list):
                cli.error("--run-js supports --responses and explicit JS hosts only")
            # Compilation checks types without granting ambient host authority.
            if host is None:
                def host(url):
                    raise Fault("PermissionDenied")
        machine = Machine.from_file(args.file, args.debug, fetch_text=host, precision=args.precision, engine=args.engine, optimize=not args.no_opt, npm=npm)
        machine.use_processes = args.parallel_processes
        npm = machine.project.npm
        graph = machine.project.packages
        npm_root = machine.project.entry.parent
        if args.locked:
            if not machine.project.packages:
                cli.error("--locked requires a package")
            machine.project.packages.verify(machine.project)
        try:
            machine.text_files = TextFiles(args.allow_read, args.allow_write, args.allow_list)
        except ValueError as exc:
            cli.error(str(exc))
        if suite:
            machine.run(check_only=True, suite=True)
            sys.exit(0 if machine.run_suite(args.bench) else 1)
        machine.run(args.check or args.effects or args.emit_ir or args.target is not None)
        if args.target:
            import json
            import scalar_ir
            program = scalar_ir.export(machine, web=args.target != "json")
            if graph and graph.npm and args.target in ("run-js", "html"):
                import npm_project
                if not args.locked:
                    npm_project.installed(graph.root, graph.npm)
                npm_root = npm_project.location(graph.root)
            if args.target in ("c", "run-native"):
                import native_c
                output = native_c.emit(program)
                if args.target == "run-native":
                    try:
                        sys.exit(native_c.run(output, machine.text_files.grants))
                    except OSError as exc:
                        sys.exit(f"native execution failed: {exc}")
            elif args.target in ("json", "web-ir-json"):
                output = json.dumps(program, indent=2)
            else:
                import ir_ts
                if args.target == "html":
                    params = [[p.parts[1] for p in f.get("parameters").all("parameter")]
                              for item in program["functions"][:program["public"]]
                              for f in [machine.functions[item["name"]]]]
                    output = ir_ts.html(program, machine.project.original[machine.project.entry], params,
                                        npm_root=npm_root, npm=npm)
                elif args.target == "run-js":
                    import subprocess
                    source = ir_ts.emit(program, typed=False, npm=npm)
                    if args.responses:
                        fixture = json.dumps(args.responses.read_text(encoding="utf-8"))
                        source += f"\nconst responses = JSON.parse({fixture});\n"
                        source += "await run(undefined,{fetchText: url => responses[url]});\n"
                    else:
                        source += "\nawait run();\n"
                    proc = subprocess.run(["node", "--input-type=module"], cwd=npm_root,
                                          input=source.encode("utf-8"))
                    sys.exit(proc.returncode)
                else:
                    output = ir_ts.emit(program, typed=args.target == "ts", npm=npm)
            sys.stdout.buffer.write((output + "\n").encode("utf-8"))
        if args.emit_ir:
            for line in machine.ir_listing():
                print(line)
        if args.effects:
            for name, effects in machine.effects.items():
                print(name, "{" + ", ".join(effects) + "}")
    except (PackageError, ModuleError) as exc:
        sys.exit(str(exc))
    except SyntaxError as exc:
        match = SYNTAX.match(str(exc))
        if match:
            at = sum(len(x)+1 for x in machine.source.split('\n')[:int(match[1])-1]) + int(match[2])-1
            sys.exit(f"{machine.project.describe(at)}: {match[3]}")
        sys.exit(f"{args.file}: {exc}")
    except (OSError, UnicodeError) as exc:
        sys.exit(f"{args.file}: {exc}")
    except StaticError as exc:
        sys.exit(f"{machine.project.describe(machine.offset)}: type error: {exc}")
    except Unsupported as exc:
        sys.exit(f"{machine.project.describe(machine.offset)}: unsupported or invalid: {exc}")
    except (Fault, ArithmeticError, ValueError, TypeError, LookupError,
            AttributeError, StopIteration, RecursionError) as exc:
        sys.exit(f"{machine.project.describe(machine.offset)}: {exc}")
