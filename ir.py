"""Typed register code for checked expressions. Branch targets are local PCs."""
from dataclasses import dataclass, replace

from grammar.parser import Node, location
from typecheck import Signature
from valueops import TupleValue


@dataclass(frozen=True, slots=True)
class Instruction:
    op: str
    offset: int
    dest: int | None = None
    inputs: tuple = ()
    data: object = None


@dataclass(frozen=True, slots=True)
class Plan:
    scope: str
    offset: int
    types: tuple
    code: tuple

    def verify(self):
        """Forward edges allow a single pass for definite assignment."""
        if not self.code or self.code[-1].op != "result":
            raise ValueError("IR missing result")
        incoming = {0: 0}
        arities = {"literal": 0, "load": 0, "global": 0, "ast": 0, "unary": 1, "binary": 2,
                   "coerce": 1, "copy": 1, "index": 2, "jump": 0,
                   "if_true": 1, "if_false": 1, "result": 1}
        for pc, ins in enumerate(self.code):
            op, args, dest = ins.op, ins.inputs, ins.dest
            if pc not in incoming:
                raise ValueError("IR unreachable instruction")
            ready = incoming.pop(pc)
            if op == "call":
                if len(args) != len(ins.data[1]) + 1:
                    raise ValueError("IR call arity")
            elif op not in ("array", "tuple") and arities.get(op) != len(args):
                raise ValueError("IR invalid instruction")
            for r in args:
                if not 0 <= r < len(self.types) or not (ready >> r) & 1:
                    raise ValueError("IR undefined register")
            if op in ("if_true", "if_false") and self.types[args[0]] != "bool":
                raise ValueError("IR branch requires bool")
            if op in ("if_true", "if_false", "jump", "result"):
                if dest is not None:
                    raise ValueError("IR unexpected destination")
            else:
                if dest is None or not 0 <= dest < len(self.types):
                    raise ValueError("IR invalid destination")
                ready |= 1 << dest
            if op == "result":
                if pc != len(self.code) - 1:
                    raise ValueError("IR premature result")
                continue
            edges = [] if op == "jump" else [pc + 1]
            if op in ("jump", "if_true", "if_false"):
                edges.append(ins.data)
            for target in edges:
                if not isinstance(target, int) or not pc < target < len(self.code):
                    raise ValueError("IR invalid branch target")
                incoming[target] = incoming.get(target, ready) & ready

    def execute(self, vm, env):
        regs = [None] * len(self.types)
        pc = 0
        while True:
            ins = self.code[pc]
            op, args, data = ins.op, ins.inputs, ins.data
            pc += 1
            # Calls and joins retain the location of the last evaluated operand.
            if op in ("literal", "load", "global", "binary", "ast") or (op == "array" and not args):
                vm.offset = ins.offset
            if op == "result":
                return regs[args[0]]
            if op == "jump":
                pc = data
                continue
            if op in ("if_true", "if_false"):
                if vm.boolean(regs[args[0]]) == (op == "if_true"):
                    pc = data
                continue
            if op == "literal":
                value = vm.literal(data)
            elif op == "load":
                value = vm.lookup(data, env)
            elif op == "global":
                value = vm.function(data)
            elif op == "binary":
                value = vm.binary(data, regs[args[0]], regs[args[1]], vm.context)
            elif op == "unary":
                value = vm.unary(data, regs[args[0]])
            elif op == "copy":
                value = regs[args[0]]
                if self.types[ins.dest] == "bool":
                    value = vm.boolean(value)
            elif op == "coerce":
                value = vm.coerce(regs[args[0]], self.types[ins.dest])
            elif op == "array":
                value = [regs[r] for r in args]
            elif op == "tuple":
                value = TupleValue(tuple(regs[r] for r in args))
            elif op == "index":
                value = vm.index(regs[args[0]], regs[args[1]], ins.offset)
            elif op == "call":
                site, labels = data
                pairs = [(key, regs[r]) for key, r in zip(labels, args[1:], strict=True)]
                value = vm.call(regs[args[0]], pairs, site)
            elif op == "ast":
                value = vm.eval_node(data, env)
            else:
                raise ValueError(f"unknown IR instruction {op}")
            regs[ins.dest] = value

    def listing(self, vm):
        at = vm.project.describe(self.offset) if vm.project else location(vm.source, self.offset)
        yield f"expr {self.scope} @ {at}"
        for pc, ins in enumerate(self.code):
            op, dest = ins.op, ins.dest
            prefix = "" if dest is None else f"%{dest}: {self.types[dest]} = "
            operands = [f"%{i}" for i in ins.inputs]
            if op == "ast":
                operands.append(ins.data.kind)
            elif op == "call":
                for i, label in enumerate(ins.data[1], 1):
                    if label:
                        operands[i] = label + "=" + operands[i]
            elif ins.data is not None:
                operands.insert(0, str(ins.data))
            yield f"  {pc:03}  {prefix}{op} {' '.join(operands)}"


class Builder:
    def __init__(self, checker):
        self.checker = checker
        self.vm = checker.vm
        self.types = []
        self.code = []
        self.bridges = []

    def reg(self, typ):
        self.types.append(typ if typ is not None else "?")
        return len(self.types) - 1

    def emit(self, op, node, typ, args=(), data=None, dest=None):
        if dest is None:
            dest = self.reg(typ)
        self.code.append(Instruction(op, node.offset, dest, tuple(args), data))
        return dest

    def jump(self, node, op, *args):
        self.code.append(Instruction(op, node.offset, inputs=args))
        return len(self.code) - 1

    def patch(self, *sites):
        for pc in sites:
            self.code[pc] = replace(self.code[pc], data=len(self.code))

    def bridge(self, node, typ):
        # Only the opaque operation remains in the interpreter. Its children
        # can have their own plans, with the correct lexical environment.
        self.bridges.append(node)
        return self.emit("ast", node, typ, data=node)

    def lower(self, node):
        typ = self.checker.expr_types.get(id(node))
        conversions = []
        while True:
            if id(node) in self.vm.coercions:
                conversions.append((node, self.vm.coercions[id(node)]))
            if id(node) in self.vm.selected:
                result = self.bridge(node, typ)
                break
            if node.kind == "nameUse" or len(node.parts) != 1 or not isinstance(node.parts[0], Node):
                result = self.term(node, typ)
                break
            node = node.parts[0]
        for site, target in reversed(conversions):
            result = self.emit("coerce", site, target, (result,))
        return result

    def call(self, node, name, site, arguments, typ, *, explicit=False):
        args = [a for group in arguments.parts[1:-1] if isinstance(group, Node)
                for a in group.all("arg") + group.all("namedArg")]
        if any(not a.get("expr") or "..." in a.parts for a in args):
            return self.bridge(node, typ)
        callee = self.checker.expr_types.get(id(node.parts[0])) if not explicit else None
        fn = self.emit("global" if explicit else "load", node, callee or "callable", data=name)
        values = [self.lower(a.get("expr")) for a in args]
        labels = tuple(a.parts[0] if a.kind == "namedArg" else None for a in args)
        return self.emit("call", site, typ, [fn] + values, (site, labels))

    def term(self, node, typ):
        k, p = node.kind, node.parts
        if typ is None:
            return self.bridge(node, typ)
        if k == "atom" and p[0] != "super":
            return self.emit("load" if p[0] in ("this", "return") else "literal", node, typ, data=p[0])
        if k == "nameUse":
            if generic := node.get("genericCall"):
                return self.call(node, generic.parts[0], generic, generic.get("arguments"), typ, explicit=True)
            return self.emit("load", node, typ, data=p[0])
        if k == "group":
            values = [self.lower(part) for part in node.all("expr")]
            return values[0] if len(values) == 1 else self.emit("tuple", node, typ, values)
        if k == "array" and not any("..." in x.parts for x in node.all("argValue")):
            return self.emit("array", node, typ, [self.lower(x.get("expr")) for x in node.all("argValue")])
        if k == "postfix":
            if len(p) == 4 and p[1] == "[":
                return self.emit("index", p[2], typ, (self.lower(p[0]), self.lower(p[2])))
            if len(p) == 2 and p[1].kind == "arguments" and p[0].get("nameUse"):
                name = p[0].get("nameUse")
                if not name.get("genericCall"):
                    return self.call(node, name.parts[0], p[1], p[1], typ)
        if k == "prefix" and p[0] in ("!", "-", "+"):
            return self.emit("unary", node, typ, (self.lower(p[1]),), p[0])
        if k == "conditional":
            if self.checker.expr_types.get(id(p[0])) != "bool":
                return self.bridge(node, typ)
            otherwise = self.jump(node, "if_false", self.lower(p[0]))
            out = self.emit("copy", p[2], typ, (self.lower(p[2]),))
            end = self.jump(node, "jump")
            self.patch(otherwise)
            self.emit("copy", p[4], typ, (self.lower(p[4]),), dest=out)
            self.patch(end)
            return out
        if k in ("conjunction", "disjunction"):
            if any(self.checker.expr_types.get(id(x)) != "bool" for x in p[::2]):
                return self.bridge(node, typ)
            out = self.reg("bool")
            exits = []
            for i, x in enumerate(p[::2]):
                self.emit("copy", x, "bool", (self.lower(x),), dest=out)
                if 2*i + 1 < len(p):
                    exits.append(self.jump(x, "if_false" if k == "conjunction" else "if_true", out))
            self.patch(*exits)
            return out
        if k == "comparison" and len(p) == 2:
            left = self.lower(p[0])
            tail = p[1].parts
            exits = []
            out = self.reg("bool")
            for i in range(0, len(tail), 2):
                right = self.lower(tail[i+1])
                self.emit("binary", node, "bool", (left, right), tail[i], dest=out)
                if i + 2 < len(tail):
                    exits.append(self.jump(node, "if_false", out))
                left = right
            self.patch(*exits)
            return out
        if k in ("sum", "product", "power", "comparison", "equality", "rangeExpr", "shift"):
            if isinstance(typ, Signature) or any(id(x) in self.vm.operators for x in p[2::2]):
                return self.bridge(node, typ)
            left = self.lower(p[0])
            for op, x in zip(p[1::2], p[2::2]):
                step = self.checker.step_types.get(id(x), typ)
                left = self.emit("binary", node, step, (left, self.lower(x)), op)
            return left
        return self.bridge(node, typ)


def compile_program(checker, root, entry=None):
    plans = {}

    def visit(node, scope, start=False):
        if node.kind in ("function", "classDecl"):
            scope = scope + "." + node.parts[1] if scope else node.parts[1]
        if start or node.kind in ("expr", "conditional"):
            builder = Builder(checker)
            result = builder.lower(node)
            builder.jump(node, "result", result)
            plan = Plan(scope or "<global>", node.offset, tuple(builder.types), tuple(builder.code))
            plan.verify()
            plans[id(node)] = plan
            for bridge in builder.bridges:
                children(bridge, scope)
        else:
            children(node, scope)

    def children(node, scope):
        for part in node.parts:
            if isinstance(part, Node):
                visit(part, scope, node.kind == "prefix")

    visit(root, "")
    if entry is not None:
        visit(entry, "<repl>")
    return plans
