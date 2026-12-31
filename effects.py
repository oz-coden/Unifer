"""Finite-set effect inference over the type checker's resolved calls."""
import standard_values as std
from fractions import Fraction
from numeric import literal
from valueops import FILES
from library_ops import CONSOLE
import npm_bridge

from grammar.parser import Node
from intrinsics import MATH_CALLS
from type_model import unwrap, Signature, typename
from overloads import inputs as parameters, label as overload_label

PARENT = {
    child: parent
    for parent, children in {
        "Effect": "Failure SideEffect",
        "Failure": "MathError SystemError ContractError FormatError IndexOutOfBounds",
        "MathError": "DivisionByZero Overflow DomainError",
        "SystemError": "FileNotFound PermissionDenied NetworkError",
        "ContractError": "AssertionError InvariantViolation ConstraintViolation PreconditionViolation PostconditionViolation",
        "SideEffect": "IO Network Random Clock Npm",
        "IO": "FileRead FileWrite Console",
    }.items() for child in children.split()
}


def covered(effect, limits):
    while effect not in limits:
        if effect not in PARENT:
            return False
        effect = PARENT[effect]
    return True


def bare(expr):
    node = unwrap(expr)
    while node.kind == "group" and len(node.parts) == 3:
        node = unwrap(node.parts[1])
    return tuple(node.words())


def nonzero_fact(test):
    words = bare(test)
    if len(words) == 3 and words[1] in ("!=", ">", "<"):
        a, _, b = words
        if b == "0" and a.isidentifier():
            return a
        if a == "0" and b.isidentifier():
            return b
    return None


def known_nonzero(expr, facts):
    words = bare(expr)
    if len(words) == 1 and words[0] in facts:
        return True
    if len(words) == 2 and words[0] in ("+", "-"):
        words = words[1:]
    if len(words) == 1 and words[0][0].isdigit():
        try:
            if words[0].endswith(("f32", "f64")):
                # A positive source literal may round to zero at a fixed width.
                return literal(words[0], None) != 0
            return Fraction(words[0].rstrip("rf")) != 0
        except ValueError:
            return False
    return False


def contracts_of(fn):
    if fn.kind == "classDecl":
        return []
    return fn.get("contracts").all("contract") if fn else []


def bounds(fn):
    if not fn or fn.kind == "classDecl":
        return None
    contracts = fn.get("contracts")
    if "{" not in contracts.parts:
        return None
    return {"".join(e.words()) for e in contracts.all("effect")}


class Effects:
    def __init__(self, checker):
        self.types = checker
        self.vm = checker.vm
        self.entries = {}
        self.names = {}
        self.summaries = {}
        self.overrides = self.vm.objects.parents
        self.checking = False
        self.defaults = set()

    def register(self, name, fn):
        key = id(fn)
        self.entries[key] = fn
        self.names[key] = name
        self.summaries[key] = set()

    def run(self):
        for name, group in self.vm.groups.items():
            for fn in group:
                self.register(overload_label(fn) if len(group) > 1 else name, fn)
        for fn in self.types.local_functions.values():
            self.register(f"{fn.parts[1]}@{fn.offset}", fn)
        for name, layout in self.types.classes.items():
            ctors = self.vm.objects.constructors[name]
            for ctor in ctors or [self.vm.objects.decls[name]]:
                self.register("new " + (overload_label(ctor) if len(ctors) > 1 else name), ctor)
            for key, group in layout.methods.items():
                for owner, _, fn in group.values():
                    if owner == name:
                        self.register(name + "." + (overload_label(fn) if len(group) > 1 else key), fn)
        # Iterate to a least fixed point, including mutual recursion and virtual calls.
        changed = True
        while changed:
            changed = False
            for key, fn in self.entries.items():
                new = self.function(fn) - self.summaries[key]
                if new:
                    self.summaries[key].update(new)
                    changed = True
        self.checking = True
        # Include indirect calls, even for a pipeline in an unused closure.
        self.callbacks = set()
        for node, name in self.types.restricted_callbacks.values():
            effects = self.callback_group(node)
            unsafe = sorted(e for e in effects if not covered(e, {"Failure"}))
            if unsafe:
                self.types.fail(node, f"{name} needs a side-effect-free callback: {', '.join(unsafe)}")
        self.callbacks = set()
        for layout in self.types.classes.values():
            for _, rule in layout.checks:
                self.condition(rule, set())
        for alias in self.vm.aliases.values():
            for rule in alias.all("condition"):
                self.condition(rule, set())
        for key, fn in self.entries.items():
            self.function(fn)
            for signature in self.lineage(fn):
                limit = bounds(signature)
                if limit is None:
                    continue
                for item in limit:
                    if item.startswith("effectOf("):
                        if item[9:-1] not in self.callbacks:
                            self.types.fail(signature, f"unknown callback {item}")
                    elif item not in PARENT and item != "Effect":
                        self.types.fail(signature, f"unknown effect {item}")
                excess = sorted(e for e in self.summaries[key] if not covered(e, limit))
                if excess:
                    self.types.fail(fn, f"{self.names[key]} exceeds effect bound: {', '.join(excess)}")
        hidden = {id(fn) for name in self.vm.objects.abstract
                  for fn in self.vm.objects.constructors[name] or [self.vm.objects.decls[name]]}
        return {self.names[k]: sorted(v) for k, v in self.summaries.items()
                if k not in hidden}

    def lineage(self, fn):
        for _, signature in self.vm.objects.lineage(None, fn):
            yield signature

    def function(self, fn):
        facts = set()
        self.callbacks = set()
        for param in parameters(fn):
            key = param.parts[1]
            typ = "".join(param.get("type").words())
            if "->" in typ:
                self.callbacks.add(key)
            alias = self.vm.aliases.get(typ)
            if (alias and typename(alias.get("type")) in ("int", "nat")
                    and any(nonzero_fact(c.get("expr")) == "value" for c in alias.all("condition"))):
                facts.add(f"int({key})")
        effects = set()
        post = []
        for sig in reversed(list(self.lineage(fn))):
            for c in contracts_of(sig):
                if "return" in c.words():
                    post.append(c)
                else:
                    self.condition(c, facts)
        if call := self.vm.objects.delegations.get(id(fn)):
            return self.visit(call.get("arguments"), facts) | self.invocation(call, facts)
        if fn.kind in ("classDecl", "constructor"):
            decl = self.vm.objects.decls[fn.parts[0]] if fn.kind == "constructor" else fn
            if self.types.classes[decl.parts[1]].checks:
                effects.add("InvariantViolation")
            if decl.get("namedType"):
                effects.update(self.invocation(decl, facts))
                if decl.get("arguments"):
                    effects.update(self.visit(decl.get("arguments"), facts))
            for member in decl.all("member"):
                field = member.get("field")
                if field and field.get("expr"):
                    effects.update(self.visit(field.get("expr"), facts))
            if fn.kind == "constructor":
                effects.update(self.visit(fn.get("block"), facts.copy()))
        elif not self.vm.objects.is_abstract(fn):
            effects.update(self.visit(fn.get("block") or fn.get("expr"), facts.copy()))
        for c in post:
            self.condition(c, facts)
            if "debug" not in c.parts:
                effects.add("PostconditionViolation")
        return effects

    def condition(self, c, facts):
        expr = c.get("expr")
        effects = self.visit(expr, facts)
        if self.checking and effects:
            self.types.fail(c, "effect in condition: " + ", ".join(sorted(effects)))
        if "debug" not in c.parts:
            key = nonzero_fact(expr)
            if key:
                facts.add(key)

    def callback_effects(self, callback, sig, node):
        effects = set()
        origins = sig.targets() if isinstance(sig, Signature) else ()
        if not origins and id(callback) in self.vm.checked.selected:
            origins = (self.vm.checked.selected[id(callback)],)
        words = bare(callback) if callback and callback is not node else ()
        key = words[0] if len(words) == 1 else None
        if not origins and key in self.callbacks:
            effects.add(f"effectOf({key})")
        elif origins or key in self.vm.functions:
            for fn in origins or (self.vm.functions[key],):
                if fn.kind in ("bound", "builtin"):
                    inputs = [(None, (node, typ)) for typ in sig.inputs]
                    effects.update(self.call_effects(fn, inputs, node, set()))
                    continue
                if fn.kind == "shift":
                    effects.update(self.callback_group(fn))
                    continue
                if fn.kind == "lambda":
                    body = fn.get("expr") or fn.get("block")
                    effects.update(self.visit(body, set()) if body else {"UnknownCall"})
                    continue
                effects.update(self.implementation_effects(fn))
                if any("return" not in c.words() and "debug" not in c.parts
                       for parent in self.lineage(fn) for c in contracts_of(parent)):
                    effects.add("PreconditionViolation")
        elif key == "println":
            effects.add("Console")
        elif callback and unwrap(callback).kind == "lambda":
            effects.update(self.visit(unwrap(callback).get("expr"), set())
                           if unwrap(callback).get("expr") else {"UnknownCall"})
        else:
            effects.add("UnknownCall")
        return effects

    def callback_group(self, node):
        effects = set()
        for expr, sig in self.types.callbacks[id(node)]:
            effects.update(self.callback_effects(expr, sig, node))
        return effects

    def invocation(self, node, facts, label=None):
        target, args = self.types.calls.get(id(node), (None, []))
        if id(node) in self.types.callbacks:
            restricted = self.types.restricted_callbacks.get(id(node))
            if restricted and restricted[1] not in ("parallelMap", "parallelFilter"):
                # Building a pipeline or wrapping a function does not execute the callback.
                return set()
            effects = self.callback_group(node)
            if isinstance(target, str) and target in npm_bridge.for_vm(self.vm).calls:
                effects.add("Npm")
            return effects
        if any(arg is None for _, (arg, _) in args):
            return set()  # fixed argument expressions are visited separately
        if isinstance(target, tuple):
            return set().union(*(self.call_effects(fn, args, node, facts) for fn in target))
        if target is None:
            return {f"effectOf({label})"} if label in self.callbacks else {"UnknownCall"}
        if not isinstance(target, Node):
            if isinstance(target, str) and target.startswith("native."):
                op = target[7:]
                if op in std.EFFECTS:
                    return {std.EFFECTS[op]}
                if op in CONSOLE:
                    return {"Console"}
                if op.startswith("Random."):
                    return {"Random"}
                if op in FILES:
                    return {FILES[op]}
                return {"IndexOutOfBounds"} if op in ("substring", "updated", "updatedAll") else set()
            if isinstance(target, str) and target in npm_bridge.for_vm(self.vm).calls:
                kinds = npm_bridge.for_vm(self.vm).calls[target].parameters(len(args))
                return {"Npm", "Overflow"} if "index?" in kinds else {"Npm"}
            if target == "println":
                return {"Console"}
            if target in ("min", "max") and len(args) == 1:
                return {"IndexOutOfBounds"}
            if target == "String.format":
                return {"FormatError"}
            if target in self.vm.aliases:
                return {"ConstraintViolation"}
            if target in self.vm.tags or target in MATH_CALLS or target in ("int", "min", "max", "abs", "fetchText", "Result.orElse"):
                return set()
            return {"UnknownCall"}

        return self.call_effects(target, args, node, facts)

    def implementation_effects(self, target):
        """Include virtual implementations even when a bound method is a callback."""
        effects = set(self.summaries[id(target)])
        concrete = target.kind != "function" or not self.vm.objects.is_abstract(target)
        for child in self.overrides:
            if any(sig is target for sig in self.lineage(self.entries[child])):
                concrete |= not self.vm.objects.is_abstract(self.entries[child])
                effects.update(self.summaries[child])
        if not concrete:
            limit = bounds(target)
            effects.update(limit if limit is not None else {"UnknownCall"})
        return effects

    def call_effects(self, target, args, node, facts):
        if target.kind == "builtin":
            key = target.parts[0]
            if key == "println":
                return {"Console"}
            if key == "int" and self.types.int_source(args[0][1][1]) in (None, "String"):
                return {"DomainError"}
            return set()
        if target.kind == "bound":
            fn, site = target.parts
            fixed = self.types.calls[id(site)][1]
            it = iter(args)
            merged = [(name, next(it)[1] if pair[0] is None else pair) for name, pair in fixed]
            # Captures belong to the binding scope, not to same-named locals here.
            return self.call_effects(fn, merged, node, set())
        if target.kind == "shift":
            return self.callback_group(target)
        if target.kind == "lambda":
            body = target.get("expr") or target.get("block")
            return self.visit(body, set()) if body else {"UnknownCall"}
        effects = self.implementation_effects(target)
        params = parameters(target)
        supplied = {k or params[i].parts[1]: arg for i, (k, (arg, _)) in enumerate(args)
                    if i < len(params)}
        actual_types = {k or params[i].parts[1]: typ for i, (k, (_, typ)) in enumerate(args)
                        if i < len(params)}
        symbolic = {e for e in effects if e.startswith("effectOf(")}
        effects.difference_update(symbolic)
        for token in symbolic:
            formal = token[9:-1]
            callback = supplied.get(formal)
            sig = actual_types.get(formal)
            effects.update(self.callback_effects(callback, sig, node))
        nonzero = set()
        for param in params:
            name = param.parts[1]
            if name in supplied:
                expr = supplied[name]
                if expr is not node and known_nonzero(expr, facts):
                    nonzero.add(name)
            elif default := param.get("expr"):
                if id(default) in self.defaults:
                    effects.add("UnknownCall")
                    continue
                self.defaults.add(id(default))
                effects.update(self.visit(default, nonzero))
                self.defaults.remove(id(default))
                if known_nonzero(default, nonzero):
                    nonzero.add(name)
        for sig in self.lineage(target):
            for c in contracts_of(sig):
                if "debug" in c.parts or "return" in c.words():
                    continue
                expr = c.get("expr")
                parts = bare(expr)
                if len(parts) == 3 and parts[1] == "!=" and nonzero_fact(expr) in nonzero:
                    continue
                effects.add("PreconditionViolation")
        return effects

    def visit(self, node, facts):
        k, p = node.kind, node.parts
        if k in ("lambda", "function", "type"):
            return set()
        if k == "prefix" and p[0] == "try":
            return {e for e in self.visit(p[1], facts) if not covered(e, {"Failure"})}
        if k == "block":
            effects = set()
            local = facts.copy()
            for stmt in node.all("statement"):
                effects.update(self.visit(stmt, local))
            return effects
        if k in ("binding", "constant"):
            effects = self.visit(node.get("expr"), facts)
            keys = ([s.parts[0] for s in node.get("unpack").all("slot")]
                    if node.get("unpack") else [p[p.index("=")-1]])
            for key in keys:
                facts.difference_update({key, f"int({key})"})
            for c in node.all("condition"):
                self.condition(c, facts)
                effects.add("ConstraintViolation")
            return effects
        if k == "loopStmt":
            effects = set()
            for state in node.all("loopState"):
                effects.update(self.visit(state.get("expr"), facts))
                key = state.parts[1]
                facts.difference_update({key, f"int({key})"})
            return effects | self.visit(node.get("expr"), facts) | self.visit(node.get("loopBody"), facts.copy())
        if k == "foreachStmt":
            effects = self.visit(node.get("expr"), facts) | self.visit(node.get("block"), facts - {p[3], f"int({p[3]})"})
            if id(node) in self.types.lazy_forces:
                effects.add("Failure")
            return effects
        if k == "arm":
            facts = facts.copy()
            for slot in node.get("pattern").all("pattern"):
                facts.difference_update({slot.parts[0], f"int({slot.parts[0]})"})
        effects = set()
        for child in p:
            if isinstance(child, Node):
                effects.update(self.visit(child, facts))
        if k == "prefix" and p[0] in ("spawn", "await"):
            effects.update(self.types.task_effects.get(id(node), {"UnknownCall"}))
        if id(node) in self.types.lazy_forces:
            effects.add("Failure")
        if id(node) in self.types.overflow_checks:
            effects.add("Overflow")
        if id(node) in self.types.domain_checks:
            effects.add("DomainError")
        if k in ("sum", "product", "power"):
            for rhs in p[2::2]:
                if id(rhs) in self.vm.checked.operators:
                    effects.update(self.invocation(rhs, facts))
        if k == "product":
            for op, rhs in zip(p[1::2], p[2::2]):
                if id(rhs) not in self.vm.checked.operators and op in ("/", "//", "%") and not known_nonzero(rhs, facts):
                    words = bare(rhs)
                    if len(words) != 4 or words[:2] != ("int", "(") or "".join(words) not in facts:
                        effects.add("DivisionByZero")
        if k == "power" and len(p) > 1 and id(p[2]) not in self.vm.checked.operators and not known_nonzero(p[0], facts):
            exponent = bare(p[2])
            if len(exponent) != 1 or not exponent[0].isdigit():
                effects.add("DivisionByZero")
        if k in ("creation", "genericCall"):
            effects.update(self.invocation(node, facts))
        if k == "postfix":
            label = next(p[0].words(), None)
            for i, child in enumerate(p[1:], 1):
                if child == "with":
                    effects.add("InvariantViolation")
                elif child == "[" and id(p[i+1]) not in self.types.tuple_indices:
                    effects.add("IndexOutOfBounds")
                elif isinstance(child, Node) and child.kind == "arguments":
                    effects.update(self.invocation(child, facts, label if i == 1 else None))
        return effects
