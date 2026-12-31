"""Lower the checked scalar subset to self-contained, numbered instructions."""
from ir_c import FORMAT, validate
from objects import Unsupported
from typecheck import typename

SCALARS = ("int", "bool")


class Lower:
    def __init__(self, vm, ids, fn):
        self.vm = vm
        self.ids = ids
        self.name = fn.parts[1]
        self.code = []
        self.types = []
        self.locals = {}
        self.returns = typename(fn.get("type"))
        if (fn.get("typeParams") or fn.get("contracts").all("contract")
                or self.returns not in (*SCALARS, "void")):
            self.reject("signature or contract")
        for p in fn.get("parameters").all("parameter"):
            if p.get("expr"):
                self.reject("default argument")
            self.locals[p.parts[1]] = self.reg(typename(p.get("type")))
        self.params = len(self.types)

    def reject(self, what):
        raise Unsupported(f"scalar IR in {self.name}: {what}")

    def reg(self, typ):
        if typ not in SCALARS:
            self.reject(f"type {typ}")
        self.types.append(typ)
        return len(self.types) - 1

    def expression(self, plan):
        # Dropping symbolic callee loads changes branch PCs. Relocate after emission.
        regs, callees, offsets, jumps = {}, {}, {}, []
        for pc, ins in enumerate(plan.code):
            self.vm.offset = ins.offset
            offsets[pc] = len(self.code)
            op, data, dst = ins.op, ins.data, ins.dest
            if op == "load" and data not in self.locals:
                if data not in self.ids and data != "println":
                    self.reject(f"global {data}")
                callees[dst] = data
                continue
            if op in ("jump", "if_true", "if_false"):
                jumps.append((len(self.code), data))
                self.code.append([op, None, *(regs[r] for r in ins.inputs)])
                continue
            if op == "result":
                if ins.inputs[0] not in regs:
                    self.reject("function value")
                result = regs[ins.inputs[0]]
                break
            typ = plan.types[dst]
            if dst not in regs:
                regs[dst] = None if typ == "void" else self.reg(typ)
            target = regs[dst]
            inputs = ins.inputs
            if op == "call":
                if inputs[0] not in callees or any(data[1]):
                    self.reject("indirect call, named or spread argument")
                name = callees[inputs[0]]
                if any(r not in regs for r in inputs[1:]):
                    self.reject("function argument")
                args = [regs[r] for r in inputs[1:]]
                if name == "println" and name not in self.ids:
                    self.code.append(["print", *args])
                else:
                    self.code.append(["call", target, self.ids[name], *args])
            elif op == "load":
                self.code.append(["copy", target, self.locals[data]])
            elif op in ("literal", "const"):
                value = self.vm.literal(data) if op == "literal" else data
                self.code.append(["const", target, str(int(value))])
            elif op in ("copy", "unary", "binary"):
                if any(r not in regs for r in inputs):
                    self.reject("function operand")
                opcode = ({"-": "neg", "+": "copy", "!": "not"}[data] if op == "unary"
                          else data if op == "binary" else "copy")
                self.code.append([opcode, target, *(regs[r] for r in inputs)])
            else:
                self.reject(f"instruction {op}")
        for index, old in jumps:
            self.code[index][1] = offsets[old]
        return result

    def lower(self, fn):
        if expr := fn.get("expr"):
            reg = self.expression(self.vm.plans[id(expr)])
            self.code.append(["return", reg])
        else:
            block = self.vm.blocks[id(fn.get("block"))]
            for stmt in block.statements:
                self.vm.offset = stmt.offset
                if stmt.op == "bind":
                    binding = stmt.data
                    if (binding.kind != "binding" or binding.get("unpack")
                            or binding.get("condition")):
                        self.reject("constrained or constant binding")
                    plan = self.vm.plans[id(binding.get("expr"))]
                elif stmt.op in ("let", "return", "eval", "discard"):
                    plan = stmt.expr
                else:
                    self.reject(f"statement {stmt.op}")
                reg = self.expression(plan) if plan else None
                if stmt.op in ("bind", "let"):
                    self.locals[stmt.name] = reg
                elif stmt.op == "return":
                    self.code.append(["return", reg])
                    break
            if not self.code or self.code[-1][0] != "return":
                self.code.append(["return", None])
        return dict(name=self.name, params=self.params, returns=self.returns,
                    types=self.types, code=self.code)


def export(vm):
    if ("main" not in vm.functions or vm.objects.decls or vm.aliases or vm.constants
            or set(vm.functions).intersection({"println", "abs", "min", "max", "int", "String"})
            or any(len(group) != 1 for group in vm.groups.values())):
        raise Unsupported("scalar IR requires main and simple top-level functions")
    ids = {name: i for i, name in enumerate(vm.functions)}
    functions = [Lower(vm, ids, fn).lower(fn) for fn in vm.functions.values()]
    program = dict(format=FORMAT, entry=ids["main"], functions=functions)
    validate(program)
    return program
