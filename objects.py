"""Class layouts, construction and immutable updates for the Unifer prototype."""
from dataclasses import dataclass
from types import MappingProxyType

from grammar.parser import Node
from diagnostics import Fault, Unsupported


@dataclass(frozen=True)
class Instance:
    kind: str
    fields: MappingProxyType


@dataclass(frozen=True)
class Super:
    instance: Instance
    parent: str


@dataclass(frozen=True)
class Method:
    receiver: Instance | Super
    key: str
    caller: str | None
    selected: Node | None = None


@dataclass
class Layout:
    parent: str | None
    fields: dict
    methods: dict
    checks: list


def access(node):
    return node.get("access").parts[0] if node.get("access") else "public"


class Objects:
    def __init__(self, machine):
        self.vm = machine
        self.decls = {}
        self.layouts = {}
        self.interfaces = set()
        self.abstract = set()
        self.parents = {}
        self.constructors = {}
        self.selected_ctors = {}
        self.delegations = {}
        self.creation_names = {}
        self.selected_methods = {}
        self.permitted = {}

    def clear_selections(self):
        self.selected_ctors.clear()
        self.selected_methods.clear()
        self.creation_names.clear()
        self.delegations.clear()

    def declare(self, decl):
        name = decl.parts[1]
        if name in self.decls:
            raise Unsupported(f"duplicate class {name}")
        head = set(decl.get("classHead").words())
        interface = "interface" in head
        if interface:
            self.interfaces.add(name)
            if decl.get("primary") or decl.get("namedType") or decl.get("interfaces"):
                raise Unsupported("interfaces cannot have constructors or base types")
        if interface or "abstract" in head:
            self.abstract.add(name)
        permits = decl.get("permits")
        if "sealed" in head:
            if not permits:
                raise Unsupported("sealed requires permits")
            children = permits.parts[1::2]
            if len(set(children)) != len(children):
                raise Unsupported("duplicate permitted type")
            self.permitted[name] = set(children)
        elif permits:
            raise Unsupported("permits requires sealed")
        for member in decl.all("member"):
            if proto := member.get("prototype"):
                proto.kind = "function"
            fn = member.get("function")
            if interface and (not fn or access(member) != "public"):
                raise Unsupported("interfaces contain public methods only")
            if fn:
                empty = self.is_abstract(fn)
                if not interface and empty != ("abstract" in member.parts):
                    raise Unsupported("abstract methods must omit the body")
                if empty and (name not in self.abstract or access(member) == "private"):
                    raise Unsupported(f"invalid abstract method {name}.{fn.parts[1]}")
                if "abstract" in member.parts and not empty:
                    raise Unsupported("abstract method has a body")
        self.decls[name] = decl

    @staticmethod
    def is_abstract(fn):
        return not (fn.get("block") or fn.get("expr"))

    def lineage(self, owner, fn, seen=None):
        if seen is None:
            seen = set()
        if id(fn) in seen:
            return
        seen.add(id(fn))
        yield owner, fn
        for base, parent in self.parents.get(id(fn), ()):
            yield from self.lineage(base, parent, seen)

    def check_permits(self, interactive):
        for base, allowed in self.permitted.items():
            for child in allowed:
                decl = self.decls.get(child)
                if decl is None:
                    if interactive:
                        continue  # A later REPL entry may declare this child.
                    raise Unsupported(f"unknown permitted type {child}")
                if base not in [t.parts[0] for t in self.bases(decl)]:
                    raise Unsupported(f"{child} does not directly inherit {base}")

    @staticmethod
    def bases(decl):
        if parent := decl.get("namedType"):
            yield parent
        if interfaces := decl.get("interfaces"):
            yield from interfaces.all("namedType")

    def layout(self, name, path=()):
        if name in self.layouts:
            return self.layouts[name]
        if name in path or name not in self.decls:
            raise Unsupported(f"cyclic or unknown base class {name}")
        decl = self.decls[name]
        parent = decl.get("namedType")
        base = parent.parts[0] if parent else None
        if base in self.interfaces:
            raise Unsupported(f"use implements for interface {base}")
        for target in self.bases(decl):
            key = target.parts[0]
            if key in self.permitted and name not in self.permitted[key]:
                raise Unsupported(f"{name} is not permitted by sealed {key}")
        inherited = self.layout(base, path + (name,)) if base else Layout(None, {}, {}, [])
        fields = inherited.fields.copy()
        from overloads import shape
        from type_model import substitute, typename
        checks = inherited.checks.copy()
        candidates = {}

        def inherit(ref, layout):
            # Project inherited signatures into the type variables of this class.
            tp = self.decls[ref.parts[0]].get("typeParams")
            mapping = dict(zip(tp.parts[1:-1:2], (typename(t.get("type"))
                               for t in ref.all("typeArg")))) if tp else {}
            for key, group in layout.methods.items():
                if key in fields:
                    raise Unsupported(f"field conflicts with interface method {key}")
                for types, method in group.items():
                    slot = key, tuple(substitute(t, mapping) for t in types)
                    candidates.setdefault(slot, []).append(method)

        if parent:
            inherit(parent, inherited)
        implemented = set()
        ancestor = base
        while ancestor:
            refs = self.decls[ancestor].get("interfaces")
            if refs:
                implemented.update(ref.parts[0] for ref in refs.all("namedType"))
            ancestor = self.layouts[ancestor].parent
        if interfaces := decl.get("interfaces"):
            for ref in interfaces.all("namedType"):
                interface = ref.parts[0]
                if interface not in self.interfaces or interface in implemented:
                    raise Unsupported(f"unknown or duplicate interface {interface}")
                implemented.add(interface)
                inherit(ref, self.layout(interface, path + (name,)))

        methods = {}
        for (key, types), options in candidates.items():
            methods.setdefault(key, {})[types] = options[0]

        def add_field(key, node):
            if key in fields or key in methods:
                raise Unsupported(f"duplicate field {key}")
            fields[key] = (name, access(node))

        primary = decl.get("primary")
        if primary:
            for param in primary.all("fieldParam"):
                if param.get("access"):
                    add_field(param.get("parameter").parts[1], param)
        constructors = {shape(decl): decl} if primary else {}
        for member in decl.all("member"):
            self.vm.offset = member.offset
            if field := member.get("field"):
                add_field(field.parts[1], member)
                checks.extend((name, c) for c in field.all("condition"))
            elif member.get("condition"):
                checks.append((name, member.get("condition")))
            elif fn := member.get("function"):
                key = fn.parts[1]
                group = methods.setdefault(key, {})
                types = shape(fn)
                if key in fields or (types in group and group[types][0] == name):
                    raise Unsupported(f"duplicate method {key}")
                previous = candidates.get((key, types), [])
                if "override" in member.parts and not previous:
                    raise Unsupported(f"incorrect override parameters for {key}")
                if previous:
                    if "override" not in member.parts and any(not self.is_abstract(f) for _, _, f in previous):
                        raise Unsupported(f"override required for {key}")
                    for _, visibility, _ in previous:
                        if visibility == "private" or access(member) != visibility:
                            raise Unsupported(f"incompatible access for {key}")
                    if any("return" not in c.words() for c in fn.get("contracts").all("contract")):
                        raise Unsupported(f"override cannot add preconditions: {key}")
                    self.parents[id(fn)] = [(owner, f) for owner, _, f in previous]
                group[types] = (name, access(member), fn)
            elif ctor := member.get("constructor"):
                if ctor.parts[0] != name or access(member) != "public":
                    raise Unsupported(f"unsupported constructor for {name}")
                types = shape(ctor)
                if types in constructors:
                    raise Unsupported(f"duplicate constructor for {name}")
                constructors[types] = ctor
            else:
                raise Unsupported("class member")
        self.constructors[name] = list(constructors.values())
        for key, group in methods.items():
            for types, (owner, _, fn) in group.items():
                if owner != name and len(candidates.get((key, types), ())) > 1:
                    raise Unsupported(f"explicit override required for conflicting method {key}")
                if name not in self.abstract and self.is_abstract(fn):
                    raise Unsupported(f"{name} must implement {key}")
        self.layouts[name] = Layout(base, fields, methods, checks)
        return self.layouts[name]

    def visible(self, owner, visibility, caller):
        if visibility == "private" and caller != owner:
            raise Unsupported(f"private member of {owner}")
        if visibility == "protected":
            while caller and caller != owner:
                caller = self.layouts[caller].parent
            if not caller:
                raise Unsupported(f"protected member of {owner}")

    def environment(self, obj, owner):
        return {**self.vm.globals, "this": obj, "@owner": owner}

    def member(self, obj, key, caller, site=None):
        start = obj.parent if isinstance(obj, Super) else obj.kind
        instance = obj.instance if isinstance(obj, Super) else obj
        table = self.layouts[start]
        if key in table.fields:
            self.visible(*table.fields[key], caller)
            return instance.fields[key]
        if key not in table.methods:
            raise Unsupported(f"unknown member {start}.{key}")
        return Method(obj, key, caller, self.selected_methods.get(id(site)))

    def resolve_method(self, start, key, caller, selected=None):
        group = self.layouts[start].methods[key].values()
        if selected is None and len(group) != 1:
            raise Unsupported(f"ambiguous method {start}.{key}")
        for owner, visibility, fn in group:
            chain = list(self.lineage(owner, fn))
            if selected is None or any(f is selected for _, f in chain):
                self.visible(chain[-1][0], visibility, caller)
                return owner, fn
        raise Unsupported(f"missing implementation for {start}.{key}")

    def finish(self, name, fields):
        layout = self.layouts[name]
        if fields.keys() != layout.fields.keys():
            raise Unsupported(f"uninitialized fields of {name}: {sorted(layout.fields.keys() - fields.keys())}")
        obj = Instance(name, MappingProxyType(fields))
        for owner, rule in layout.checks:
            value = self.vm.expr(rule.get("expr"), self.environment(obj, owner))
            if type(value) is not bool:
                raise Unsupported("expected bool in invariant")
            if not value:
                self.vm.offset = rule.offset
                raise Fault("InvariantViolation")
        return obj

    def construct(self, name, args, ctor=None, *, updates=(), env=None, transfer=None):
        if name not in self.decls:
            raise Unsupported(f"unknown class {name}")
        if name in self.abstract:
            raise Unsupported(f"cannot instantiate abstract type {name}")
        fields = {}
        self.initialize(name, args, fields, ctor)
        if (updates or transfer) and not self.layouts[name].checks:
            # Initialization must succeed before any update expression runs.
            if fields.keys() == self.layouts[name].fields.keys():
                return self._update_owned(name, fields, updates, env, transfer)
        obj = self.finish(name, fields)
        return self.update_chain(obj, updates, env) if updates else obj

    def initialize(self, name, args, fields, ctor):
        decl = self.decls[name]
        members = decl.all("member")
        if self.constructors[name] and ctor is None:
            raise Unsupported(f"unresolved constructor for {name}")
        from overloads import inputs
        if ctor is decl:
            ctor = None
        primary = decl.get("primary")
        params = primary.all("fieldParam") if primary else []
        parameters = inputs(ctor or decl)
        env = self.vm.parameters(name, parameters, args, self.vm.globals.copy())
        if ctor:
            rules = ctor.get("contracts").all("contract")
            if any("return" in c.words() for c in rules):
                raise Unsupported("constructor postcondition")
            self.vm.contracts(rules, env, False)
            if call := self.delegations.get(id(ctor)):
                forwarded = self.vm.arguments(call.get("arguments"), env)
                self.initialize(name, forwarded, fields, self.selected_ctors[id(call)])
                return
        parent = self.layouts[name].parent
        if parent:
            base_args = self.vm.arguments(decl.get("arguments"), env) if decl.get("arguments") else []
            self.initialize(parent, base_args, fields, self.selected_ctors.get(id(decl)))
        for p in params:
            if p.get("access"):
                key = p.get("parameter").parts[1]
                fields[key] = env[key]

        def assign(key, expression):
            if key in fields or self.layouts[name].fields.get(key, (None,))[0] != name:
                raise Unsupported(f"invalid initialization of {key}")
            fields[key] = self.vm.expr(expression, {**fields, **env})

        for m in members:
            field = m.get("field")
            if field and field.get("expr"):
                assign(field.parts[1], field.get("expr"))
        if ctor:
            for stmt in ctor.get("block").all("statement"):
                if stmt.parts[0] != "this":
                    raise Unsupported("constructor requires this.field assignments")
                assign(stmt.parts[2], stmt.get("expr"))

    def _changes(self, kind, updates, env):
        changes = {}
        fields = self.layouts[kind].fields
        for update in updates:
            key = update.parts[0]
            if key not in fields or key in changes:
                raise Unsupported(f"unknown or duplicate update {key}")
            self.visible(*fields[key], env.get("@owner"))
            changes[key] = self.vm.expr(update.get("expr"), env)
        return changes

    def update(self, instance, updates, env):
        if not isinstance(instance, Instance):
            raise Unsupported("with requires an instance")
        changes = self._changes(instance.kind, updates, env)
        return self.finish(instance.kind, {**instance.fields, **changes})

    def _update_owned(self, kind, fields, groups, env, transfer=None, owner=None):
        # Only freshly allocated or exclusively transferred fields reach this path.
        for updates in groups:
            fields.update(self._changes(kind, updates, env))
        value = owner if owner is not None else self.finish(kind, fields)
        if transfer:
            transfer.outgoing = (value, fields)
        return value

    def update_chain(self, instance, groups, env, *, transfer=None):
        if isinstance(instance, Instance) and not self.layouts[instance.kind].checks:
            if transfer and transfer.incoming and transfer.incoming[0] is instance:
                return self._update_owned(instance.kind, transfer.incoming[1], groups, env, transfer, instance)
            return self._update_owned(instance.kind, dict(instance.fields), groups, env, transfer)
        # Dynamic subclasses can introduce invariants. Check every intermediate value.
        for updates in groups:
            instance = self.update(instance, updates, env)
        return instance
