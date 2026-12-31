"""Lower checked classes to numbered slots and closed dispatch tables."""
from ir import Builder
from objects import Unsupported
from overloads import inputs
from scalar_ir import Lower
from typecheck import typename, substitute
from web_ops import ClassDialect


class Classes:
    def __init__(self, vm, ids, extra):
        self.vm, self.ids, self.extra = vm, ids, extra
        self.methods = {}
        self.objects = vm.objects
        self.bindings = {}
        self.layouts = {}
        # A generic base can be projected if all uses agree on one concrete
        # specialization. Keep incompatible specializations out of the same layout.
        for decl in self.objects.decls.values():
            for ref in self.objects.bases(decl):
                name = ref.parts[0]
                tp = self.objects.decls[name].get("typeParams")
                if tp:
                    mapping = dict(zip(tp.parts[1:-1:2], (typename(t.get("type")) for t in ref.all("typeArg"))))
                    if self.bindings.setdefault(name, mapping) != mapping:
                        raise Unsupported("Web IR requires a single specialization per base")
        for name, decl in self.objects.decls.items():
            if decl.get("typeParams") and (name not in self.bindings or name not in self.objects.abstract):
                raise Unsupported("Web IR requires concrete class declarations")
            bases = []
            def visit(d):
                for ref in self.objects.bases(d):
                    key = ref.parts[0]
                    if "@" + key not in bases:
                        bases.append("@" + key)
                        visit(self.objects.decls[key])
            visit(decl)
            slots = []
            for key, (owner, _) in self.objects.layouts[name].fields.items():
                source = self.objects.decls[owner]
                field = next((f for f in inputs(source) if f.parts[1] == key), None)
                if field is None:
                    field = next(m.get("field") for m in source.all("member")
                                 if m.get("field") and m.get("field").parts[1] == key)
                slots.append(self.normalize(typename(field.get("type")), owner))
            self.layouts["@" + name] = dict(bases=bases, slots=slots, concrete=name not in self.objects.abstract)
        self.dialect = ClassDialect(self.layouts)

    def normalize(self, typ, owner=None):
        typ = substitute(typ, self.bindings.get(owner, {}))
        if isinstance(typ, str) and typ in self.objects.decls:
            return "@" + typ
        return Lower.normalize(self, typ)

    web = True

    def method(self, kind, owner, fn, labels=()):
        key = kind, owner, id(fn), tuple(labels)
        if key in self.methods:
            return self.methods[key]
        # Reserve the number first. Recursive calls can refer to this body.
        i = len(self.ids) + len(self.extra)
        self.methods[key] = i
        offset = len(self.extra)
        self.extra.append(None)
        child = ClassLower(self, owner, kind)
        child.locals["this"] = child.reg("@" + kind)
        if fn is None:
            child.params = 1
            child.returns = "void"
            for area, rule in self.objects.layouts[kind].checks:
                child.owner = area
                child.guard(rule.get("expr"), "InvariantViolation")
            child.code.append(["return", None])
            result = dict(types=child.types, params=1, returns="void", code=child.code)
        else:
            child.signature(fn, labels)
            result = child.lower(fn)
        result["name"] = f"@method{i}"
        self.extra[offset] = result
        return i


class ClassLower(Lower):
    def __init__(self, context, owner=None, kind=None):
        super().__init__(context.vm, context.ids, None, context.extra)
        self.ctx, self.owner, self.kind = context, owner, kind
        self.allowed = context.dialect.valid
        self.obj = context.objects
        self.initializing = set()

    def normalize(self, typ):
        if typ == "Self" and self.kind:
            return "@" + self.kind
        return self.ctx.normalize(typ, self.owner)

    def signature(self, fn, labels=None):
        self.name = fn.parts[1]
        self.returns = self.normalize(typename(fn.get("type")))
        if fn.get("typeParams") or not (self.returns == "void" or self.allowed(self.returns)):
            self.reject("unsupported method or function signature")
        params = inputs(fn)
        names = [p.parts[1] for p in params]
        if labels is None:
            if any(p.get("expr") for p in params):
                self.reject("default argument on an exported function")
            labels = (None,) * len(params)
        given = self.vm.bind_args(self.name, names, [(k, i) for i, k in enumerate(labels)])
        for name in given:
            t = typename(params[names.index(name)].get("type"))
            if getattr(t, "length", None) is not None:
                self.reject("fixed-length parameter")
            given[name] = self.reg(t)
        self.params = len(self.types)
        for name, param in zip(names, params):
            self.locals[name] = given[name] if name in given else self.expr(param.get("expr"))

    def expr(self, node):
        if id(node) not in self.vm.plans:
            self.reject("expression without a checked plan")
        return self.expression(self.vm.plans[id(node)])

    def guard(self, node, fault):
        self.code.append(["guard", None, self.expr(node), fault])

    def contracts(self, fn, post):
        saved = self.owner
        for area, signature in reversed(list(self.obj.lineage(saved, fn))):
            self.owner = area
            for rule in signature.get("contracts").all("contract"):
                if "debug" in rule.parts:
                    if self.vm.debug:
                        self.reject("debug contract")
                    continue
                if ("return" in rule.words()) == post:
                    self.guard(rule.get("expr"), "PostconditionViolation" if post else "PreconditionViolation")
        self.owner = saved

    def lower(self, fn):
        self.contracts(fn, False)
        params = self.locals.copy()
        result = super().lower(fn)
        last = self.code.pop()
        self.locals = {**params, "return": last[1]}
        self.contracts(fn, True)
        self.code.append(last)
        return result

    def dispatch(self, src, dest, args, key=None, selected=None, parent=None, labels=()):
        kind = self.types[src]
        targets = {}
        for tag in self.ctx.dialect.kinds(kind):
            if key is None:
                owner, fn = tag[1:], None
            else:
                owner, fn = self.obj.resolve_method(parent or tag[1:], key, self.owner, selected)
                if self.obj.is_abstract(fn):
                    self.reject("abstract method")
            targets[tag] = self.ctx.method(tag[1:], owner, fn, labels)
        if not targets:
            self.reject("no concrete receiver")
        ret = "void" if dest is None else self.types[dest]
        self.code.append(["dispatch", dest, src, ret, targets, *args])

    def finish(self, reg):
        if any(self.obj.layouts[t[1:]].checks for t in self.ctx.dialect.kinds(self.types[reg])):
            self.dispatch(reg, None, [])

    def arguments(self, site):
        pairs = []
        if site:
            for a in Builder.arguments(site):
                if not a.get("expr") or "..." in a.parts:
                    self.reject("partial or spread constructor call")
                pairs.append((a.parts[0] if a.kind == "namedArg" else None, self.expr(a.get("expr"))))
        return pairs

    def initialize(self, name, ctor, pairs, fields):
        decl = self.obj.decls[name]
        if self.obj.constructors[name] and ctor is None:
            self.reject("unresolved constructor")
        if ctor is decl:
            ctor = None
        key = (name, id(ctor))
        if key in self.initializing:
            self.reject("recursive constructor")
        self.initializing.add(key)
        saved = self.locals, self.owner
        self.locals, self.owner = {}, name
        params = inputs(ctor or decl)
        given = self.vm.bind_args(name, [p.parts[1] for p in params], pairs)
        for param in params:
            label = param.parts[1]
            self.locals[label] = given[label] if label in given else self.expr(param.get("expr"))
        if ctor:
            self.contracts(ctor, False)
        call = self.obj.delegations.get(id(ctor))
        if call:
            self.initialize(name, self.obj.selected_ctors[id(call)], self.arguments(call.get("arguments")), fields)
        else:
            base = self.obj.layouts[name].parent
            if base:
                self.initialize(base, self.obj.selected_ctors.get(id(decl)), self.arguments(decl.get("arguments")), fields)
            if primary := decl.get("primary"):
                for p in primary.all("fieldParam"):
                    if p.get("access"):
                        label = p.get("parameter").parts[1]
                        fields[label] = self.locals[label]
            def assign(label, node):
                if label in fields or self.obj.layouts[name].fields.get(label, (None,))[0] != name:
                    self.reject("invalid field assignment")
                env = self.locals
                self.locals = {**fields, **env}
                fields[label] = self.expr(node)
                self.locals = env
            for member in decl.all("member"):
                field = member.get("field")
                if field and field.get("expr"):
                    assign(field.parts[1], field.get("expr"))
            if ctor:
                for stmt in ctor.get("block").all("statement"):
                    if stmt.parts[0] != "this":
                        self.reject("constructor statement")
                    assign(stmt.parts[2], stmt.get("expr"))
        self.initializing.remove(key)
        self.locals, self.owner = saved

    def update(self, src, target, groups):
        for group in groups:
            layout = self.obj.layouts[self.types[src][1:]]
            changes = []
            for node in group:
                key = node.parts[0]
                self.obj.visible(*layout.fields[key], self.owner)
                changes.append([list(layout.fields).index(key), self.expr(node.get("expr"))])
            self.code.append(["replaceFields", target, src, *changes])
            self.finish(target)
            src = target

    def class_step(self, ins, plan, regs, callees):
        op, dst, data, args = ins.op, ins.dest, ins.data, ins.inputs
        def register(typ=None):
            if dst not in regs:
                t = plan.types[dst] if typ is None else typ
                regs[dst] = None if t == "void" else self.reg(t)
            return regs[dst]

        if op == "constructor" and data[0] in self.obj.decls:
            callees[dst] = ("class", *data)
        elif op in ("construct", "construct_with"):
            target = callees.get(args[0])
            if not isinstance(target, tuple) or target[0] != "class":
                self.reject("constructor reference")
            _, name, ctor = target
            groups, labels = data
            if "..." in labels or any(r not in regs for r in args[1:]):
                self.reject("spread or partial constructor call")
            fields = {}
            self.initialize(name, ctor, [(k, regs[r]) for k, r in zip(labels, args[1:])], fields)
            order = self.obj.layouts[name].fields
            if fields.keys() != order.keys():
                self.reject("missing field initialization")
            out = register("@" + name)
            self.code.append(["instance", out, "@" + name, *(fields[k] for k in order)])
            self.finish(out)
            if op == "construct_with":
                self.update(out, out, groups)
        elif op in ("with", "with_chain"):
            src = regs[args[0]]
            self.update(src, register(self.types[src]), [data] if op == "with" else data)
        elif op == "super":
            callees[dst] = ("super", self.locals["this"], self.obj.layouts[self.owner].parent)
        elif op == "load" and data == "this" and "this" in self.locals:
            regs[dst] = self.locals["this"]
        elif op == "load" and data not in self.locals and data in ("min", "max"):
            callees[dst] = ("builtin", data + "Int")
        elif op in ("member", "load"):
            if op == "load":
                if data in self.locals:
                    return False
                if "this" not in self.locals:
                    if (data not in self.ids and data not in ("println", "Some", "None", "String")
                            and any(data in layout.methods for layout in self.obj.layouts.values())):
                        callees[dst] = ("free", data)
                        return True
                    return False
                src, key, site, parent = self.locals["this"], data, None, None
            else:
                key, site = data
                ref = callees.get(args[0])
                if isinstance(ref, tuple) and ref[0] == "super":
                    _, src, parent = ref
                else:
                    src, parent = regs.get(args[0]), None
            if src is None or self.types[src] not in self.ctx.layouts:
                return False
            layout = self.obj.layouts[parent or self.types[src][1:]]
            if key in layout.fields:
                self.obj.visible(*layout.fields[key], self.owner)
                i = list(layout.fields).index(key)
                typ = self.ctx.layouts[self.types[src]]["slots"][i]
                self.code.append(["slot", register(typ), src, i])
            elif key in layout.methods:
                callees[dst] = ("method", src, key, self.obj.selected_methods.get(id(site)), parent)
            else:
                return False
        elif op == "call":
            target = callees.get(args[0])
            if not isinstance(target, tuple) or target[0] not in ("method", "builtin", "free"):
                return False
            if "..." in data[1] or any(r not in regs for r in args[1:]):
                self.reject("spread or partial method call")
            values = [regs[r] for r in args[1:]]
            if target[0] == "builtin":
                self.code.append([target[1], register(), *values])
            else:
                labels = data[1]
                if target[0] == "free":
                    src, key, selected, parent = values.pop(0), target[1], None, None
                    labels = labels[1:]
                else:
                    _, src, key, selected, parent = target
                selected = self.obj.selected_methods.get(id(data[0]), selected)
                self.dispatch(src, register(), values, key, selected, parent, labels)
        else:
            return False
        return True


def lower_classes(vm, ids, extra):
    context = Classes(vm, ids, extra)
    functions = []
    for fn in vm.functions.values():
        lower = ClassLower(context)
        lower.signature(fn)
        functions.append(lower.lower(fn))
    return functions, context.layouts
