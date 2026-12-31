"""Typed register code for checked expressions. Branch targets are local PCs."""
from dataclasses import dataclass, replace

from grammar.parser import Node, location
from ir_opt import optimize
from ownership import Summary, Transfer, collection_edits, result_site, summarize, transfers
from type_model import base, typename, unwrap
from diagnostics import Fault, Unsupported
from runtime_values import (Closure, Function, HOLE, LocalFunction, Returned, binary,
                            boolean, display, literal, spread, unary, unescape)
from valueops import Case, TupleValue


def describe(vm, offset):
    return vm.project.describe(offset) if vm.project else location(vm.source, offset)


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
    edits: frozenset = frozenset()
    receiver: str | None = None

    def verify(self):
        """Forward edges allow a single pass for definite assignment."""
        if not self.code or self.code[-1].op != "result":
            raise ValueError("IR missing result")
        incoming = {0: 0}
        arities = {"closure": 0, "match": 1, "constructor": 0, "member": 1, "with": 1,
                   "const": 0, "literal": 0, "load": 0, "global": 0, "ast": 0, "unary": 1, "binary": 2,
                   "try": 0, "spawn": 1, "await": 1, "super": 0, "hole": 0, "spread": 1,
                   "select": 1, "operator": 2, "display": 1, "text": 0, "with_chain": 1,
                   "coerce": 1, "copy": 1, "index": 2, "jump": 0,
                   "if_true": 1, "if_false": 1, "result": 1}
        for pc, ins in enumerate(self.code):
            op, args, dest = ins.op, ins.inputs, ins.dest
            if pc not in incoming:
                raise ValueError("IR unreachable instruction")
            ready = incoming.pop(pc)
            if op in ("call", "construct", "construct_with"):
                if len(args) != len(ins.data[1]) + 1:
                    raise ValueError("IR call arity")
            elif op == "array":
                if len(args) != len(ins.data):
                    raise ValueError("IR array arity")
            elif op not in ("join", "tuple") and arities.get(op) != len(args):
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

    def execute(self, vm, env, transfer=None):
        regs = [None] * len(self.types)
        final = result_site(self) if transfer else -1
        pipeline = transfer or (Transfer() if len(self.edits) > 1 else None)
        pc = 0
        while True:
            ins = self.code[pc]
            op, args, data = ins.op, ins.inputs, ins.data
            pc += 1
            # The transfer belongs only to the operation producing this plan's result.
            move = transfer if pc - 1 == final else None
            if pipeline and pc - 1 in self.edits:
                move = pipeline
                if move.outgoing:
                    move.incoming, move.outgoing = move.outgoing, None
            # Calls and joins retain the location of the last evaluated operand.
            if (op in ("const", "literal", "load", "global", "binary", "operator", "super",
                       "closure", "constructor", "ast") or (op == "array" and not args)):
                vm.offset = ins.offset
            if op == "result":
                return regs[args[0]]
            if op == "jump":
                pc = data
                continue
            if op in ("if_true", "if_false"):
                if boolean(regs[args[0]]) == (op == "if_true"):
                    pc = data
                continue
            if op == "const":
                value = data
            elif op == "literal":
                value = literal(data, vm.context)
            elif op == "load":
                value = vm.lookup(data, env)
            elif op == "global":
                value = Function(data)
            elif op == "binary":
                value = binary(data, regs[args[0]], regs[args[1]], vm.context)
            elif op == "operator":
                value = vm.operator_call(data[1], regs[args[0]], regs[args[1]], env)
            elif op == "select":
                value = regs[args[0]]
                if isinstance(value, Function):
                    value = replace(value, target=vm.checked.selected[id(data)])
            elif op == "try":
                try:
                    value = Case("Result", "Ok", (vm.expr(data, env),))
                except Fault as error:
                    value = Case("Result", "Err", (error,))
            elif op in ("spawn", "await"):
                value = vm.task_action(op, regs[args[0]], ins.offset)
            elif op == "super":
                value = vm.super_value(env)
            elif op == "unary":
                value = unary(data, regs[args[0]])
            elif op == "copy":
                value = regs[args[0]]
                if self.types[ins.dest] == "bool":
                    value = boolean(value)
            elif op == "coerce":
                old = regs[args[0]]
                value = vm.coerce(old, self.types[ins.dest])
                if (transfer and transfer.outgoing and transfer.outgoing[0] is old and
                        isinstance(value, list) and value is not old):
                    transfer.publish(value, None)
            elif op == "text":
                value = unescape(data)
            elif op == "display":
                value = display(regs[args[0]])
            elif op == "join":
                value = "".join(regs[r] for r in args)
            elif op == "hole":
                value = HOLE
            elif op == "spread":
                value = spread(regs[args[0]])
            elif op == "array":
                reuse = move and args and data[0] and move.owns(regs[args[0]])
                value = regs[args[0]] if reuse else []
                start = 1 if reuse else 0
                for expand, r in zip(data[start:], args[start:], strict=True):
                    if expand:
                        value.extend(regs[r])
                    else:
                        value.append(regs[r])
                if move:
                    move.publish(value, None)
            elif op == "tuple":
                value = TupleValue(tuple(regs[r] for r in args))
            elif op == "index":
                value = vm.index(regs[args[0]], regs[args[1]], ins.offset)
            elif op in ("call", "construct", "construct_with"):
                site, labels = data
                pairs = []
                for key, r in zip(labels, args[1:], strict=True):
                    if key == "...":
                        pairs.extend((None, item) for item in regs[r])
                    else:
                        pairs.append((key, regs[r]))
                fn = regs[args[0]]
                if op in ("construct", "construct_with"):
                    value = vm.objects.construct(fn.name[4:], pairs, fn.target, updates=site or (),
                                                 env=env, transfer=move)
                else:
                    value = vm.call(fn, pairs, site, transfer=move)
            elif op == "closure":
                params, body = data
                value = Closure(list(params), body, env.copy())
            elif op == "constructor":
                name, target = data
                value = Function("new " + name, target=target)
            elif op == "member":
                value = vm.resolve_member(regs[args[0]], data[1], env)
            elif op == "with" and not move:
                value = vm.objects.update(regs[args[0]], data, env)
            elif op in ("with", "with_chain"):
                groups = (data,) if op == "with" else data
                value = vm.objects.update_chain(regs[args[0]], groups, env, transfer=move)
            elif op == "match":
                value = select_arm(vm, regs[args[0]], data, env, ins.offset)
            elif op == "ast":
                value = vm.eval_node(data, env)
            else:
                raise ValueError(f"unknown IR instruction {op}")
            regs[ins.dest] = value

    def listing(self, vm):
        at = describe(vm, self.offset)
        yield f"expr {self.scope} @ {at}"
        for pc, ins in enumerate(self.code):
            op, dest = ins.op, ins.dest
            prefix = "" if dest is None else f"%{dest}: {self.types[dest]} = "
            operands = [f"%{i}" for i in ins.inputs]
            if op == "ast":
                operands.append(ins.data.kind)
            elif op in ("try", "select"):
                operands.append("@" + describe(vm, ins.data.offset))
            elif op == "text":
                operands.append(repr(ins.data))
            elif op == "array":
                operands = [("..." if expand else "") + r for expand, r in zip(ins.data, operands)]
            elif op == "with_chain":
                operands.extend("(" + ", ".join(x.parts[0] for x in group) + ")" for group in ins.data)
            elif op in ("member", "constructor", "operator"):
                operands.insert(0, ins.data[0])
            elif op == "closure":
                operands.append("(" + ", ".join(key for key, _ in ins.data[0]) + ")")
            elif op == "with":
                operands.extend(x.parts[0] for x in ins.data)
            elif op == "match":
                operands.extend(tag + ("?" if guard else "") for tag, _, guard, _ in ins.data)
            elif op in ("call", "construct", "construct_with"):
                for i, label in enumerate(ins.data[1], 1):
                    if label:
                        operands[i] = ("..." if label == "..." else label + "=") + operands[i]
                if op == "construct_with":
                    operands.extend("(" + ", ".join(x.parts[0] for x in group) + ")" for group in ins.data[0])
            elif op == "const" and type(ins.data) is bool:
                operands.append(str(ins.data).lower())
            elif ins.data is not None:
                operands.insert(0, str(ins.data))
            if pc in self.edits and len(self.edits) > 1:
                operands.append("[edit]")
            yield f"  {pc:03}  {prefix}{op} {' '.join(operands)}"


def select_arm(vm, subject, arms, env, offset):
    vm.offset = offset
    if not isinstance(subject, Case):
        raise Unsupported("match currently requires an enum value")
    for tag, slots, guard, body in arms:
        if tag not in ("_", subject.tag):
            continue
        local = env.copy()
        local.update((key, field) for key, field in zip(slots, subject.fields) if key != "_")
        if guard is None or boolean(vm.expr(guard, local)):
            return vm.expr(body, local)
    raise Unsupported("no matching case")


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
        actions = []
        while True:
            if id(node) in self.vm.checked.coercions:
                actions.append(("coerce", node, self.vm.checked.coercions[id(node)]))
            if id(node) in self.vm.checked.selected and len(node.parts) == 1 and isinstance(node.parts[0], Node):
                actions.append(("select", node, typ))
            if node.kind == "nameUse" or len(node.parts) != 1 or not isinstance(node.parts[0], Node):
                result = self.term(node, typ)
                break
            node = node.parts[0]
        for op, site, target in reversed(actions):
            result = self.emit(op, site, target, (result,), site if op == "select" else None)
        return result

    @staticmethod
    def arguments(arguments):
        return [a for group in arguments.parts[1:-1] if isinstance(group, Node)
                for a in group.all("arg") + group.all("namedArg")]

    def argument(self, arg):
        expr = arg.get("expr")
        if expr is None:
            return self.emit("hole", arg, "placeholder")
        reg = self.lower(expr)
        if "..." in arg.parts:
            return self.emit("spread", arg, self.types[reg], (reg,))
        return reg

    def call(self, fn, arguments, typ, site, *, constructor=False):
        args = self.arguments(arguments)
        values = [self.argument(a) for a in args]
        labels = tuple("..." if "..." in a.parts else a.parts[0] if a.kind == "namedArg" else None
                       for a in args)
        # Only fully applied class constructors produce a fresh field dictionary.
        construct = constructor and all(a.get("expr") for a in args)
        return self.emit("construct" if construct else "call", arguments, typ, [fn] + values, (site, labels))

    def postfix(self, node, typ):
        atom = node.parts[0]
        name = atom.get("nameUse")
        if name and not name.get("genericCall") and id(atom) not in self.checker.expr_types:
            # Call-only builtins have no standalone value type.
            value = self.emit("load", name, "callable", data=name.parts[0])
        else:
            value = self.lower(atom)
        parts = node.parts
        i = 1
        while i < len(parts):
            suffix = parts[i]
            i += 1
            if suffix == "[":
                index = parts[i]
                i += 2
                step = typ if i == len(parts) else self.checker.suffix_types.get(id(index))
                value = self.emit("index", index, step, (value, self.lower(index)))
            elif suffix == ".":
                member = parts[i]
                i += 1
                if member == "with":
                    i += 1  # opening parenthesis
                    updates = []
                    while parts[i] != ")":
                        if isinstance(parts[i], Node):
                            updates.append(parts[i])
                        i += 1
                    i += 1
                    self.bridges.extend(updates)
                    step = typ if i == len(parts) else self.checker.suffix_types.get(id(updates[-1]))
                    value = self.emit("with", updates[0], step, (value,), tuple(updates))
                else:
                    step = typ if i == len(parts) else self.checker.suffix_types.get(id(member), "callable")
                    value = self.emit("member", member, step, (value,), (member.parts[0], member))
            else:
                step = typ if i == len(parts) else self.checker.suffix_types.get(id(suffix))
                value = self.call(value, suffix, step, suffix)
        return value

    def term(self, node, typ):
        k, p = node.kind, node.parts
        if typ is None and k not in ("creation", "postfix", "nameUse", "atom"):
            return self.bridge(node, typ)
        if k == "lambda":
            params = ((p[0], None),) if p[0] != "(" else tuple(
                (a.parts[-1], typename(a.get("type")) if a.get("type") else None)
                for a in node.all("lambdaArg"))
            self.bridges.append(node)
            return self.emit("closure", node, typ, data=(params, node.get("expr") or node.get("block")))
        if k == "matchExpr" and base(self.checker.expr_types.get(id(node.get("expr")))) in self.vm.enums:
            arms = []
            for arm in node.all("arm"):
                pattern = arm.get("pattern")
                slots = tuple(x.parts[0] for x in pattern.all("pattern"))
                arms.append((pattern.parts[0], slots, arm.get("conditional"), arm.get("expr")))
                self.bridges.append(arm)
            return self.emit("match", node, typ, (self.lower(node.get("expr")),), tuple(arms))
        if k == "creation":
            named = node.get("namedType")
            name = named.parts[0] if named else self.vm.objects.creation_names.get(id(node))
            if name is None:
                return self.bridge(node, typ)
            fn = self.emit("constructor", node, "callable", data=(name, self.vm.objects.selected_ctors.get(id(node))))
            return self.call(fn, node.get("arguments"), typ or self.checker.expr_types.get(id(node)), None, constructor=name in self.vm.objects.decls)
        if k == "atom":
            if p[0] == "super":
                return self.emit("super", node, typ)
            return self.emit("load" if p[0] in ("this", "return") else "literal", node, typ, data=p[0])
        if k == "nameUse":
            if generic := node.get("genericCall"):
                fn = self.emit("global", node, "callable", data=generic.parts[0])
                return self.call(fn, generic.get("arguments"), typ, generic)
            return self.emit("load", node, typ, data=p[0])
        if k == "interpolated":
            if not any(isinstance(x, Node) for x in p):
                return self.emit("literal", node, "String", data='"' + "".join(p[1:-1]) + '"')
            parts = []
            for x in p[1:-1]:
                if isinstance(x, Node):
                    parts.append(self.emit("display", x, "String", (self.lower(x),)))
                elif x not in ("{", "}"):
                    parts.append(self.emit("text", node, "String", data=x))
            return self.emit("join", node, "String", parts)
        if k == "group":
            values = [self.lower(part) for part in node.all("expr")]
            return values[0] if len(values) == 1 else self.emit("tuple", node, typ, values)
        if k == "array":
            items = node.all("argValue")
            return self.emit("array", node, typ, [self.argument(x) for x in items],
                             tuple("..." in x.parts for x in items))
        if k == "postfix":
            return self.postfix(node, typ)
        if k == "prefix":
            if p[0] == "try":
                # Keep the operand behind the exception boundary, including its coercions.
                self.bridges.append(node)
                return self.emit("try", node, typ, data=p[1])
            if p[0] in ("spawn", "await"):
                return self.emit(p[0], node, typ, (self.lower(p[1]),))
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
            left = self.lower(p[0])
            for op, x in zip(p[1::2], p[2::2]):
                step = self.checker.step_types.get(id(x), typ)
                operands = (left, self.lower(x))
                if id(x) in self.vm.checked.operators:
                    left = self.emit("operator", node, step, operands, (op, x))
                else:
                    left = self.emit("binary", node, step, operands, op)
            return left
        return self.bridge(node, typ)


@dataclass(frozen=True, slots=True)
class Statement:
    op: str
    offset: int
    name: str = ""
    expr: Plan | None = None
    data: object = None
    keep: bool = False
    take: str = ""
    summary: Summary | None = None


@dataclass(frozen=True, slots=True)
class Block:
    scope: str
    offset: int
    statements: tuple

    def execute(self, vm, env):
        buffers = {}
        for stmt in self.statements:
            vm.offset = stmt.offset
            move = None
            if stmt.keep or stmt.take:
                move = Transfer(buffers.pop(stmt.take, None), stmt.summary)
            if stmt.op == "local":
                fn = LocalFunction(stmt.data, env.copy())
                fn.env[stmt.name] = fn
                env[stmt.name] = fn
            elif stmt.op == "bind":
                vm.bind(stmt.data, env)
            elif stmt.op == "loop":
                vm.loop(stmt.data, env)
            elif stmt.op == "foreach":
                typ, body = stmt.data
                for item in vm.iterate(stmt.expr.execute(vm, env)):
                    value = vm.coerce(item, typ) if typ is not None else item
                    body.execute(vm, {**env, stmt.name: value})
            elif stmt.op == "return":
                raise Returned(stmt.expr.execute(vm, env, move) if stmt.expr else None)
            else:
                value = stmt.expr.execute(vm, env, move)
                if stmt.op == "let":
                    env[stmt.name] = value
                    if stmt.keep and move.outgoing:
                        buffers[stmt.name] = move.outgoing
                elif stmt.op == "eval" and value is not None:
                    raise Unsupported("discard non-void result with _ =")

    def listing(self, vm):
        at = describe(vm, self.offset)
        yield f"block {self.scope} @ {at}"
        for pc, stmt in enumerate(self.statements):
            text = f"  {pc:03}  {stmt.op} {stmt.name}".rstrip()
            if stmt.keep and stmt.summary and not stmt.take:
                text += "  fresh via " + stmt.summary.function.parts[1]
            if stmt.take:
                text += "  reuse " + stmt.take
                if stmt.summary:
                    text += " via " + stmt.summary.function.parts[1]
            if stmt.expr:
                text += "  " + describe(vm, stmt.expr.offset)
            if stmt.op == "foreach":
                text += "  block " + describe(vm, stmt.data[1].offset)
            yield text


def lower_block(node, scope, plans, vm, delegations, summaries):
    """Link statements to their checked expressions, inside out."""
    blocks = vm.blocks
    code = []
    for stmt in node.all("statement"):
        at = stmt.offset
        if fn := stmt.get("function"):
            code.append(Statement("local", at, fn.parts[1], data=fn))
        elif binding := stmt.get("binding") or stmt.get("constant"):
            declared = binding.get("type")
            simple_class = (vm.optimize and declared and unwrap(declared).kind == "namedType"
                            and (unwrap(declared).parts[0] in vm.objects.layouts or
                                 unwrap(declared).parts[0] in ("Map", "Set", "Array")))
            if (binding.kind == "constant" or binding.get("unpack") or binding.get("condition")
                    or (declared and not simple_class)):
                name = "(...)" if binding.get("unpack") else binding.parts[binding.parts.index("=")-1]
                code.append(Statement("bind", at, name, data=binding))
            else:
                name = binding.parts[binding.parts.index("=")-1]
                code.append(Statement("let", at, name, plans[id(binding.get("expr"))]))
        elif loop := stmt.get("loopStmt"):
            code.append(Statement("loop", at, data=loop))
        elif loop := stmt.get("foreachStmt"):
            typ = typename(loop.get("type")) if loop.get("type") else None
            code.append(Statement("foreach", at, loop.parts[3], plans[id(loop.get("expr"))],
                                  (typ, blocks[id(loop.get("block"))])))
        elif stmt.parts[0] == "return":
            value = stmt.get("expr")
            code.append(Statement("return", at, expr=plans[id(value)] if value else None))
        elif (stmt.parts[0] == "this" or
              delegations and stmt.get("expr") and id(unwrap(stmt.get("expr"))) in delegations):
            # Constructor initialization is handled by Objects.initialize.
            return
        else:
            op = "discard" if stmt.parts[0] == "_" else "eval"
            code.append(Statement(op, at, expr=plans[id(stmt.get("expr"))]))
    statements = transfers(node, code, plans, summaries, vm) if vm.optimize else tuple(code)
    blocks[id(node)] = Block(scope or "<global>", node.offset, statements)


def compile_program(checker, root, entry=None):
    plans = {}
    pending_blocks = []
    delegations = {id(call) for call in checker.vm.objects.delegations.values()}

    def visit(node, scope, start=False):
        if node.kind in ("function", "classDecl"):
            scope = scope + "." + node.parts[1] if scope else node.parts[1]
        if start or node.kind in ("expr", "conditional"):
            if delegations and id(unwrap(node)) in delegations:
                # Objects.initialize invokes the delegated constructor. Only its arguments run here.
                children(unwrap(node), scope)
                return
            builder = Builder(checker)
            result = builder.lower(node)
            builder.jump(node, "result", result)
            plan = Plan(scope or "<global>", node.offset, tuple(builder.types), tuple(builder.code))
            plan.verify()
            if checker.vm.optimize:
                plan = collection_edits(optimize(plan), checker.vm)
            plans[id(node)] = plan
            for bridge in builder.bridges:
                children(bridge, scope)
        else:
            children(node, scope)
            if node.kind in ("block", "loopBody"):
                pending_blocks.append((node, scope))

    def children(node, scope):
        for part in node.parts:
            if isinstance(part, Node):
                visit(part, scope, node.kind == "prefix")

    visit(root, "")
    if entry is not None:
        visit(entry, "<repl>")
    summaries = summarize(plans, checker) if checker.vm.optimize else {}
    for node, scope in pending_blocks:
        lower_block(node, scope, plans, checker.vm, delegations, summaries)
    return plans
