"""Class layouts, construction and immutable updates for the Unifer prototype."""
from dataclasses import dataclass
from types import MappingProxyType

from grammar.parser import Node


class Fault(Exception):
    """A failure catchable by Unifer try."""


class Unsupported(Exception):
    pass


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
    receiver: Instance
    owner: str
    function: Node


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

    def declare(self, decl):
        name = decl.parts[1]
        if name in self.decls:
            raise Unsupported(f"duplicate class {name}")
        self.decls[name] = decl

    def layout(self, name, path=()):
        if name in self.layouts:
            return self.layouts[name]
        if name in path or name not in self.decls:
            raise Unsupported(f"cyclic or unknown base class {name}")
        decl = self.decls[name]
        parent = decl.get("namedType")
        base = parent.parts[0] if parent else None
        if base and (decl.get("typeParams") or parent.all("typeArg") or
                     (base in self.decls and self.decls[base].get("typeParams"))):
            raise Unsupported("generic class inheritance")
        inherited = self.layout(base, path + (name,)) if base else Layout(None, {}, {}, [])
        fields = inherited.fields.copy()
        methods = inherited.methods.copy()
        checks = inherited.checks.copy()

        def add_field(key, node):
            if key in fields or key in methods:
                raise Unsupported(f"duplicate field {key}")
            fields[key] = (name, access(node))

        primary = decl.get("primary")
        if primary:
            for param in primary.all("fieldParam"):
                if param.get("access"):
                    add_field(param.get("parameter").parts[1], param)
        constructors = 0
        for member in decl.all("member"):
            self.vm.offset = member.offset
            if field := member.get("field"):
                add_field(field.parts[1], member)
                checks.extend((name, c) for c in field.all("condition"))
            elif member.get("condition"):
                checks.append((name, member.get("condition")))
            elif fn := member.get("function"):
                key = fn.parts[1]
                if key in fields or (key in methods and methods[key][0] == name):
                    raise Unsupported(f"duplicate method {key}")
                if ("override" in member.parts) != (key in methods):
                    raise Unsupported(f"incorrect override {key}")
                if key in methods:
                    _, visibility, previous = methods[key]
                    if visibility == "private" or access(member) != visibility:
                        raise Unsupported(f"incompatible access for {key}")
                    if list(fn.get("parameters").words()) != list(previous.get("parameters").words()):
                        raise Unsupported(f"incompatible parameters for {key}")
                    if any("return" not in c.words() for c in fn.get("contracts").all("contract")):
                        raise Unsupported(f"override cannot add preconditions: {key}")
                methods[key] = (name, access(member), fn)
            elif ctor := member.get("constructor"):
                constructors += 1
                if primary or constructors > 1 or ctor.parts[0] != name or access(member) != "public":
                    raise Unsupported(f"unsupported constructor for {name}")
            else:
                raise Unsupported("class member")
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

    def member(self, obj, key, caller):
        start = obj.parent if isinstance(obj, Super) else obj.kind
        instance = obj.instance if isinstance(obj, Super) else obj
        table = self.layouts[start]
        if key in table.fields:
            self.visible(*table.fields[key], caller)
            return instance.fields[key]
        if key not in table.methods:
            raise Unsupported(f"unknown member {start}.{key}")
        owner, fn = self.resolve_method(start, key, caller)
        return Method(instance, owner, fn)

    def resolve_method(self, start, key, caller):
        owner, visibility, fn = self.layouts[start].methods[key]
        # Access belongs to the original declaration, dispatch to the concrete receiver.
        origin = owner
        while base := self.layouts[origin].parent:
            if key not in self.layouts[base].methods:
                break
            origin = self.layouts[base].methods[key][0]
        self.visible(origin, visibility, caller)
        return owner, fn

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

    def construct(self, name, args):
        if name not in self.decls:
            raise Unsupported(f"unknown class {name}")
        fields = {}
        self.initialize(name, args, fields)
        return self.finish(name, fields)

    def initialize(self, name, args, fields):
        decl = self.decls[name]
        members = decl.all("member")
        ctor = next((m.get("constructor") for m in members if m.get("constructor")), None)
        primary = decl.get("primary")
        params = primary.all("fieldParam") if primary else []
        parameters = ([p.get("parameter") for p in params] if not ctor
                      else ctor.get("parameters").all("parameter"))
        env = self.vm.parameters(name, parameters, args, self.vm.globals.copy())
        if ctor:
            rules = ctor.get("contracts").all("contract")
            if any("return" in c.words() for c in rules):
                raise Unsupported("constructor postcondition")
            self.vm.contracts(rules, env, False)
        parent = self.layouts[name].parent
        if parent:
            base_args = self.vm.arguments(decl.get("arguments"), env) if decl.get("arguments") else []
            self.initialize(parent, base_args, fields)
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

    def update(self, instance, updates, env):
        if not isinstance(instance, Instance):
            raise Unsupported("with requires an instance")
        changes = {}
        for update in updates:
            key = update.parts[0]
            fields = self.layouts[instance.kind].fields
            if key not in fields or key in changes:
                raise Unsupported(f"unknown or duplicate update {key}")
            self.visible(*fields[key], env.get("@owner"))
            changes[key] = self.vm.expr(update.get("expr"), env)
        return self.finish(instance.kind, {**instance.fields, **changes})
