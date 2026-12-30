"""Experimental tree-walking interpreter for a subset of Unifer."""
import argparse
import operator
import re
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from grammar.parser import Node, check, location


class Fault(Exception):
    """A failure catchable by Unifer try."""


class Unsupported(Exception):
    pass


class Returned(Exception):
    pass


@dataclass
class Result:
    value: object = None
    error: Fault | None = None


@dataclass
class TupleValue:
    items: tuple
    labels: tuple = ()


@dataclass
class Function:
    name: str
    fixed: tuple = ()


HOLE = object()


def display(x):
    if isinstance(x, bool):
        return str(x).lower()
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


def binary(op, a, b):
    if op in ("/", "//", "%") and b == 0 or op == "**" and a == 0 and b < 0:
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
    if op == "in":
        return a in b
    if op in ("===", "!=="):
        return (type(a) is type(b) and a == b) == (op == "===")
    ops = {"+": operator.add, "-": operator.sub, "*": operator.mul,
           "==": operator.eq, "!=": operator.ne, "<": operator.lt,
           "<=": operator.le, ">": operator.gt, ">=": operator.ge}
    if op not in ops:
        raise Unsupported(op)
    return ops[op](a, b)


class Machine:
    def __init__(self, source, debug=False):
        self.source, self.debug = source, debug
        self.globals, self.functions, self.aliases = {}, {}, {}
        self.offset = 0
        self.constant = False

    def run(self):
        root = check(self.source, tree=True)
        for decl in root.parts:
            item = decl.parts[-1]
            self.offset = item.offset
            if item.kind == "function":
                name = item.parts[1]
                if name in self.functions:
                    raise Unsupported("overloading: " + name)
                self.functions[name] = item
            elif item.kind == "alias" and item.parts[0] == "distinct":
                self.aliases[item.parts[2]] = item
            elif item.kind != "constant":
                raise Unsupported(item.kind)
        for decl in root.parts:
            if decl.get("constant"):
                self.bind(decl.get("constant"), self.globals)
        self.call(Function("main"), [])

    def call(self, fn, args):
        if not isinstance(fn, Function):
            raise Unsupported("expected function")
        if fn.fixed:
            if len(args) != sum(v is HOLE for _, v in fn.fixed) or any(k for k, _ in args):
                raise Unsupported("partial application arity")
            it = iter(args)
            args = [(k, next(it)[1] if v is HOLE else v) for k, v in fn.fixed]
        if any(v is HOLE for _, v in args):
            return Function(fn.name, tuple(args))
        name = fn.name
        values = [v for _, v in args]
        if name in self.aliases:
            self.conditions(self.aliases[name], dict(self.globals, value=values[0]))
            return values[0]
        if name == "println":
            if self.constant:
                raise Unsupported("output in const")
            print(display(*values))
            return None
        builtins = {"String.format": format_string, "abs": abs, "int": int, "min": min, "max": max}
        if name in builtins:
            return builtins[name](*values)
        if name not in self.functions:
            raise Unsupported("unknown function " + name)
        f = self.functions[name]
        params = f.get("parameters").all("parameter")
        names = [p.parts[1] for p in params]
        given = {}
        for i, (key, value) in enumerate(args):
            key = key or (names[i] if i < len(names) else None)
            if key not in names or key in given:
                raise Unsupported(f"invalid argument to {name}: {key}")
            given[key] = value
        env = self.globals.copy()
        for p, key in zip(params, names):
            if key not in given and not p.get("expr"):
                raise Unsupported("missing argument " + key)
            env[key] = given[key] if key in given else self.expr(p.get("expr"), env)
        contracts = f.get("contracts").all("contract")
        self.contracts(contracts, env, False)
        if f.get("block"):
            try:
                self.block(f.get("block"), env.copy())
                value = None
            except Returned as ret:
                value = ret.args[0]
        else:
            value = self.expr(f.get("expr"), env)
        if isinstance(value, TupleValue) and f.get("type"):
            typ = f.get("type").get("simpleType").get("tupleType")
            if typ:
                value = TupleValue(value.items, tuple(
                    e.parts[1] if len(e.parts) > 1 else None for e in typ.all("element")))
        env["return"] = value
        self.contracts(contracts, env, True)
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
        saved = self.constant
        self.constant |= node.kind == "constant"
        try:
            value = self.expr(node.get("expr"), env)
            if node.get("unpack"):
                keys = [s.parts[0] for s in node.get("unpack").all("slot")]
                env.update((k, v) for k, v in zip(keys, value.items, strict=True) if k != "_")
            else:
                env[node.parts[node.parts.index("=")-1]] = value
            self.conditions(node, env)
        finally:
            self.constant = saved

    def block(self, block, env):
        for stmt in block.all("statement"):
            self.offset = stmt.offset
            if stmt.get("binding") or stmt.get("constant"):
                self.bind(stmt.get("binding") or stmt.get("constant"), env)
            elif loop := stmt.get("foreachStmt"):
                for value in self.expr(loop.get("expr"), env):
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
                        raise Unsupported("spread")
                    key = arg.parts[0] if arg.kind == "namedArg" else None
                    value = self.expr(arg.get("expr"), env) if arg.get("expr") else HOLE
                    pairs.append((key, value))
        return pairs

    def postfix(self, node, env):
        value = self.expr(node.parts[0], env)
        rest = iter(node.parts[1:])
        for suffix in rest:
            if suffix == ".":
                member = next(rest)
                if not isinstance(member, Node):
                    raise Unsupported("with")
                key = member.parts[0]
                if isinstance(value, Result) and key == "orElse":
                    fallback = self.arguments(next(rest), env)[0][1]
                    value = fallback if value.error else value.value
                elif isinstance(value, TupleValue):
                    value = value.items[value.labels.index(key)]
                elif value == Function("String") and key == "format":
                    value = Function("String.format")
                else:
                    raise Unsupported(f"member {key}")
            elif suffix == "[":
                index = self.expr(next(rest), env)
                next(rest)
                value = value.items[index] if isinstance(value, TupleValue) else value[index]
            else:
                value = self.call(value, self.arguments(suffix, env))
        return value

    def expr(self, node, env):
        k, p = node.kind, node.parts
        self.offset = node.offset
        if k == "nameUse":
            if node.get("genericCall"):
                raise Unsupported("explicit type arguments")
            name = p[0]
            if name in env:
                return env[name]
            if name in self.functions or name in self.aliases or name in (
                    "println", "int", "abs", "min", "max", "String"):
                return Function(name)
            raise Unsupported("unknown identifier " + name)
        if k == "interpolated":
            return "".join(display(self.expr(x, env)) if isinstance(x, Node) else unescape(x)
                           for x in p[1:-1] if x not in ("{", "}"))
        if k == "group":
            values = tuple(self.expr(x, env) for x in node.all("expr"))
            return values[0] if len(values) == 1 else TupleValue(values)
        if k == "array":
            if "..." in node.words():
                raise Unsupported("spread")
            return [self.expr(v.get("expr"), env) for v in node.all("argValue")]
        if k == "atom" and isinstance(p[0], str):
            x = p[0]
            if x == "return":
                return env[x]
            if x in ("true", "false"):
                return x == "true"
            if x.startswith('"'):
                return unescape(x[1:-1])
            if x.isdigit():
                return int(x)
            if re.fullmatch(r"[0-9]+\.[0-9]+", x):
                return Fraction(x)
            raise Unsupported(x)
        if len(p) == 1 and isinstance(p[0], Node):
            return self.expr(p[0], env)
        if k == "postfix":
            return self.postfix(node, env)
        if k == "prefix":
            if p[0] == "try":
                try:
                    return Result(self.expr(p[1], env))
                except Fault as failure:
                    return Result(error=failure)
            x = self.expr(p[1], env)
            if p[0] == "!":
                return not boolean(x)
            if p[0] in ("-", "+"):
                return -x if p[0] == "-" else +x
            raise Unsupported(p[0])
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
                value = binary(op, value, right)
            return value
        raise Unsupported(k)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("file", type=Path)
    cli.add_argument("--debug", action="store_true", help="evaluate where debug")
    args = cli.parse_args()
    try:
        machine = Machine(args.file.read_text(encoding="utf-8"), args.debug)
        machine.run()
    except (OSError, SyntaxError, UnicodeError) as exc:
        sys.exit(f"{args.file}: {exc}")
    except Unsupported as exc:
        sys.exit(f"{args.file}:{location(machine.source, machine.offset)}: unsupported or invalid: {exc}")
    except (Fault, ArithmeticError, ValueError, TypeError, LookupError,
            AttributeError, StopIteration, RecursionError) as exc:
        sys.exit(f"{args.file}:{location(machine.source, machine.offset)}: {exc}")
