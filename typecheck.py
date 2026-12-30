"""Conservative, pre-execution checks for the interpreter's supported subset.

None means that the prototype cannot yet infer the type. It never denotes void.
"""
from dataclasses import dataclass
import re

from grammar.parser import Node
from objects import Unsupported

NUMERIC = {"nat", "int", "rat"}


class StaticError(Unsupported):
    pass


@dataclass(frozen=True)
class Product:
    fields: tuple
    labels: tuple = ()


@dataclass(frozen=True)
class Applied:
    name: str
    item: object


def unwrap(node):
    while len(node.parts) == 1 and isinstance(node.parts[0], Node):
        node = node.parts[0]
    return node


def typename(node):
    if not node:
        return "void"
    typ = unwrap(node)
    if typ.kind == "namedType" and typ.parts[0] == "Array" and typ.all("typeArg"):
        return Applied("array", typename(typ.get("typeArg").get("type")))
    if typ.kind == "tupleType":
        items = typ.all("element")
        return Product(tuple(typename(x.get("type")) for x in items),
                       tuple(x.parts[1] if len(x.parts) > 1 else None for x in items))
    if len(typ.parts) == 1 and typ.kind in ("simpleType", "namedType"):
        return typ.parts[0]
    return None


class Checker:
    def __init__(self, machine):
        self.vm = machine
        self.classes = machine.objects.layouts
        # Call sites are keyed by syntax node identity, not by identifier spelling.
        self.calls = {}
        self.tuple_indices = set()
        self.fields = {}
        self.cases = {}
        self.globals = {}
        self.owner = None
        self.generic = set()

    def fail(self, node, message):
        self.vm.offset = node.offset
        raise StaticError(message)

    def fits(self, want, got):
        if want is None or got is None or want in self.generic or got in self.generic:
            return True
        if want == got or (want == "rat" and got in NUMERIC):
            return True
        if want == "int" and got == "nat":
            return True
        if isinstance(want, Applied) and isinstance(got, Applied):
            return want.name == got.name and self.fits(want.item, got.item)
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

    def require(self, node, want, got):
        if want == "nat" and got == "int":
            raw = list(node.words())
            if len(raw) == 1 and raw[0].isdigit():
                return
        if not self.fits(want, got):
            self.fail(node, f"expected {want}, got {got}")

    def numeric(self, node, typ, integer=False):
        if not self.fits("int" if integer else "rat", typ):
            expected = "an integer" if integer else "a number"
            self.fail(node, f"expected {expected}, got {typ}")

    def join(self, node, left, right):
        if left is None or right is None:
            return None
        if self.fits(left, right):
            return left
        if self.fits(right, left):
            return right
        self.fail(node, f"incompatible branches: {left} and {right}")

    def run(self, root):
        for decl in root.parts:
            d = decl.parts[-1]
            for v in d.all("variant"):
                tag = v.parts[0]
                self.cases[tag] = [typename(t) for t in v.all("type")]
                if not self.cases[tag]:
                    self.globals[tag] = d.parts[1]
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
        names = set()
        for decl in root.parts:
            if c := decl.get("constant"):
                self.binding(c, self.globals, names)
        for fn in self.vm.functions.values():
            self.function(fn, self.globals)
        for name, d in self.vm.objects.decls.items():
            self.owner = name
            layout = self.classes[name]
            env = {**self.globals, "this": name, "super": layout.parent}
            env.update({k: self.fields[owner, k] for k, (owner, _) in layout.fields.items()})
            init = env.copy()
            if primary := d.get("primary"):
                self.params([p.get("parameter") for p in primary.all("fieldParam")], init)
            if layout.parent:
                self.construct(d, layout.parent, init)
            for member in d.all("member"):
                if f := member.get("function"):
                    self.function(f, env)
                if ctor := member.get("constructor"):
                    self.function(ctor, env)
                if field := member.get("field"):
                    if expr := field.get("expr"):
                        self.require(expr, typename(field.get("type")), self.infer(expr, init))
                    self.conditions(field, env)
                self.conditions(member, env)
        self.owner = None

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
                self.require(default, typ, self.infer(default, env))
            elif optional:
                self.fail(p, "required parameter after default")
            env[key] = typ

    def function(self, fn, scope):
        env = scope.copy()
        tp = fn.get("typeParams")
        self.generic = set(tp.parts[1:-1:2]) if tp else set()
        self.params(fn.get("parameters").all("parameter"), env)
        result = typename(fn.get("type"))
        if result == "Self":
            if not self.owner:
                self.fail(fn, "Self requires a receiver")
            result = self.owner
        for c in fn.get("contracts").all("contract"):
            if result == "void" and "return" in c.words():
                self.fail(c, "void has no return value")
            self.condition(c, {**env, "return": result})
        if expr := fn.get("expr"):
            self.require(expr, result, self.infer(expr, env))
        elif not self.block(fn.get("block"), env, result) and result != "void":
            self.fail(fn, f"missing return of {result}")
        self.generic = set()

    def condition(self, c, env):
        expr = c.get("expr")
        self.require(expr, "bool", self.infer(expr, env))

    def conditions(self, node, env):
        for c in node.all("condition"):
            self.condition(c, env)

    def binding(self, node, env, names):
        expr = node.get("expr")
        got = self.infer(expr, env)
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
                typ = typename(node.get("type"))
                self.require(expr, typ, got)
                got = typ
            items = [got]
        for key, typ in zip(keys, items):
            if key == "_":
                continue
            if key in names or (env is self.globals and (key in self.vm.functions or key in self.vm.tags)):
                self.fail(node, f"duplicate binding {key}")
            names.add(key)
            env[key] = typ
            env.pop(("@partial", key), None)
            env.pop(("@lambda", key), None)
            value = unwrap(expr)
            if not unpack and value.kind == "lambda":
                env["@lambda", key] = value
            if not unpack and value.kind in ("postfix", "creation") and isinstance(value.parts[-1], Node):
                call = self.calls.get(id(value if value.kind == "creation" else value.parts[-1]))
                if call and any(x is None for _, (x, _) in call[1]):
                    env["@partial", key] = call
        self.conditions(node, env)

    def field(self, node, receiver, key):
        if receiver not in self.classes:
            return None
        fields = self.classes[receiver].fields
        if key not in fields:
            self.fail(node, f"unknown field {receiver}.{key}")
        owner, visibility = fields[key]
        self.vm.objects.visible(owner, visibility, self.owner)
        return self.fields[owner, key]

    def block(self, block, env, result):
        names = set()
        returned = False
        for stmt in block.all("statement"):
            if binding := stmt.get("binding") or stmt.get("constant"):
                self.binding(binding, env, names)
            elif loop := stmt.get("foreachStmt"):
                seq = self.infer(loop.get("expr"), env)
                typ = seq.item if isinstance(seq, Applied) else None
                if loop.get("type"):
                    declared = typename(loop.get("type"))
                    self.require(loop, declared, typ)
                    typ = declared
                self.block(loop.get("block"), {**env, loop.parts[3]: typ}, result)
            elif stmt.parts[0] == "return":
                expr = stmt.get("expr")
                self.require(stmt, result, self.infer(expr, env) if expr else "void")
                returned = True
            elif expr := stmt.get("expr"):
                value = self.infer(expr, env)
                if stmt.parts[0] == "this":
                    self.require(expr, self.field(stmt, self.owner, stmt.parts[2]), value)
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
                        args.append((key, (expr, self.infer(expr, env) if expr else None)))
        return args

    def validate(self, node, name, params, args):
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
                self.require(arg, typename(p.get("type")), got)

    def construct(self, node, name, env):
        args = self.arguments(node.get("arguments"), env)
        decl = self.vm.objects.decls.get(name)
        if not decl:
            self.fail(node, f"unknown class {name}")
        params = []
        if primary := decl.get("primary"):
            params = [p.get("parameter") for p in primary.all("fieldParam")]
        for member in decl.all("member"):
            if ctor := member.get("constructor"):
                params = ctor.get("parameters").all("parameter")
        self.calls[id(node)] = (decl, args)
        self.validate(node, name, params, args)
        return name if all(x for _, (x, _) in args) else None

    def call(self, node, key, args, env, receiver=None):
        self.calls[id(node)] = (key, args)
        if not key:
            return None
        partial = any(x is None for _, (x, _) in args)
        if receiver in self.classes and key in self.classes[receiver].methods:
            fn = self.classes[receiver].methods[key][2]
        elif receiver is None and key in self.vm.tags:
            fields = self.vm.enums[self.vm.tags[key]][key]
            if not fields:
                self.fail(node, f"{key} is not callable")
            given = self.vm.bind_args(key, fields, args)
            if len(given) != len(fields):
                self.fail(node, f"missing argument to {key}")
            for label, typ in zip(fields, self.cases[key]):
                x, got = given[label]
                if x:
                    self.require(x, typ, got)
            return None if partial else self.vm.tags[key]
        elif receiver is None and key in self.vm.aliases:
            if len(args) != 1:
                self.fail(node, f"{key} requires one argument")
            self.require(node, typename(self.vm.aliases[key].get("type")), args[0][1][1])
            return None if partial else key
        elif receiver is None and key in ("println", "abs", "int"):
            if len(args) != 1:
                self.fail(node, f"{key} requires one argument")
            if partial:
                return None
            return {"println": "void", "abs": args[0][1][1], "int": "int"}[key]
        elif receiver is None and key in self.vm.functions:
            fn = self.vm.functions[key]
        elif receiver is None and self.owner and key in self.classes[self.owner].methods:
            receiver = self.owner
            fn = self.classes[receiver].methods[key][2]
        elif receiver is None and args and args[0][1][1] in self.classes:
            return self.call(node, key, args[1:], env, args[0][1][1])
        elif receiver is not None and key in self.vm.functions:
            fn = self.vm.functions[key]
            args = [(None, (node, receiver))] + args
        else:
            return None
        self.calls[id(node)] = (fn, args)
        if fn.get("typeParams"):
            return None
        self.validate(node, key, fn.get("parameters").all("parameter"), args)
        result = typename(fn.get("type"))
        if partial:
            return None
        return receiver if result == "Self" else result

    def postfix(self, node, env):
        atom = node.parts[0]
        value = self.infer(atom, env)
        name = atom.get("nameUse")
        key = name.parts[0] if name and not name.get("genericCall") else None
        closure = env.get(("@lambda", key))
        partial = env.get(("@partial", key))
        if key in env:
            key = None
        rest = iter(node.parts[1:])
        for suffix in rest:
            if suffix == "[":
                index = next(rest)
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
                else:
                    value = None
            elif suffix == ".":
                member = next(rest)
                if member == "with":
                    next(rest)
                    for update in rest:
                        if update == ")":
                            break
                        if isinstance(update, Node):
                            typ = self.field(update, value, update.parts[0])
                            expr = update.get("expr")
                            self.require(expr, typ, self.infer(expr, env))
                else:
                    label = member.parts[0]
                    if isinstance(value, Product) and label in value.labels:
                        value = value.fields[value.labels.index(label)]
                    elif value in self.classes and label in self.classes[value].fields:
                        value = self.field(member, value, label)
                    else:
                        args_node = next(rest, None)
                        if not isinstance(args_node, Node) or args_node.kind != "arguments":
                            if isinstance(value, Product):
                                self.fail(member, f"unknown tuple label {label}")
                            return None
                        args = self.arguments(args_node, env)
                        self.calls[id(args_node)] = (None, args)
                        if label == "orElse" and isinstance(value, Applied):
                            self.calls[id(args_node)] = ("Result.orElse", args)
                            if len(args) != 1:
                                self.fail(args_node, "orElse requires one argument")
                            value = value.item
                        elif key == "String" and label == "format":
                            self.calls[id(args_node)] = ("String.format", args)
                            value = "String"
                        elif value is not None:
                            value = self.call(args_node, label, args, env, value)
            else:
                args = self.arguments(suffix, env)
                if closure:
                    self.calls[id(suffix)] = (closure, args)
                    value = None
                elif partial:
                    target, fixed = partial
                    if len(args) != sum(x is None for _, (x, _) in fixed) or any(k for k, _ in args):
                        self.fail(suffix, "partial application arity")
                    fill = iter(args)
                    merged = [(k, next(fill)[1] if pair[0] is None else pair) for k, pair in fixed]
                    self.calls[id(suffix)] = (target, merged)
                    value = None
                else:
                    value = self.call(suffix, key, args, env)
            key = None
            partial = closure = None
        return value

    def match(self, node, env):
        subject = self.infer(node.get("expr"), env)
        if subject in self.vm.enums:
            self.vm.check_arms(node, subject)
        results = []
        for arm in node.all("arm"):
            pattern = arm.get("pattern")
            local = env.copy()
            items = self.cases.get(pattern.parts[0], [])
            for slot, typ in zip(pattern.all("pattern"), items):
                local[slot.parts[0]] = typ
            if guard := arm.get("conditional"):
                self.require(guard, "bool", self.infer(guard, local))
            results.append(self.infer(arm.get("expr"), local))
        value = results[0]
        for other in results[1:]:
            value = self.join(node, value, other)
        return value

    def infer(self, node, env):
        node = unwrap(node)
        k, p = node.kind, node.parts
        if k == "nameUse":
            if node.get("genericCall"):
                return None
            key = p[0]
            if key in env:
                return env[key]
            if (key in self.vm.functions or key in self.vm.tags or key in self.vm.aliases
                    or key in ("println", "String", "abs", "min", "max", "int")
                    or any(key in layout.methods for layout in self.classes.values())):
                return None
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
                return "rat" if not word.endswith(("f32", "f64")) else None
            return env.get(word)
        if k == "lambda":
            local = env.copy()
            if p[0] != "(":
                local[p[0]] = None
            for arg in node.all("lambdaArg"):
                local[arg.parts[-1]] = typename(arg.get("type")) if arg.get("type") else None
            if body := node.get("expr"):
                self.infer(body, local)
            return None
        if k == "creation":
            typ = node.get("namedType")
            return self.construct(node, typ.parts[0], env) if typ else None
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
            items = [self.infer(v.get("expr"), env) for v in node.all("argValue")]
            item = items[0] if items else None
            for other in items[1:]:
                item = self.join(node, item, other)
            return Applied("array", item)
        if k == "conditional":
            self.require(p[0], "bool", self.infer(p[0], env))
            return self.join(node, self.infer(p[2], env), self.infer(p[4], env))
        if k in ("conjunction", "disjunction"):
            for x in p[::2]:
                self.require(x, "bool", self.infer(x, env))
            return "bool"
        if k == "prefix":
            typ = self.infer(p[1], env)
            if p[0] == "try":
                return Applied("result", typ)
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
                self.join(right, left, other)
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
                    if isinstance(other, Applied):
                        self.require(node, other.item, left)
                    return "bool"
                if op == "..":
                    self.require(node, "int", left)
                    self.require(right, "int", other)
                    return Applied("range", "int")
                if k == "shift":
                    return None
                if op == "+" and left == other == "String":
                    continue
                self.numeric(node, left, integer=op in ("//", "%"))
                # A nested power returns a rat, even for 3 ** 2. Verify integrality at runtime.
                self.numeric(right, other, integer=op in ("//", "%"))
                if op in ("/", "**"):
                    left = "rat"
                elif left is None or other is None:
                    left = None
                else:
                    left = "rat" if "rat" in (left, other) else "int"
            return left
        return None
