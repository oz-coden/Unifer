"""Unifer type descriptors and pure operations over signatures and type syntax."""
from dataclasses import dataclass, field

from diagnostics import StaticError
import failure_types as failures
from grammar.parser import Node


@dataclass(frozen=True, eq=False)
class PendingNew:
    """An argument whose constructor target depends on the enclosing call."""
    node: Node
    args: list
    probes: dict = field(default_factory=dict)

    def __str__(self):
        return "new(...)"


@dataclass(frozen=True)
class Candidates:
    name: str
    fixed: tuple = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class Product:
    fields: tuple
    labels: tuple = ()

    def __str__(self):
        parts = [str(t) if t is not None else "?" for t in self.fields]
        for i, label in enumerate(self.labels):
            if label:
                parts[i] += " " + label
        return "(" + ", ".join(parts) + ")"


@dataclass(frozen=True)
class Nominal:
    name: str
    args: tuple

    def __str__(self):
        return self.name + "<" + ", ".join("?" if x is None else str(x) for x in self.args) + ">"


def base(typ):
    return typ.name if isinstance(typ, Nominal) else typ


@dataclass(frozen=True)
class Applied:
    name: str
    item: object
    length: int | None = None

    def __str__(self):
        if self.name == "range":
            return "Range"
        name = "Array" if self.name == "array" else self.name
        size = "" if self.length is None else f", {self.length}"
        return f"{name}<{self.item if self.item is not None else '?'}{size}>"


@dataclass(frozen=True)
class Signature:
    inputs: tuple
    output: object
    def __str__(self):
        return "(" + ", ".join(map(str, self.inputs)) + ") -> " + str(self.output)

    # Keep call provenance separate from structural function type identity.
    target: object = field(default=None, compare=False, repr=False)
    alternatives: tuple = field(default=(), compare=False, repr=False)

    def targets(self):
        return (self.target,) if self.target else self.alternatives


def substitute(typ, bindings):
    if isinstance(typ, Nominal):
        return Nominal(typ.name, tuple(substitute(t, bindings) for t in typ.args))
    if isinstance(typ, Applied):
        return Applied(typ.name, substitute(typ.item, bindings), typ.length)
    if isinstance(typ, Product):
        return Product(tuple(substitute(t, bindings) for t in typ.fields), typ.labels)
    if isinstance(typ, Signature):
        return Signature(tuple(substitute(t, bindings) for t in typ.inputs),
                         substitute(typ.output, bindings), typ.target, typ.alternatives)
    return bindings.get(typ, typ)


def has_callback(typ):
    if isinstance(typ, Signature):
        return True
    if isinstance(typ, Applied):
        return has_callback(typ.item)
    if isinstance(typ, Product):
        return any(map(has_callback, typ.fields))
    if isinstance(typ, Nominal):
        return any(map(has_callback, typ.args))
    return False


def refine_evidence(left, right):
    """Fill holes such as Option<?> and forget unequal inferred array lengths.
    The later require() pass checks all original arguments against this type.
    """
    if left is None:
        return right
    if failures.is_failure(left) and failures.is_failure(right):
        return failures.union(left, right)
    if isinstance(left, Nominal) and isinstance(right, Nominal) and left.name == right.name:
        return Nominal(left.name, tuple(map(refine_evidence, left.args, right.args)))
    if isinstance(left, Applied) and isinstance(right, Applied) and left.name == right.name:
        return Applied(left.name, refine_evidence(left.item, right.item),
                       left.length if left.length == right.length else None)
    if isinstance(left, Product) and isinstance(right, Product) and len(left.fields) == len(right.fields):
        labels = left.labels if any(left.labels) else right.labels
        return Product(tuple(map(refine_evidence, left.fields, right.fields)), labels)
    return left


def callable_origins(declared, actual, *, merge=False):
    """Keep the declared type. Copy origins on binding, union them on updates."""
    def nested(d, a):
        return callable_origins(d, a, merge=merge)

    if isinstance(declared, Signature) and isinstance(actual, Signature):
        if not merge or (declared.target is not None and declared.target is actual.target):
            return Signature(declared.inputs, declared.output, actual.target, actual.alternatives)
        # An unknown arm must not disappear behind a statically known callback.
        choices = ()
        if declared.targets() and actual.targets():
            choices = tuple({id(fn): fn for fn in declared.targets() + actual.targets()}.values())
        return Signature(declared.inputs, declared.output, alternatives=choices)
    if isinstance(declared, Applied) and isinstance(actual, Applied) and declared.name == actual.name:
        length = declared.length if merge else actual.length
        return Applied(declared.name, nested(declared.item, actual.item), length)
    if isinstance(declared, Product) and isinstance(actual, Product):
        if len(declared.fields) == len(actual.fields):
            return Product(tuple(map(nested, declared.fields, actual.fields)), declared.labels)
    if isinstance(declared, Nominal) and isinstance(actual, Nominal) and declared.name == actual.name:
        return Nominal(declared.name, tuple(map(nested, declared.args, actual.args)))
    return declared


def signature(fn):
    params = fn.get("parameters").all("parameter")
    return Signature(tuple(typename(p.get("type")) for p in params), typename(fn.get("type")), fn)


def unwrap(node):
    while len(node.parts) == 1 and isinstance(node.parts[0], Node):
        node = node.parts[0]
    return node


def typename(node):
    if not node:
        return "void"
    typ = unwrap(node)
    if typ.kind == "type" and len(typ.parts) > 1:
        alternatives = [typename(part) for part in typ.parts[::2]]
        if not all(failures.is_failure(t) for t in alternatives):
            raise StaticError("union types require failure types")
        return failures.union(*alternatives)
    if typ.kind == "simpleType" and typ.parts[0] == "typeOf":
        raise StaticError("typeOf requires a binding declaration")
    if typ.kind == "namedType" and typ.parts[0] == "Range":
        if typ.all("typeArg"):
            raise StaticError("Range takes no type arguments")
        return Applied("range", "int")
    if typ.kind == "namedType" and typ.parts[0] in ("Task", "Running", "Sequence", "Stream"):
        args = typ.all("typeArg")
        if len(args) != 1 or not args[0].get("type"):
            raise StaticError(f"{typ.parts[0]} requires one type argument")
        return Applied(typ.parts[0], typename(args[0].get("type")))
    if typ.kind == "namedType" and typ.parts[0] == "Array" and typ.all("typeArg"):
        args = typ.all("typeArg")
        if (not args[0].get("type") or len(args) > 2 or
                (len(args) == 2 and args[1].get("type"))):
            raise StaticError("expected Array<T> or Array<T, N>")
        return Applied("array", typename(args[0].get("type")),
                       int(args[1].parts[0]) if len(args) == 2 else None)
    if typ.kind == "namedType" and typ.all("typeArg"):
        return Nominal(typ.parts[0], tuple(typename(t.get("type")) for t in typ.all("typeArg")))
    if typ.kind == "functionType":
        return Signature(tuple(typename(t) for t in typ.all("type")), typename(typ.parts[-1]))
    if typ.kind == "tupleType":
        items = typ.all("element")
        labels = tuple(x.parts[1] if len(x.parts) > 1 else None for x in items)
        names = [label for label in labels if label is not None]
        if len(names) != len(set(names)):
            raise StaticError("duplicate tuple label")
        return Product(tuple(typename(x.get("type")) for x in items), labels if names else ())
    if len(typ.parts) == 1 and typ.kind in ("simpleType", "namedType"):
        return typ.parts[0]
    return None


def collection_type(name, args, explicit):
    if not explicit and len(args) == 1:
        seq = args[0][1][1]
        if isinstance(seq, Applied) and seq.name == "array":
            if name == "Set":
                explicit = (seq.item,)
            elif isinstance(seq.item, Product):
                explicit = seq.item.fields
    if len(explicit) != (1 if name == "Set" else 2) or None in explicit:
        return None
    return Nominal(name, explicit)


def opt(item):
    return Nominal("Option", (item,))
