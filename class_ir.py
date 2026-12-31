"""Lower checked classes to numbered slots and closed dispatch tables."""
from ir import Builder
from diagnostics import Unsupported
from overloads import inputs
from lowering import Lower
from ir_conversions import convert, integer_cast, move
from type_model import Nominal, Signature, base, typename, substitute
import ir_types


def needs_specialization(fn):
    """Public IR parameters are data. Bind callbacks at each concrete call site."""
    return fn.get("typeParams") is not None or any(
        isinstance(typename(p.get("type")), Signature) for p in inputs(fn))


class Classes:
    def __init__(self, vm, ids, extra, available=None):
        self.vm, self.ids, self.extra = vm, ids, extra
        self.available = ids if available is None else available
        self.methods = {}
        self.objects = vm.objects
        self.pending = []
        self.raw = {}
        self.bindings = {}
        self.layouts = {}
        self.instances = {}
        if available is None:
            for name, decl in self.objects.decls.items():
                if not decl.get("typeParams"):
                    self.normalize(name)

    typed = True

    def valid(self, typ):
        return isinstance(typ, str) and (typ in self.layouts or ir_types.class_container(typ, self.layouts) or ir_types.valid(typ))

    def normalize(self, typ):
        name = base(typ)
        if name == "nat":
            return "int"
        if name in self.vm.aliases:
            raw = typename(self.vm.aliases[name].get("type"))
            if raw != "int":
                raise Unsupported("Web distinct types currently require int")
            tag = "@distinct::" + name
            self.layouts[tag] = dict(bases=[], slots=["int"], concrete=True)
            return tag
        if name in self.vm.enums and name not in ("Option", "Result"):
            tag = "@" + str(typ)
            if tag in self.layouts:
                return tag
            args = typ.args if isinstance(typ, Nominal) else ()
            params = self.vm.checked.enum_parameters[name]
            if len(params) != len(args) or len(tag) > 1024 or tag.count("<") > 64:
                raise Unsupported("Web enum requires concrete type arguments")
            self.layouts[tag] = dict(bases=[], slots=[], concrete=False)
            mapping = dict(zip(params, args))
            for case in self.vm.enums[name]:
                slots = [self.normalize(substitute(t, mapping)) for t in self.vm.checked.case_types[case]]
                self.layouts[tag + "$" + case] = dict(bases=[tag], slots=slots, concrete=True)
            return tag
        if name not in self.objects.decls:
            return Lower.normalize(self, typ)
        tag = "@" + str(typ)
        if tag in self.layouts:
            return tag
        decl = self.objects.decls[name]
        tp = decl.get("typeParams")
        variables = tp.parts[1:-1:2] if tp else ()
        args = typ.args if isinstance(typ, Nominal) else ()
        if len(args) != len(variables) or len(tag) > 1024 or tag.count("<") > 64:
            raise Unsupported("Web IR requires finite, concrete class arguments")
        # Publish the identity before walking fields, which can be recursive.
        self.raw[tag] = name
        mapping = dict(zip(variables, args))
        scopes = self.bindings[tag] = {name: mapping}
        bases, slots = [], []
        self.layouts[tag] = dict(bases=bases, slots=slots, concrete=name not in self.objects.abstract)
        for arg in args:
            if not self.valid(self.normalize(arg)):
                raise Unsupported(f"unsupported Web class argument {arg}")
        for ref in self.objects.bases(decl):
            parent = self.normalize(substitute(typename(ref), mapping))
            for ancestor in [parent, *self.layouts[parent]["bases"]]:
                if ancestor not in bases:
                    bases.append(ancestor)
            for area, bound in self.bindings[parent].items():
                if scopes.setdefault(area, bound) != bound:
                    raise Unsupported("conflicting inherited type arguments")
        for key, (owner, _) in self.objects.layouts[name].fields.items():
            source = self.objects.decls[owner]
            field = next((f for f in inputs(source) if f.parts[1] == key), None)
            if field is None:
                field = next(m.get("field") for m in source.all("member")
                             if m.get("field") and m.get("field").parts[1] == key)
            slots.append(self.normalize(substitute(typename(field.get("type")), scopes[owner])))
        return tag

    def resolve(self):
        # A later constructor or a specialized method can add receivers to
        # earlier calls. Fill tables until the reachable layouts stabilize.
        while True:
            count = len(self.layouts)
            for kind, targets, owner, key, selected, parent, labels, bindings, callbacks in self.pending:
                for tag, info in list(self.layouts.items()):
                    if tag in targets or not info["concrete"] or not (tag == kind or kind in info["bases"]):
                        continue
                    raw = self.raw[tag]
                    if key is None:
                        area, fn = raw, None
                    else:
                        area, fn = self.objects.resolve_method(parent or raw, key, owner, selected)
                        if self.objects.is_abstract(fn):
                            raise Unsupported("abstract method")
                    targets[tag] = self.method(tag, area, fn, labels, bindings, callbacks)
            if count == len(self.layouts):
                break
        if any(not targets for _, targets, *_ in self.pending):
            raise Unsupported("Web IR requires a concrete receiver")

    def function(self, fn, bindings, labels, callbacks):
        # Captures are parameters, never part of the cache key. Two invocations
        # may share a body even when the captured values differ.
        key = id(fn), tuple(bindings.items()), labels, tuple(callbacks.items())
        if key in self.instances:
            return self.instances[key]
        if len(self.instances) >= 1024:
            raise Unsupported("Web IR specialization limit")
        index = len(self.ids) + len(self.extra)
        self.instances[key] = index
        offset = len(self.extra)
        self.extra.append(None)
        child = ClassLower(self)
        child.generic = bindings
        child.signature(fn, labels, callbacks)
        result = child.lower(fn)
        result["name"] = f"@generic{index}"
        self.extra[offset] = result
        return index

    def method(self, kind, owner, fn, labels, bindings, callbacks):
        key = kind, owner, id(fn), tuple(labels), tuple(bindings.items()), tuple(callbacks.items())
        if key in self.methods:
            return self.methods[key]
        if len(self.methods) >= 4096:
            raise Unsupported("Web IR method specialization limit")
        # Reserve the number first. Recursive calls can refer to this body.
        i = len(self.ids) + len(self.extra)
        self.methods[key] = i
        offset = len(self.extra)
        self.extra.append(None)
        child = ClassLower(self, owner, kind)
        child.generic = bindings
        child.locals["this"] = child.reg(kind)
        if fn is None:
            child.params = 1
            child.returns = "void"
            for area, rule in self.objects.layouts[self.raw[kind]].checks:
                child.owner = area
                child.guard(rule.get("expr"), "InvariantViolation")
            child.code.append(["return", None])
            result = dict(types=child.types, params=1, returns="void", code=child.code)
        else:
            child.signature(fn, labels, callbacks)
            result = child.lower(fn)
        result["name"] = f"@method{i}"
        self.extra[offset] = result
        return i


class ClassLower(Lower):
    def __init__(self, context, owner=None, kind=None):
        super().__init__(context.vm, context.ids, None, context.extra)
        self.ctx, self.owner, self.kind = context, owner, kind
        self.available = context.available
        self.allowed = context.valid
        self.generic = {}
        self.obj = context.objects
        self.initializing = set()

    def function_id(self, name):
        # The exported roots have stable IDs. Reserve each reachable private
        # body via the same specialization cache used by generic functions.
        if name in self.ids:
            return self.ids[name]
        fn = self.vm.functions[name]
        return self.ctx.function(fn, {}, (None,) * len(inputs(fn)), {})

    def concrete(self, typ):
        scope = self.ctx.bindings[self.kind][self.owner] if self.kind else {}
        return substitute(typ, {**scope, **self.generic})

    def normalize(self, typ):
        return self.kind if typ == "Self" and self.kind else self.ctx.normalize(self.concrete(typ))

    def arguments_at(self, site):
        return {k: self.concrete(t) for k, t in self.vm.checked.type_arguments.get(id(site), {}).items()}

    def signature(self, fn, labels=None, callbacks=None):
        self.name = fn.parts[1]
        self.returns = self.normalize(typename(fn.get("type")))
        if (fn.get("typeParams") and not self.generic) or not (self.returns == "void" or self.allowed(self.returns)):
            self.reject("unsupported method or function signature")
        params = inputs(fn)
        names = [p.parts[1] for p in params]
        if labels is None:
            labels = (None,) * len(params)
        given = self.vm.bind_args(self.name, names, [(k, i) for i, k in enumerate(labels)])
        for name in given:
            if callbacks and name in callbacks:
                index, types = callbacks[name]
                given[name] = ("bound", index, [self.reg(t) for t in types])
                continue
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

    def dispatch(self, src, dest, args, key=None, selected=None, parent=None, labels=(), site=None):
        targets = {}
        kind = self.types[src]
        bindings = self.arguments_at(site)
        callbacks = {}
        if any(type(arg) is not int for arg in args):
            area, fn = self.obj.resolve_method(parent or self.ctx.raw[kind], key, self.owner, selected)
            scope = {**self.ctx.bindings[kind][area], **bindings}
            callbacks, args = self.bind_callbacks(fn, scope, labels, args)
        self.ctx.pending.append((kind, targets, self.owner, key, selected,
                                 parent, labels, bindings, callbacks))
        ret = "void" if dest is None else self.types[dest]
        self.code.append(["dispatch", dest, src, ret, targets, *args])

    def finish(self, reg):
        if any(layout.checks for layout in self.obj.layouts.values()):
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
            layout = self.obj.layouts[self.ctx.raw[self.types[src]]]
            changes = []
            for node in group:
                key = node.parts[0]
                self.obj.visible(*layout.fields[key], self.owner)
                changes.append([list(layout.fields).index(key), self.expr(node.get("expr"))])
            self.code.append(["replaceFields", target, src, *changes])
            self.finish(target)
            src = target

    def specialized_call(self, fn, site, labels, args):
        bindings = self.arguments_at(site)
        if (fn.get("typeParams") and not bindings) or "..." in labels:
            self.reject("unresolved generic call or spread")
        for t in bindings.values():
            if not self.allowed(self.ctx.normalize(t)):
                self.reject(f"type argument {t}")
        callbacks, values = self.bind_callbacks(fn, bindings, labels, args, partial=True)
        return self.ctx.function(fn, bindings, labels, callbacks), values

    def bind_callbacks(self, fn, bindings, labels, args, *, partial=False):
        params = inputs(fn)
        names = [p.parts[1] for p in params]
        given = self.vm.bind_args(fn.parts[1], names, list(zip(labels, args)))
        callbacks, values = {}, []
        for name, arg in given.items():
            typ = substitute(typename(params[names.index(name)].get("type")), bindings)
            if isinstance(typ, Signature):
                expected = [self.ctx.normalize(t) for t in typ.inputs]
                index, closed = self.callback(arg, expected)
                callbacks[name] = (index, tuple(self.types[r] for r in closed))
                values.extend(closed)
            elif type(arg) is int or (partial and arg is None):
                values.append(arg)
            else:
                self.reject("expected a value argument")
        return callbacks, values

    def free_names(self, plan):
        names = super().free_names(plan)
        if "this" in self.locals and self.kind in self.ctx.raw:
            layout = self.obj.layouts[self.ctx.raw[self.kind]]
            if any(n not in self.locals and (n in layout.fields or n in layout.methods) for n in names) or any(i.op == "super" for i in plan.code):
                names.add("this")
        return names

    def lambda_scope(self):
        child = ClassLower(self.ctx, self.owner, self.kind)
        child.generic = self.generic
        return child

    def enum_match(self, src, arms, dest):
        typ = self.types[src]
        remaining = {k for k in self.ctx.layouts if k.startswith(typ + "$")}
        exits = []
        for i, (case, names, guard, body) in enumerate(arms):
            last = i == len(arms) - 1
            if guard is not None or case == "_" and not last:
                self.reject("expected unguarded enumeration arms")
            saved = self.locals.copy()
            if case != "_":
                tag = typ + "$" + case
                if tag not in remaining:
                    self.reject("unknown or repeated variant")
                remaining.remove(tag)
                if not last:
                    cond = self.reg("bool")
                    self.code.append(["variantIs", cond, src, tag])
                    skip = ["if_false", None, cond]
                    self.code.append(skip)
                elif remaining:
                    self.reject("incomplete enumeration")
                for j, key in enumerate(names):
                    if key != "_":
                        val = self.reg(self.ctx.layouts[tag]["slots"][j])
                        self.code.append(["variantField", val, src, tag, j])
                        self.locals[key] = val
            reg = self.expr(body)
            self.locals = saved
            if dest is not None:
                move(self, dest, reg)
            if not last:
                exits.append(["jump", None])
                self.code.append(exits[-1])
                skip[1] = len(self.code)
        for exit_jump in exits:
            exit_jump[1] = len(self.code)

    def compose(self, left, right, sig):
        types = [self.normalize(t) for t in sig.inputs]
        first, a = self.callback(left, types)
        intermediate = (self.extra[first - len(self.ids)]["returns"] if first >= len(self.ids)
                        else self.normalize(typename(self.vm.functions[left].get("type"))))
        second, b = self.callback(right, [intermediate])
        out = self.normalize(sig.output)
        n = len(types)
        captures = a + b
        types.extend(self.types[r] for r in captures)
        k = len(types)
        code = [["call", k, first, *range(n + len(a))],
                ["call", k + 1, second, k, *range(n + len(a), k)], ["return", k + 1]]
        idx = len(self.ids) + len(self.extra)
        self.extra.append(dict(name=f"@compose{idx}", params=k, returns=out,
                               types=types + [intermediate, out], code=code))
        return ("bound", idx, captures)

    def partial_constructor(self, name, ctor, values):
        params = inputs(ctor or self.obj.decls[name])
        if self.obj.decls[name].get("typeParams") or len(params) != len(values):
            self.reject("partial constructor requires a complete, concrete signature")
        child = ClassLower(self.ctx, name, self.ctx.normalize(name))
        pairs = {}
        closed = []
        for hole in (True, False):
            for param, value in zip(params, values):
                if (value is None) == hole:
                    pairs[param.parts[1]] = child.reg(typename(param.get("type")))
                    if not hole:
                        closed.append(value)
        fields = {}
        child.initialize(name, ctor, list(pairs.items()), fields)
        dest = child.reg(name)
        child.code.append(["instance", dest, child.kind, *(fields[k] for k in self.obj.layouts[name].fields)])
        child.finish(dest)
        child.code.append(["return", dest])
        idx = len(self.ids) + len(self.extra)
        self.extra.append(dict(name=f"@constructor{idx}", params=len(values), returns=child.kind,
                               types=child.types, code=child.code))
        return ("bound", idx, closed)

    def partial(self, name, values):
        # Adapt a positional partial to the same ABI as a lifted lambda.
        params = inputs(self.vm.functions[name])
        if len(params) != len(values) or any(r is not None and type(r) is not int for r in values):
            self.reject("partial arguments")
        types = [self.ctx.normalize(typename(p.get("type"))) for p in params]
        ret = self.ctx.normalize(typename(self.vm.functions[name].get("type")))
        return self.lift_partial(self.function_id(name), types, ret, values)

    def lift_partial(self, target, params, ret, values):
        holes = [i for i, r in enumerate(values) if r is None]
        bound = [i for i, r in enumerate(values) if r is not None]
        order = holes + bound
        types = [params[i] for i in order]
        if ret == "void":
            self.reject("void partial")
        dest = len(types)
        code = [["call", dest, target, *(order.index(i) for i in range(dest))], ["return", dest]]
        index = len(self.ids) + len(self.extra)
        self.extra.append(dict(name=f"@partial{index}", params=dest, returns=ret,
                               types=types + [ret], code=code))
        return ("bound", index, [values[i] for i in bound])

    def top_call(self, fn, target, overload, data, args, plan, regs, dest):
        """Preserve evaluation order. The specialization maps labels to parameters."""
        values = list(target[2]) if overload else []
        labels = [None] * len(values)
        for r, label in zip(args[1:], data[1]):
            if r not in regs:
                self.reject("expected data for argument")
            if label != "...":
                values.append(regs[r])
                labels.append(label)
                continue
            seq = regs[r]
            length = getattr(plan.types[r], "length", None)
            if length is None or length > 128 or not ir_types.array(self.types[seq]):
                self.reject("spread requires a fixed array")
            for pos in range(length):
                index = self.constant(pos)
                value = self.reg(self.types[seq][6:-1])
                self.code.append(["index", value, seq, index])
                values.append(value)
                labels.append(None)
        idx = self.ctx.function(fn, self.arguments_at(data[0]), tuple(labels), {})
        self.code.append(["call", dest, idx, *values])

    def class_step(self, ins, plan, regs, callees):
        op, dst, data, args = ins.op, ins.dest, ins.data, ins.inputs
        def register(typ=None):
            if dst not in regs:
                t = plan.types[dst] if typ is None else typ
                regs[dst] = None if t == "void" else self.reg(t)
            return regs[dst]

        if op == "load" and data not in self.locals and data in self.vm.aliases:
            callees[dst] = ("distinct", data)
        elif op == "load" and data not in self.locals and data == "int":
            callees[dst] = ("extractInt",)
        elif op == "match" and self.types[regs[args[0]]] in self.ctx.layouts:
            self.enum_match(regs[args[0]], data, register())
        elif op in ("load", "global") and data not in self.locals and self.vm.tags.get(data) not in (None, "Option", "Result"):
            name = self.vm.tags[data]
            if self.vm.enums[name][data]:
                callees[dst] = ("variant", data)
            else:
                dest = register()
                self.code.append(["instance", dest, self.types[dest] + "$" + data])
        elif op == "binary" and data == ">>" and isinstance(plan.types[dst], Signature):
            callees[dst] = self.compose(*(callees.get(r) for r in args), plan.types[dst])
        elif op == "select":
            if args[0] in regs:
                regs[dst] = regs[args[0]]
            else:
                fn = self.vm.checked.selected[id(data)]
                index = self.ctx.function(fn, {}, (None,) * len(inputs(fn)), {})
                callees[dst] = ("bound", index, [])
        elif op == "operator":
            fn = self.vm.checked.operators[id(data[1])]
            lhs, rhs = (regs[r] for r in args)
            if isinstance(fn, str):
                self.dispatch(lhs, register(), [rhs], fn, self.obj.selected_methods.get(id(data[1])),
                              labels=(None,), site=data[1])
            else:
                index = self.ctx.function(fn, {}, (None, None), {})
                self.code.append(["call", register(), index, lhs, rhs])
        elif (op == "load" and data not in self.locals and data in self.vm.globals
              and data not in self.vm.tags):
            regs[dst] = self.constant(self.vm.globals[data])
        elif op == "load" and data not in self.locals and len(self.vm.groups.get(data, ())) > 1:
            callees[dst] = ("overload", data, [])
        elif op == "member" and len(self.vm.groups.get(data[0], ())) > 1 and args[0] in regs and (
                self.types[regs[args[0]]] not in self.ctx.raw or
                data[0] not in self.obj.layouts[self.ctx.raw[self.types[regs[args[0]]]]].methods):
            callees[dst] = ("overload", data[0], [regs[args[0]]])
        elif op == "hole":
            callees[dst] = None
        elif op == "load" and isinstance(self.locals.get(data), tuple):
            callees[dst] = self.locals[data]
        elif (op in ("global", "load") and data not in self.locals and data in self.vm.functions
              and needs_specialization(self.vm.functions[data])):
            callees[dst] = ("specialize", self.vm.functions[data])
        elif op == "constructor" and data[0] in self.obj.decls:
            callees[dst] = ("class", *data)
        elif op in ("construct", "construct_with"):
            target = callees.get(args[0])
            if not isinstance(target, tuple) or target[0] != "class":
                self.reject("constructor reference")
            _, name, ctor = target
            groups, labels = data
            if "..." in labels or any(r not in regs for r in args[1:]):
                self.reject("spread or partial constructor call")
            out = register()
            tag = self.types[out]
            if self.ctx.raw.get(tag) != name:
                self.reject("unresolved constructed type")
            fields = {}
            saved = self.kind, self.generic
            self.kind, self.generic = tag, {}
            self.initialize(name, ctor, [(k, regs[r]) for k, r in zip(labels, args[1:])], fields)
            self.kind, self.generic = saved
            order = self.obj.layouts[name].fields
            if fields.keys() != order.keys():
                self.reject("missing field initialization")
            self.code.append(["instance", out, tag, *(fields[k] for k in order)])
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
                    if (data not in self.available and data not in ("println", "Some", "None", "String")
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
            if src is None or self.types[src] not in self.ctx.raw:
                return False
            layout = self.obj.layouts[parent or self.ctx.raw[self.types[src]]]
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
            return self.class_call(ins, plan, regs, callees, register)
        else:
            return False
        return True

    def class_call(self, ins, plan, regs, callees, register):
        """Dispatch a resolved constructor, overload, method or function value."""
        dst, data, args = ins.dest, ins.data, ins.inputs
        target = callees.get(args[0])
        if isinstance(target, tuple) and target[0] in ("distinct", "extractInt"):
            if len(args) != 2 or args[1] not in regs:
                self.reject("expected one value for conversion")
            value = regs[args[1]]
            if target[0] == "extractInt":
                if self.types[value].startswith("@distinct::"):
                    self.code.append(["slot", register(), value, 0])
                else:
                    integer_cast(self, register(), value)
            else:
                alias = self.vm.aliases[target[1]]
                saved = self.locals
                self.locals = {"value": value}
                for condition in alias.all("condition"):
                    self.guard(condition.get("expr"), "ConstraintViolation")
                self.locals = saved
                self.code.append(["instance", register(), self.normalize(target[1]), value])
            return True
        if isinstance(target, tuple) and target[0] == "variant":
            case = target[1]
            names = self.vm.enums[self.vm.tags[case]][case]
            if "..." in data[1] or any(r not in regs for r in args[1:]):
                self.reject("variant argument")
            given = self.vm.bind_args(case, names, [(k, regs[r]) for k, r in zip(data[1], args[1:])])
            out = register()
            self.code.append(["instance", out, self.types[out] + "$" + case, *(given[n] for n in names)])
            return True
        if isinstance(target, tuple) and target[0] == "class":
            if any(data[1]):
                self.reject("named partial constructor")
            callees[dst] = self.partial_constructor(*target[1:], [regs.get(r, callees.get(r)) for r in args[1:]])
            return True
        overload = isinstance(target, tuple) and target[0] == "overload"
        if overload or (isinstance(target, str) and target in self.available and
                        (any(data[1]) or len(args) - 1 != len(inputs(self.vm.functions[target])))):
            fn = self.vm.checked.selected.get(id(data[0])) if overload else self.vm.functions[target]
            if fn is None:
                self.reject("unresolved overload")
            self.top_call(fn, target, overload, data, args, plan, regs, register())
            return True
        # A generic callback has its own inferred arguments, distinct from
        # those of the enclosing call, even when both use the name T.
        for pos, r in enumerate(args[1:]):
            ref = callees.get(r)
            if isinstance(ref, tuple) and ref[0] == "specialize":
                site = data[0]
                nodes = Builder.arguments(site.get("arguments") or site)
                bindings = self.arguments_at(nodes[pos].get("expr"))
                if not bindings:
                    self.reject("unresolved generic callback")
                labels = (None,) * len(inputs(ref[1]))
                index = self.ctx.function(ref[1], bindings, labels, {})
                callees[r] = ("bound", index, [])
        if isinstance(target, tuple) and target[0] == "specialize":
            values = [regs.get(r, callees.get(r)) for r in args[1:]]
            index, values = self.specialized_call(target[1], data[0], data[1], values)
            if None in values:
                # Callback captures already occupy slots in the specialized signature.
                fn = self.extra[index - len(self.ids)]
                if fn is None:
                    self.reject("recursive partial specialization")
                regs[dst] = self.lift_partial(index, fn["types"][:fn["params"]], fn["returns"], values)
            else:
                self.code.append(["call", register(), index, *values])
            return True
        if isinstance(target, tuple) and target[0] == "bound":
            if any(data[1]) or any(r not in regs for r in args[1:]):
                self.reject("callback arguments")
            ret = self.extra[target[1] - len(self.ids)]["returns"] if plan.types[dst] == "?" else None
            self.code.append(["call", register(ret), target[1], *(regs[r] for r in args[1:]), *target[2]])
            return True
        if isinstance(target, str) and target in self.available and any(
                r in callees and callees[r] is None for r in args[1:]):
            if any(data[1]):
                self.reject("named partial")
            regs[dst] = self.partial(target, [regs.get(r, callees.get(r)) for r in args[1:]])
            return True
        if not isinstance(target, tuple) or target[0] not in ("method", "builtin", "free"):
            return False
        values = [regs.get(r, callees.get(r)) for r in args[1:]]
        if "..." in data[1] or None in values:
            self.reject("spread or partial method call")
        if target[0] == "builtin":
            dest = register()
            kind = self.types[dest]
            if kind not in ("int", *ir_types.NUMBERS) or any(self.types[r].startswith("Array<") for r in values):
                self.reject("min/max requires numeric arguments")
            opcode = target[1] if kind == "int" else target[1][:3] + "Number"
            self.code.append([opcode, dest, *(convert(self, r, kind) for r in values)])
        else:
            labels = data[1]
            if target[0] == "free":
                if not values:
                    self.reject("method requires a receiver")
                src, key, selected, parent = values.pop(0), target[1], None, None
                labels = labels[1:]
            else:
                _, src, key, selected, parent = target
            selected = self.obj.selected_methods.get(id(data[0]), selected)
            self.dispatch(src, register(), values, key, selected, parent, labels, data[0])
        return True


def lower_classes(vm, ids, extra, available=None):
    context = Classes(vm, ids, extra, available)
    functions = []
    for name in ids:
        fn = vm.functions[name]
        if available is not None:
            vm.offset = fn.offset
        lower = ClassLower(context)
        lower.signature(fn)
        result = lower.lower(fn)
        naturals = [i for i, p in enumerate(inputs(fn)) if typename(p.get("type")) == "nat"]
        if naturals:
            result["naturals"] = naturals
        functions.append(result)
    context.resolve()
    return functions, context.layouts
