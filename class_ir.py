"""Lower checked classes to numbered slots and closed dispatch tables."""
from ir import Builder
from objects import Unsupported
from overloads import inputs
from scalar_ir import Lower
from typecheck import Nominal, Signature, base, typename, substitute
import web_ops


class Classes:
    def __init__(self, vm, ids, extra):
        self.vm, self.ids, self.extra = vm, ids, extra
        self.methods = {}
        self.objects = vm.objects
        self.pending = []
        self.raw = {}
        self.bindings = {}
        self.layouts = {}
        self.instances = {}
        for name, decl in self.objects.decls.items():
            if not decl.get("typeParams"):
                self.normalize(name)

    web = True

    def valid(self, typ):
        return isinstance(typ, str) and (typ in self.layouts or web_ops.class_container(typ, self.layouts) or web_ops.valid(typ))

    def normalize(self, typ):
        name = base(typ)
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
        self.allowed = context.valid
        self.generic = {}
        self.obj = context.objects
        self.initializing = set()

    def concrete(self, typ):
        scope = self.ctx.bindings[self.kind][self.owner] if self.kind else {}
        return substitute(typ, {**scope, **self.generic})

    def normalize(self, typ):
        return self.kind if typ == "Self" and self.kind else self.ctx.normalize(self.concrete(typ))

    def arguments_at(self, site):
        return {k: self.concrete(t) for k, t in self.vm.type_arguments.get(id(site), {}).items()}

    def signature(self, fn, labels=None, callbacks=None):
        self.name = fn.parts[1]
        self.returns = self.normalize(typename(fn.get("type")))
        if (fn.get("typeParams") and not self.generic) or not (self.returns == "void" or self.allowed(self.returns)):
            self.reject("unsupported method or function signature")
        params = inputs(fn)
        names = [p.parts[1] for p in params]
        if labels is None:
            if any(p.get("expr") for p in params):
                self.reject("default argument on an exported function")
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

    def generic_call(self, fn, site, labels, args):
        bindings = self.arguments_at(site)
        if not bindings or "..." in labels:
            self.reject("unresolved generic call or spread")
        for t in bindings.values():
            if not self.allowed(self.ctx.normalize(t)):
                self.reject(f"type argument {t}")
        callbacks, values = self.bind_callbacks(fn, bindings, labels, args)
        return self.ctx.function(fn, bindings, labels, callbacks), values

    def bind_callbacks(self, fn, bindings, labels, args):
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
            elif type(arg) is int:
                values.append(arg)
            else:
                self.reject("expected a value argument")
        return callbacks, values

    def lambda_scope(self):
        child = ClassLower(self.ctx, self.owner, self.kind)
        child.generic = self.generic
        return child

    def callback(self, value, expected):
        if isinstance(value, tuple) and value[0] == "bound":
            return value[1], value[2]
        return super().callback(value, expected)

    def partial(self, name, values):
        # Adapt a positional partial to the same ABI as a lifted lambda.
        params = inputs(self.vm.functions[name])
        if len(params) != len(values) or any(r is not None and type(r) is not int for r in values):
            self.reject("partial arguments")
        holes = [i for i, r in enumerate(values) if r is None]
        bound = [i for i, r in enumerate(values) if r is not None]
        order = holes + bound
        types = [self.ctx.normalize(typename(params[i].get("type"))) for i in order]
        ret = self.ctx.normalize(typename(self.vm.functions[name].get("type")))
        if ret == "void":
            self.reject("void partial")
        dest = len(types)
        code = [["call", dest, self.ids[name], *(order.index(i) for i in range(dest))], ["return", dest]]
        index = len(self.ids) + len(self.extra)
        self.extra.append(dict(name=f"@partial{index}", params=dest, returns=ret,
                               types=types + [ret], code=code))
        return ("bound", index, [values[i] for i in bound])

    def class_step(self, ins, plan, regs, callees):
        op, dst, data, args = ins.op, ins.dest, ins.data, ins.inputs
        def register(typ=None):
            if dst not in regs:
                t = plan.types[dst] if typ is None else typ
                regs[dst] = None if t == "void" else self.reg(t)
            return regs[dst]

        if op == "hole":
            callees[dst] = None
        elif op == "load" and isinstance(self.locals.get(data), tuple):
            callees[dst] = self.locals[data]
        elif (op in ("global", "load") and data not in self.locals and data in self.vm.functions
              and self.vm.functions[data].get("typeParams")):
            callees[dst] = ("generic", self.vm.functions[data])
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
            target = callees.get(args[0])
            # A generic callback has its own inferred arguments, distinct from
            # those of the enclosing call, even when both use the name T.
            for pos, r in enumerate(args[1:]):
                ref = callees.get(r)
                if isinstance(ref, tuple) and ref[0] == "generic":
                    site = data[0]
                    nodes = Builder.arguments(site.get("arguments") or site)
                    bindings = self.arguments_at(nodes[pos].get("expr"))
                    if not bindings:
                        self.reject("unresolved generic callback")
                    labels = (None,) * len(inputs(ref[1]))
                    index = self.ctx.function(ref[1], bindings, labels, {})
                    callees[r] = ("bound", index, [])
            if isinstance(target, tuple) and target[0] == "generic":
                values = [regs.get(r, callees.get(r)) for r in args[1:]]
                index, values = self.generic_call(target[1], data[0], data[1], values)
                self.code.append(["call", register(), index, *values])
                return True
            if isinstance(target, tuple) and target[0] == "bound":
                if any(data[1]) or any(r not in regs for r in args[1:]):
                    self.reject("callback arguments")
                self.code.append(["call", register(), target[1], *(regs[r] for r in args[1:]), *target[2]])
                return True
            if isinstance(target, str) and target in self.ids and any(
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
                self.code.append([target[1], register(), *values])
            else:
                labels = data[1]
                if target[0] == "free":
                    src, key, selected, parent = values.pop(0), target[1], None, None
                    labels = labels[1:]
                else:
                    _, src, key, selected, parent = target
                selected = self.obj.selected_methods.get(id(data[0]), selected)
                self.dispatch(src, register(), values, key, selected, parent, labels, data[0])
        else:
            return False
        return True


def lower_classes(vm, ids, extra):
    context = Classes(vm, ids, extra)
    functions = []
    for name in ids:
        fn = vm.functions[name]
        lower = ClassLower(context)
        lower.signature(fn)
        functions.append(lower.lower(fn))
    context.resolve()
    return functions, context.layouts
