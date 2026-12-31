"""Execute checked Unifer programs via syntax trees or optimized expression plans."""
from dataclasses import replace

from diagnostics import Fault, Unsupported, StaticError
import frontend
from grammar.parser import Node, check, location
from intrinsics import ARRAY_OPS, MATH_CALLS
import lazy_ops
import library_ops as lib
from modules import Project, ModuleError
import npm_bridge
import numeric
from objects import Instance, Method, Objects, Super
from runtime_calls import bound_call, builtin_call
from runtime_values import (BoundCall, Closure, Composition, Function, HOLE, LocalFunction,
                            Returned, TailCall, binary, boolean, display, equal, literal, spread, unary, unescape)
import standard_values as std
from taskhost import Task, TaskScope, fixture_host, https_host
from type_model import Applied, Product, typename
from valueops import Case, Collection, Distinct, FILES, TextFiles, TupleValue, keyed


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
        self.context = numeric.context(precision)
        self.text_files = TextFiles()
        self.fetch_text = fetch_text
        self.source, self.debug = source, debug
        self.project = None
        self._reset_program()

    def _reset_program(self):
        """Discard state keyed by syntax identity, retaining the source and host settings."""
        self._started = False
        self.checked = frontend.AnalysisTables()
        self.plans, self.blocks = {}, {}
        self.groups, self.effects, self.effect_reports = {}, {}, {}
        self.globals, self.functions, self.aliases = {}, {}, {}
        self.enums, self.tags = {}, {}
        self.offset = 0
        self.constant = False
        self.constants = {}
        self.objects = Objects(self)

    def resolve(self, root, entry=None, *, interactive=False):
        if self._started:
            self._reset_program()
        self._started = True
        return frontend.resolve(self, root, entry, interactive=interactive)

    def analyze(self, root, checker, entry=None):
        return frontend.analyze(self, root, checker, entry)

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

    def inspect_effects(self):
        """Resolve and check effects without evaluating constants or requiring a host."""
        if self._started:
            self._reset_program()
        root = check(self.source, tree=True)
        frontend.check_effects(self.resolve(root))
        return self.effect_reports

    def prepare(self):
        """Check the complete source before choosing an execution or export root."""
        if self._started:
            self._reset_program()
        root = check(self.source, tree=True)
        self.analyze(root, self.resolve(root))

    def run(self, check_only=False, *, suite=False):
        self.prepare()
        if not suite and "main" in self.functions:
            self.require_host(self.effects["main"], self.functions["main"].offset)
        if check_only:
            return
        if "Npm" in self.effects.get("main", ()):
            raise Unsupported("npm calls require --run-js with trusted dependencies or Web export")
        with TaskScope(self.fetch_text) as self.tasks:
            self.call(Function("main"), [])

    def check_arms(self, node, name):
        frontend.check_arms(self, node, name)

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
        acc = self.coerce(int(product), self.checked.aggregate_types.get(id(site), "int"))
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
            return bound_call(self, fn, args, site, transfer)
        if isinstance(fn, Function) and id(site) in self.checked.selected:
            fn = replace(fn, target=self.checked.selected[id(site)])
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
        target = self.checked.tail_sites.get(id(site))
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
        return builtin_call(self, name, args, values, site, transfer)

    def iterate(self, value):
        return value.iterate(self) if isinstance(value, lazy_ops.Pipeline) else value

    def coerce(self, value, typ):
        if isinstance(value, lazy_ops.Pipeline) and isinstance(typ, Applied):
            return value if typ.item == value.item else value.append("coerce", typ.item, typ.item)
        if type(value) in numeric.KINDS and typ in numeric.CONVERSIONS:
            return numeric.convert(value, typ, self.context)
        if isinstance(value, TupleValue) and isinstance(typ, Product):
            return TupleValue(tuple(self.coerce(v, t) for v, t in zip(value.items, typ.fields, strict=True)),
                              typ.labels)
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
            value = self.coerce(value, self.checked.tuple_types.get(id(node)))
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
        if self.checked.native.get(id(member)) == key:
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
               and id(node) not in self.checked.coercions and id(node) not in self.checked.selected
               and id(node.parts[0]) not in self.plans):
            node = node.parts[0]
        value = self.eval_node(node, env)
        typ = self.checked.coercions.get(id(node))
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
        return literal(x, self.context)

    unary = staticmethod(unary)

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
        target = self.checked.operators[id(term)]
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
            if isinstance(value, Function) and id(node) in self.checked.selected:
                return replace(value, target=self.checked.selected[id(node)])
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
                target = self.checked.operators.get(id(term))
                if target is None:
                    value = binary(op, value, right, self.context)
                else:
                    value = self.operator_call(term, value, right, env)
            return value
        raise Unsupported(k)


if __name__ == "__main__":
    from unifer_cli import main
    main(Machine, display)
