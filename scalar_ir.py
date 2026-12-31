"""Lower the checked scalar and Web subsets to self-contained, numbered instructions."""
from fractions import Fraction
import numeric
from ir_c import FORMAT, validate
from objects import Unsupported
from typecheck import Applied, Nominal, Product, Signature, typename
import web_ops
import web_std
import npm_bridge

SCALARS = ("int", "bool")


class Lower:
    class_step = None

    def __init__(self, vm, ids, fn, extra=None):
        self.extra = extra
        self.web = extra is not None
        self.allowed = web_ops.valid if self.web else SCALARS.__contains__
        self.vm = vm
        self.ids = ids
        self.name = fn.parts[1] if fn else "lambda"
        self.code = []
        self.types = []
        self.locals = {}
        if fn is None:
            return
        self.returns = self.normalize(typename(fn.get("type")))
        if (fn.get("typeParams") or fn.get("contracts").all("contract")
                or (self.returns != "void" and not self.allowed(self.returns))):
            self.reject("signature or contract")
        for p in fn.get("parameters").all("parameter"):
            if p.get("expr"):
                self.reject("default argument")
            typ = typename(p.get("type"))
            if isinstance(typ, Applied) and typ.length is not None:
                self.reject("fixed length parameter")
            self.locals[p.parts[1]] = self.reg(typ)
        self.params = len(self.types)

    def reject(self, what):
        dialect = "Web" if self.web else "scalar"
        raise Unsupported(f"{dialect} IR in {self.name}: {what}")

    def normalize(self, typ):
        if self.web:
            if str(typ) in web_std.VALUES + web_std.TASKS:
                return str(typ)
            if isinstance(typ, Applied) and typ.name in ("Stream", "Sequence"):
                return f"{typ.name}<{self.normalize(typ.item)}>"
            if isinstance(typ, Applied) and typ.name == "range":
                return "Range"
            if isinstance(typ, Applied) and typ.name == "array":
                return f"Array<{self.normalize(typ.item)}>"
            if isinstance(typ, Product):
                return "(" + ", ".join(str(self.normalize(t)) for t in typ.fields) + ")"
            if isinstance(typ, Nominal) and typ.name in ("Option", "Set", "Map", "Result"):
                if typ.name == "Option" and typ.args == (None,):
                    return "None"
                if typ.name == "Option":
                    return f"Option<{self.normalize(typ.args[0])}>"
                if typ.name == "Result":
                    return "Result<" + ", ".join(str(self.normalize(t)) for t in typ.args) + ">"
                return str(typ)
        return typ

    def reg(self, typ):
        typ = self.normalize(typ)
        if not self.allowed(typ):
            self.reject(f"type {typ}")
        self.types.append(typ)
        return len(self.types) - 1

    def number_literal(self, target, value):
        ratio = Fraction(value)
        self.code.append(["num", target, self.types[target], str(ratio.numerator), str(ratio.denominator)])

    def constant(self, value):
        if numeric.KINDS.get(type(value)) in web_ops.NUMBERS:
            dest = self.reg(numeric.KINDS[type(value)])
            self.number_literal(dest, value)
            return dest
        typ = {str: "String", bool: "bool", int: "int"}.get(type(value))
        if typ is None:
            self.reject("unsupported constant type")
        dest = self.reg(typ)
        self.code.append(["text", dest, value] if typ == "String" else ["const", dest, str(int(value))])
        return dest

    def free_names(self, plan):
        names = {i.data for i in plan.code if i.op == "load"}
        for ins in plan.code:
            if ins.op == "try" and id(ins.data) in self.vm.plans:
                names.update(self.free_names(self.vm.plans[id(ins.data)]))
            if ins.op == "match":
                for _, slots, _, body in ins.data:
                    if id(body) in self.vm.plans:
                        names.update(self.free_names(self.vm.plans[id(body)]) - set(slots))
            if ins.op == "closure":
                params, body = ins.data
                nested = self.vm.plans.get(id(body))
                if nested:
                    names.update(self.free_names(nested) - {name for name, _ in params})
        return names

    def lambda_scope(self):
        return Lower(self.vm, self.ids, None, self.extra)

    def callback(self, value, expected):
        # Lift expression lambdas into private functions. Captured values follow
        # the ordinary parameters, in declaration order.
        if isinstance(value, tuple) and value[0] == "bound":
            return value[1], value[2]
        if isinstance(value, str) and value in self.ids:
            return self.ids[value], []
        if not isinstance(value, tuple) or value[0] != "closure":
            self.reject("expected a named function or expression lambda")
        params, body = value[1]
        child = self.lambda_scope()
        names = [name for name, _ in params]
        if body.kind == "block":
            plan = None
            free = set(self.locals) - set(names)
        else:
            plan = self.vm.plans.get(id(body))
            if not plan:
                self.reject("unchecked callback")
            free = self.free_names(plan) - set(names)
        captures = [name for name in self.locals if name in free]
        if len(names) != len(expected):
            self.reject("callback arity")
        for name, typ in zip(names, expected):
            child.locals[name] = child.reg(typ)
        closed = []
        for name in captures:
            self.capture(child, name, closed)
        child.params = len(child.types)
        if plan:
            reg = child.expression(plan)
            child.code.append(["return", reg])
        else:
            child.lower_block(self.vm.blocks[id(body)])
            reg = child.code[-1][1]
        if type(reg) is not int:
            self.reject("expected a data result from callback")
        idx = len(self.ids) + len(self.extra)
        self.extra.append(dict(name=f"@lambda{idx}", params=child.params, returns=child.types[reg],
                               types=child.types, code=child.code))
        return idx, closed

    def capture(self, child, name, closed):
        value = self.locals[name]
        if isinstance(value, tuple) and value[0] == "bound":
            closed.extend(value[2])
            child.locals[name] = ("bound", value[1], [child.reg(self.types[r]) for r in value[2]])
        elif type(value) is int:
            closed.append(value)
            child.locals[name] = child.reg(self.types[value])
        else:
            self.reject("captured function value")

    def memo(self, sig, args):
        if not isinstance(sig, Signature) or len(args) not in (1, 2):
            self.reject("memoize signature")
        inputs = [self.normalize(t) for t in sig.inputs]
        target, closed = self.callback(args[0], inputs)
        n = len(inputs)
        tag = f"Memo#{target}.{n}"
        cache = self.reg(tag)
        self.code.append(["memo.new", cache, target, n, args[1] if len(args) == 2 else None, *closed])
        # A lifted wrapper receives the cache after the ordinary arguments, just
        # like an expression lambda receives its captured local variables.
        index = len(self.ids) + len(self.extra)
        out = self.normalize(sig.output)
        self.extra.append(dict(name=f"@memo{index}", params=n + 1, returns=out,
                               types=[*inputs, tag, out],
                               code=[["memo.call", n + 1, target, n, n, *range(n)], ["return", n + 1]]))
        return ("bound", index, [cache])

    def invoke(self, callee, args, dest):
        receiver = []
        if isinstance(callee, tuple) and callee[0] == "constructor":
            if any(type(a) is not int for a in args):
                self.reject("constructor argument")
            self.code.append([callee[1], dest, self.types[dest], *args])
            return
        if isinstance(callee, tuple) and callee[0] == "member":
            _, callee, receiver, native = callee
            if native:
                typ = self.types[receiver[0]] if receiver else None
                if self.web and typ == "Json" and callee != "toString":
                    self.code.append(["json." + callee, dest, *receiver, *args])
                    return
                if self.web and web_ops.is_result(typ) and callee != "toString":
                    op = "result." + callee
                    if op in web_ops.RESULT_CALLBACKS:
                        item = web_ops.error_type(typ) if callee == "mapError" else web_ops.primary(typ)
                        idx, closed = self.callback(args[0], [item])
                        self.code.append([op, dest, idx, *receiver, *closed])
                    else:
                        self.code.append([op, dest, *receiver, *args])
                    return
                if self.web and callee == "lazy":
                    self.code.append(["lazy", dest, *receiver])
                    return
                if self.web and web_ops.lazy(typ) and callee != "toString":
                    op = "lazy." + callee
                    if op in web_ops.LAZY_CALLBACKS:
                        idx, closed = self.callback(args[0], [typ.split("<", 1)[1][:-1]])
                        self.code.append([op, dest, idx, *receiver, *closed])
                    else:
                        self.code.append([op, dest, *receiver, *args])
                    return
                if self.web and web_ops.option(typ) and "option." + callee in web_ops.OPTION_CALLBACKS:
                    idx, closed = self.callback(args[0], [typ[7:-1]])
                    self.code.append(["option." + callee, dest, idx, *receiver, *closed])
                    return
                if self.web and callee == "toString":
                    self.code.append(["display", dest, *receiver])
                    return
                if any(type(a) is not int for a in args):
                    self.reject("non-value method argument")
                if self.web and receiver and web_ops.array(self.types[receiver[0]]) and callee != "join":
                    callee = "array." + callee
                elif self.web and receiver and self.types[receiver[0]] == "Range":
                    callee = "range." + callee
                self.code.append([callee, dest, *receiver, *args])
                return
        if self.web and isinstance(callee, tuple) and callee[0] == "bound":
            self.code.append(["call", dest, callee[1], *args, *callee[2]])
            return
        if not isinstance(callee, str):
            self.reject("indirect call")
        args = receiver + args
        if self.web and callee in ("generate", "unfold") and callee not in self.ids:
            idx, closed = self.callback(args[1], [self.types[args[0]]])
            self.code.append([callee, dest, idx, args[0], *closed])
        elif self.web and callee in web_ops.CALLBACKS and callee not in self.ids:
            if len(args) != (3 if callee in ("fold", "scan") else 2) or any(type(a) is not int for a in args[:-1]):
                self.reject("callback arguments")
            callback = args.pop()
            expected = [self.types[args[0]][6:-1]]
            if callee == "mapIndexed":
                expected.insert(0, "int")
            if callee in ("fold", "scan"):
                expected.insert(0, self.types[args[1]])
            idx, closed = self.callback(callback, expected)
            self.code.append([callee, dest, idx, *args, *closed])
        elif self.web and callee in npm_bridge.for_vm(self.vm).calls:
            method = npm_bridge.for_vm(self.vm).calls[callee]
            registers = []
            for kind, arg in zip(method.params, args):
                if isinstance(kind, npm_bridge.Callback):
                    index, captured = self.callback(arg, [kind.argument])
                    registers.append([index, *captured])
                elif type(arg) is int:
                    registers.append(arg)
                else:
                    self.reject("npm value argument")
            self.code.append(["npm", dest, callee, *registers])
        elif any(type(a) is not int for a in args):
            self.reject("function argument")
        elif self.web and callee == "Some" and callee not in self.ids:
            self.code.append(["some", dest, *args])
        elif self.web and callee in web_ops.NUMBERS and callee not in self.ids:
            self.code.append(["convertNumber", dest, callee, *args])
        elif self.web and callee in web_std.OPS and callee not in self.ids:
            self.code.append([callee, dest, *args])
        elif self.web and callee in web_ops.STANDARD and callee not in self.ids:
            self.code.append(["display" if callee == "toString" else callee, dest, *args])
        elif callee == "println":
            self.code.append(["print", *args])
        elif callee in self.ids:
            self.code.append(["call", dest, self.ids[callee], *args])
        else:
            self.reject(f"callee {callee}")

    def case_match(self, src, arms, dest):
        # Each arm has its own plan. Branch before evaluating its body so that
        # faults and effects in the unselected arm stay unobserved.
        typ = self.types[src]
        if web_ops.option(typ):
            tags = ("Some", "None")
            test = "isSome"
            fields = {"Some": (typ[7:-1], "unwrap")}
        elif web_ops.is_result(typ):
            tags = ("Ok", "Err")
            test = "result.isOk"
            fields = {"Ok": (web_ops.primary(typ), "result.okValue"),
                      "Err": (web_ops.error_type(typ), "result.errValue")}
        else:
            self.reject("expected Option or Result")
        cases = {tag: (slots, body) for tag, slots, _, body in arms}
        if len(arms) != 2 or any(a[2] for a in arms) or set(cases) != set(tags):
            self.reject(f"expected unguarded {tags[0]} and {tags[1]} arms")

        def emit_arm(tag):
            saved = self.locals.copy()
            slots, body = cases[tag]
            if slots and slots[0] != "_":
                item, op = fields[tag]
                value = self.reg(item)
                self.code.append([op, value, src])
                self.locals[slots[0]] = value
            reg = self.expression(self.vm.plans[id(body)])
            self.locals = saved
            if dest is not None:
                self.code.append(["copy", dest, reg])

        cond = self.reg("bool")
        self.code.append([test, cond, src])
        branch = ["if_false", None, cond]
        self.code.append(branch)
        emit_arm(tags[0])
        jump = ["jump", None]
        self.code.append(jump)
        branch[1] = len(self.code)
        emit_arm(tags[1])
        jump[1] = len(self.code)

    def expression(self, plan):
        constants = {}
        hints = {}
        if self.web:
            # Conditional arms copy into the same result. Propagate its known
            # element type back through nested branches to empty literals.
            for ins in reversed(plan.code):
                if ins.op in ("coerce", "copy"):
                    hint = hints.get(ins.dest, plan.types[ins.dest])
                    if isinstance(hint, Applied) and hint.item is not None:
                        hints[ins.inputs[0]] = hint
        # Dropping symbolic callee loads changes branch PCs. Relocate after emission.
        regs, callees, offsets, jumps = {}, {}, {}, []
        for pc, ins in enumerate(plan.code):
            self.vm.offset = ins.offset
            offsets[pc] = len(self.code)
            op, data, dst = ins.op, ins.data, ins.dest
            if self.class_step and self.class_step(ins, plan, regs, callees):
                continue
            if self.web and op == "constructor" and data[0] in web_std.VALUES:
                callees[dst] = "new" + data[0]
                continue
            if self.web and op == "constructor" and data[0] in ("Map", "Set"):
                callees[dst] = ("constructor", "new" + data[0])
                continue
            if self.web and op == "load" and data == "None" and data not in self.locals:
                regs[dst] = self.reg("None")
                self.code.append(["none", regs[dst]])
                continue
            if self.web and op == "load" and isinstance(self.locals.get(data), tuple):
                callees[dst] = self.locals[data]
                continue
            if self.web and op == "call" and callees.get(ins.inputs[0]) == "memoize" and "memoize" not in self.ids:
                callees[dst] = self.memo(plan.types[dst], [regs.get(r, callees.get(r)) for r in ins.inputs[1:]])
                continue
            if self.web and op == "load" and data == "pi" and data not in self.locals and data not in self.ids:
                regs[dst] = self.reg("real")
                self.number_literal(regs[dst], numeric.pi(self.vm.context.prec))
                continue
            if op == "load" and data not in self.locals:
                if (data not in self.ids and data != "println" and
                        not (self.web and data in ("generate", "unfold", "memoize", *web_ops.CALLBACKS, *web_ops.STANDARD, *npm_bridge.for_vm(self.vm).calls, "String", "Some"))):
                    self.reject(f"global {data}")
                callees[dst] = data
                continue
            if self.web and op == "member":
                key, member = data
                r = ins.inputs[0]
                if isinstance(plan.types[r], Product) and key in plan.types[r].labels:
                    regs[dst] = self.reg(plan.types[dst])
                    self.code.append(["field", regs[dst], regs[r], plan.types[r].labels.index(key)])
                elif key == "orElse" and r in regs and (web_ops.option(self.types[regs[r]]) or
                        web_ops.is_result(self.types[regs[r]]) or self.types[regs[r]] == "None"):
                    callees[dst] = ("member", key, [regs[r]], True)
                elif callees.get(r) == "String" and key == "format":
                    callees[dst] = ("member", "format", [], True)
                elif r in regs and self.types[regs[r]] + "." + key in web_std.OPS:
                    callees[dst] = ("member", self.types[regs[r]] + "." + key, [regs[r]], True)
                elif r in regs:
                    callees[dst] = ("member", key, [regs[r]], self.vm.native.get(id(member)) == key)
                else:
                    self.reject("member receiver")
                continue
            if self.web and op == "closure":
                callees[dst] = ("closure", data)
                continue
            if op in ("jump", "if_true", "if_false"):
                jumps.append((len(self.code), data))
                self.code.append([op, None, *(regs[r] for r in ins.inputs)])
                continue
            if op == "result":
                bound = callees.get(ins.inputs[0])
                if self.web and isinstance(bound, tuple) and bound[0] == "closure":
                    params, _ = bound[1]
                    if any(t is None for _, t in params):
                        self.reject("untyped standalone lambda")
                    idx, closed = self.callback(bound, [self.normalize(t) for _, t in params])
                    bound = ("bound", idx, closed)
                if self.web and isinstance(bound, tuple) and bound[0] == "bound":
                    result = bound
                    break
                if ins.inputs[0] not in regs:
                    self.reject("function value")
                result = regs[ins.inputs[0]]
                break
            typ = plan.types[dst]
            if self.web and op == "load" and typ == "?":
                typ = self.types[self.locals[data]]
            if self.web and isinstance(typ, Applied) and typ.item is None:
                typ = hints.get(dst, typ)
            # Promise calls can only be consumed by an immediate await. Fuse
            # them into a single checked npm instruction in the Web dialect.
            if self.web and isinstance(typ, Applied) and typ.name == "NpmPromise":
                if op not in ("call", "coerce"):
                    self.reject("expected a direct npm promise call")
                typ = typ.item
            if self.web and op == "await" and ins.inputs[0] in regs:
                source = plan.types[ins.inputs[0]]
                if isinstance(source, Applied) and source.name == "NpmPromise":
                    regs[dst] = regs[ins.inputs[0]]
                    continue
            if dst not in regs:
                regs[dst] = None if typ == "void" else self.reg(typ)
            target = regs[dst]
            inputs = ins.inputs
            if op == "call":
                if (inputs[0] not in callees or any(data[1]) and not
                        (self.web and callees[inputs[0]] == "approxEqual" and data[1] == (None, None, "tolerance"))):
                    self.reject("indirect call, named or spread argument")
                self.invoke(callees[inputs[0]], [regs.get(r, callees.get(r)) for r in inputs[1:]], target)
            elif self.web and op in ("spawn", "await"):
                self.code.append([op, target, regs[inputs[0]]])
            elif self.web and op == "try":
                idx, closed = self.callback(("closure", ((), data)), [])
                self.code.append(["attempt", target, idx, *closed])
            elif self.web and op == "match":
                self.case_match(regs[inputs[0]], data, target)
            elif self.web and op == "tuple":
                self.code.append(["tuple", target, *(regs[r] for r in inputs)])
            elif self.web and op == "index" and web_ops.product(self.types[regs[inputs[0]]]):
                fields = web_ops.fields(self.types[regs[inputs[0]]])
                pos = constants.get(inputs[1])
                if pos is None or not -len(fields) <= pos < len(fields):
                    self.reject("tuple index")
                self.code.append(["field", target, regs[inputs[0]], pos % len(fields)])
            elif self.web and op == "array":
                self.code.append(["array", target, self.types[target][6:-1],
                                  *[[flag, regs[r]] for flag, r in zip(data, inputs)]])
            elif self.web and op == "coerce" and self.types[target] in ("Array<rat>", "Array<Array<rat>>") and self.types[regs[inputs[0]]] != self.types[target]:
                self.code.append(["ratArray" if self.types[target] == "Array<rat>" else "ratRows", target, regs[inputs[0]]])
            elif self.web and op == "coerce" and self.types[target] in web_ops.NUMBERS:
                self.code.append(["convertNumber", target, self.types[target], regs[inputs[0]]])
            elif self.web and op in ("index", "join", "display", "spread", "coerce"):
                opcode = {"join": "concat", "spread": "copy", "coerce": "copy"}.get(op, op)
                if any(r not in regs for r in inputs):
                    self.reject("function operand")
                self.code.append([opcode, target, *(regs[r] for r in inputs)])
            elif self.web and op == "text":
                self.code.append(["text", target, self.vm.unescape(data)])
            elif op == "load":
                self.code.append(["copy", target, self.locals[data]])
            elif op in ("literal", "const"):
                value = self.vm.literal(data) if op == "literal" else data
                if type(value) is int:
                    constants[dst] = value
                if self.web and self.types[target] in web_ops.NUMBERS:
                    self.number_literal(target, value)
                elif self.web and isinstance(value, str):
                    self.code.append(["text", target, value])
                else:
                    self.code.append(["const", target, str(int(value))])
            elif op in ("copy", "unary", "binary"):
                if any(r not in regs for r in inputs):
                    self.reject("function operand")
                opcode = ({"-": "neg", "+": "copy", "!": "not"}[data] if op == "unary"
                          else data if op == "binary" else "copy")
                if op == "unary" and inputs[0] in constants and data in ("+", "-"):
                    constants[dst] = constants[inputs[0]] * (-1 if data == "-" else 1)
                if self.web and op == "binary" and (
                        data in ("/", "**") or data != "in" and any(self.types[regs[r]] in web_ops.NUMBERS for r in inputs)):
                    name = "numberTest" if self.types[target] == "bool" else "numberOp"
                    self.code.append([name, target, data, *(regs[r] for r in inputs)])
                    continue
                if self.web and opcode == "neg" and self.types[target] in web_ops.NUMBERS:
                    opcode = "numberNeg"
                if self.web and opcode == "+" and typ == "String":
                    opcode = "concat"
                self.code.append([opcode, target, *(regs[r] for r in inputs)])
            else:
                self.reject(f"instruction {op}")
        for index, old in jumps:
            self.code[index][1] = offsets[old]
        return result

    def foreach(self, stmt):
        seq = self.expression(stmt.expr)
        typ = self.types[seq]
        if typ == "Range" or web_ops.array(typ):
            typ = "Sequence<int>" if typ == "Range" else "Sequence" + typ[5:]
            source, seq = seq, self.reg(typ)
            self.code.append(["lazy", seq, source])
        if not typ.startswith("Sequence<"):
            self.reject("foreach currently expects a bounded Sequence")
        child = self.lambda_scope()
        child.locals[stmt.name] = child.reg(typ[9:-1])
        captures = []
        for key, reg in self.locals.items():
            if key != stmt.name and (type(reg) is int or isinstance(reg, tuple) and reg[0] == "bound"):
                self.capture(child, key, captures)
        params = len(child.types)
        for line in stmt.data[1].statements:
            if line.op == "bind" and line.data.kind == "binding" and not (
                    line.data.get("condition") or line.data.get("unpack")):
                child.locals[line.name] = child.expression(self.vm.plans[id(line.data.get("expr"))])
                continue
            if line.op not in ("let", "eval", "discard"):
                self.reject(f"foreach body: {line.op}")
            result = child.expression(line.expr)
            if line.op == "let":
                child.locals[line.name] = result
        index = len(self.ids) + len(self.extra)
        self.extra.append(dict(name=f"@each{index}", params=params, returns="void",
                               types=child.types, code=child.code + [["return", None]]))
        self.code.append(["lazy.each", None, index, seq, *captures])

    def loop(self, node):
        states = []
        for state in node.all("loopState"):
            r = self.expression(self.vm.plans[id(state.get("expr"))])
            if type(r) is not int:
                self.reject("loop state must be data")
            dest = self.reg(self.vm.loop_types[id(state)])
            self.code.append(["copy", dest, r])
            self.locals[state.parts[1]] = dest
            states.append(dest)
        start = len(self.code)
        condition = self.expression(self.vm.plans[id(node.get("expr"))])
        exit_loop = ["if_false", None, condition]
        self.code.append(exit_loop)
        scope = self.locals.copy()
        body = node.get("loopBody")
        for stmt in self.vm.blocks[id(body)].statements:
            if stmt.op == "loop":
                self.loop(stmt.data)
            elif stmt.op in ("let", "eval", "discard"):
                reg = self.expression(stmt.expr)
                if stmt.op == "let":
                    self.locals[stmt.name] = reg
            elif stmt.op == "bind" and not (stmt.data.get("unpack") or stmt.data.get("condition")):
                self.locals[stmt.name] = self.expression(self.vm.plans[id(stmt.data.get("expr"))])
            else:
                self.reject("loop body: " + stmt.op)
        # Compute every argument against the old state before committing any of them.
        updates = [self.expression(self.vm.plans[id(e)]) for e in body.all("expr")]
        if any(ins[0] in web_ops.LAZY_CALLBACKS + ("lazy", "memo.new") for ins in self.code[start:]):
            self.reject("deferred capture in loop")
        for dest, value in zip(states, updates, strict=True):
            self.code.append(["copy", dest, value])
        self.code.append(["loop_back", start])
        exit_loop[1] = len(self.code)
        self.locals = scope

    def lower(self, fn):
        if expr := fn.get("expr"):
            reg = self.expression(self.vm.plans[id(expr)])
            self.code.append(["return", reg])
        else:
            self.lower_block(self.vm.blocks[id(fn.get("block"))])
        return dict(name=self.name, params=self.params, returns=self.returns,
                    types=self.types, code=self.code)


    def lower_block(self, block):
        for stmt in block.statements:
            self.vm.offset = stmt.offset
            if stmt.op == "loop":
                self.loop(stmt.data)
                continue
            if self.web and stmt.op == "local":
                fn = stmt.data
                params = fn.get("parameters").all("parameter")
                if fn.get("contracts").all("contract") or fn.get("typeParams") or any(p.get("expr") for p in params):
                    self.reject("local function signature")
                names = [(p.parts[1], typename(p.get("type"))) for p in params]
                callback = ("closure", (names, fn.get("expr") or fn.get("block")))
                idx, closed = self.callback(callback, [self.normalize(t) for _, t in names])
                self.locals[stmt.name] = ("bound", idx, closed)
                continue
            if self.web and stmt.op == "foreach":
                self.foreach(stmt)
                continue
            if stmt.op == "bind":
                binding = stmt.data
                if self.web and binding.kind == "constant":
                    self.locals[stmt.name] = self.constant(self.vm.constants[id(binding)])
                    continue
                if binding.kind != "binding" or (not self.web and (binding.get("unpack") or binding.get("condition"))):
                    self.reject("constrained or constant binding")
                plan = self.vm.plans[id(binding.get("expr"))]
            elif stmt.op in ("let", "return", "eval", "discard"):
                plan = stmt.expr
            else:
                self.reject(f"statement {stmt.op}")
            reg = self.expression(plan) if plan else None
            if stmt.op == "bind" and binding.get("unpack"):
                slots = binding.get("unpack").all("slot")
                if not web_ops.product(self.types[reg]):
                    self.reject("tuple unpack")
                fields = web_ops.fields(self.types[reg])
                for i, slot in enumerate(slots):
                    name = slot.parts[0]
                    if name != "_":
                        self.locals[name] = self.reg(fields[i])
                        self.code.append(["field", self.locals[name], reg, i])
            elif stmt.op in ("bind", "let"):
                self.locals[stmt.name] = reg
            elif stmt.op == "return":
                self.code.append(["return", reg])
                break
            if self.web and stmt.op == "bind":
                for condition in binding.all("condition"):
                    self.guard(condition.get("expr"), "ConstraintViolation")
        if not self.code or self.code[-1][0] != "return":
            self.code.append(["return", None])


def export(vm, *, web=False):
    if "main" not in vm.functions or set(vm.functions).intersection({"println", "abs", "min", "max", "int", "String"}):
        raise Unsupported("IR requires main and non-conflicting function names")
    if not web and (vm.objects.decls or vm.aliases or vm.constants or any(len(g) != 1 for g in vm.groups.values())):
        raise Unsupported("scalar IR requires main and simple top-level functions")
    ids = {name: i for i, name in enumerate(vm.functions)}
    extra = [] if web else None
    if web:
        # Overload resolution is static. Compile each selected signature on
        # demand, keeping the public JS namespace unambiguous.
        ids = {name: i for i, name in enumerate(n for n, f in vm.functions.items()
               if not f.get("typeParams") and len(vm.groups[n]) == 1 and not n.startswith("operator "))}
        if "main" not in ids:
            raise Unsupported("Web IR requires a concrete main")
        from class_ir import lower_classes
        functions, classes = lower_classes(vm, ids, extra)
        program = dict(format=web_ops.FORMAT, entry=ids["main"], public=len(ids),
                       functions=functions + extra, classes=classes)
        if vm.context.prec != numeric.DEFAULT_PRECISION:
            program["precision"] = vm.context.prec
        validate(program, extension=web_ops.dialect(program, npm_bridge.for_vm(vm)))
        web_ops.async_functions(program["functions"], npm_bridge.for_vm(vm))
        return program
    functions = [Lower(vm, ids, fn).lower(fn) for fn in vm.functions.values()]
    program = dict(format=FORMAT, entry=ids["main"], functions=functions)
    validate(program)
    return program
