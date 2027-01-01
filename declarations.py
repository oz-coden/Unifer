"""Resolve transparent aliases and evaluate constants before runtime entry."""
import standard_values as std
from copy import deepcopy

from grammar.parser import Node
from diagnostics import Fault, Unsupported
from numeric import NUMERIC
import failure_types as failures
from diagnostics import StaticError
from type_model import typename


def expand_aliases(root, entry=None):
    aliases = {}
    reserved = NUMERIC | failures.TYPES | {"bool", "String", "Array", "Range", "Json", "Random", "Sequence", "Stream", *std.CONSTRUCTORS, "Map", "Set", "Task", "Running", "Self"}
    for decl in root.parts:
        item = decl.parts[-1]
        if item.kind in ("classDecl", "enumDecl"):
            reserved.add(item.parts[1])
        elif item.kind == "alias":
            if item.parts[0] == "distinct":
                if item.parts[2] in ("Map", "Set", "Range", "Json", "Random", "Sequence", "Stream", *std.CONSTRUCTORS):
                    raise StaticError(f"conflicting type alias {item.parts[2]}")
                reserved.add(item.parts[2])
                continue
            key = item.parts[1]
            if key in aliases:
                raise StaticError(f"duplicate type alias {key}")
            aliases[key] = item.get("type")
    if not aliases:
        return
    collision = reserved.intersection(aliases)
    if collision:
        raise StaticError(f"conflicting type alias {min(collision)}")

    def expand(node, path=(), scope=frozenset()):
        if params := node.get("typeParams"):
            scope = scope.union(params.parts[1:-1:2])
        if node.kind == "simpleType" and (named := node.get("namedType")):
            name = named.parts[0]
            if name in aliases and name not in scope:
                if name in path:
                    raise StaticError(f"cyclic type alias {name}")
                if named.all("typeArg"):
                    raise StaticError(f"alias {name} takes no type arguments")
                target = aliases[name]
                expand(target, path + (name,))
                if len(target.parts) == 1:
                    node.parts = deepcopy(target.get("simpleType").parts)
                else:
                    # Preserve the whole failure union when it appears as
                    # one alternative of a larger (possibly aliased) type.
                    typename(target)
                    node.parts = [deepcopy(target)]
                return
        for child in node.parts:
            if isinstance(child, Node):
                expand(child, path, scope)

    for name, target in aliases.items():
        expand(target, (name,))
        typ = typename(target)
        if typ is None or isinstance(typ, str) and typ not in reserved and not failures.valid(typ):
            raise StaticError(f"unsupported or unknown alias target for {name}")
    expand(root)
    if entry:
        expand(entry)


def prepare_constants(vm, root, entry=None):
    """Only earlier constants and enum cases are available as lexical values."""
    def evaluate(node, env):
        key = node.parts[node.parts.index("=") - 1]
        vm.offset = node.offset
        try:
            vm.bind(node, env)
        except (Fault, Unsupported, ArithmeticError, LookupError, ValueError, TypeError,
                RecursionError) as error:
            raise StaticError(f"cannot evaluate const {key}: {error}") from error
        vm.constants[id(node)] = env[key]

    def visit(node, env):
        if node.kind == "constant":
            evaluate(node, env)
            return
        if node.kind in ("block", "loopBody"):
            env = env.copy()
        if node.kind in ("function", "constructor", "lambda", "foreachStmt", "arm"):
            env = env.copy()
            if params := node.get("parameters"):
                for p in params.all("parameter"):
                    env.pop(p.parts[1], None)
            if node.kind == "lambda":
                for arg in node.all("lambdaArg"):
                    env.pop(arg.parts[-1], None)
                if node.parts[0] != "(":
                    env.pop(node.parts[0], None)
            if node.kind == "foreachStmt":
                env.pop(node.parts[3], None)
            if node.kind == "arm":
                for slot in node.get("pattern").all("pattern"):
                    if id(slot) not in vm.checked.failure_patterns:
                        env.pop(slot.parts[0], None)
        for child in node.parts:
            if isinstance(child, Node):
                visit(child, env)
        if node.kind in ("binding", "loopState"):
            if unpack := node.get("unpack"):
                for slot in unpack.all("slot"):
                    env.pop(slot.parts[0], None)
            else:
                env.pop(node.parts[node.parts.index("=") - 1], None)

    for decl in root.parts:
        if const := decl.get("constant"):
            evaluate(const, vm.globals)
    for decl in root.parts:
        if not decl.get("constant"):
            visit(decl, vm.globals.copy())
    if entry:
        visit(entry, vm.globals.copy())
