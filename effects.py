"""Finite-set effect inference over the type checker's resolved calls."""
from collections import defaultdict, deque

import standard_values as std
import failure_types as failures
from fractions import Fraction
from numeric import literal
from valueops import FILES
from library_ops import CONSOLE
import npm_bridge

from grammar.parser import Node
from intrinsics import MATH_CALLS
from type_model import unwrap, Signature, typename
from overloads import inputs as parameters, label as overload_label

from effect_flow import Flow, Formal, Step, PARENT, covered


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
        self.flows = {}
        self.callers = defaultdict(set)
        self.current = None
        self.formals = {}
        self.implementations = defaultdict(list)
        self.checking = False
        self.caught_types = None
        self.defaults = set()

    def register(self, name, fn):
        key = id(fn)
        self.entries[key] = fn
        self.names[key] = name
        self.flows[key] = Flow()
        self.formals[key] = {p.parts[1]: Formal(p.parts[1], p.offset) for p in parameters(fn)
                             if isinstance(typename(p.get("type")), Signature)}
        for ancestor in self.lineage(fn):
            self.implementations[id(ancestor)].append(key)

    def solve(self):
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
        # A shorter witness or a newly protected route matters even when the
        # public effect names stay the same. Revisit only dependent callers.
        pending = deque(self.entries)
        queued = set(pending)
        while pending:
            key = pending.popleft()
            queued.remove(key)
            self.current = key
            if self.flows[key].merge(self.function(self.entries[key])):
                for caller in self.callers[key] - queued:
                    queued.add(caller)
                    pending.append(caller)
        self.current = None

    def infer_try_types(self):
        """Read each operand after recursive summaries have reached a fixed point."""
        self.caught_types = {}
        for fn in self.entries.values():
            self.function(fn)
            # A declaration may be called later with different arguments.
            # Its default's type cannot depend on which calls we saw today.
            for param in parameters(fn):
                if default := param.get("expr"):
                    self.visit(default, set())
        # A global, REPL entry, unused default or uncalled lambda may have no
        # enclosing invocation. Start without any caller's nonzero facts.
        for key, node in self.types.try_sites.items():
            if key not in self.caught_types:
                self.visit(node, set())
        result, self.caught_types = self.caught_types, None
        return result

    def run(self):
        self.solve()
        self.reports = {key: flow.report(self.formals[key]) for key, flow in self.flows.items()}
        self.summaries = {key: {name for name, _ in report.escaping} for key, report in self.reports.items()}
        self.checking = True
        # Include indirect calls, even for a pipeline in an unused closure.
        for node, name in self.types.restricted_callbacks.values():
            effects = self.callback_group(node)
            unsafe = sorted(e for e in effects if not covered(e, {"Failure"}))
            if unsafe:
                self.violation(node, f"{name} needs a side-effect-free callback", effects.report(), unsafe)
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
                        if item[9:-1] not in self.formals[key]:
                            self.types.fail(signature, f"unknown callback {item}")
                    elif item not in PARENT and item != "Effect":
                        self.types.fail(signature, f"unknown effect {item}")
                excess = sorted(e for e in self.summaries[key] if not covered(e, limit))
                if excess:
                    reason = f"{self.names[key]} exceeds effect bound"
                    if self.types.review is None:
                        self.violation(fn, reason, self.reports[key], excess)
                    else:
                        self.types.review.exceeded(signature, reason, self.reports[key], limit, excess)
        hidden = {id(fn) for name in self.vm.objects.abstract
                  for fn in self.vm.objects.constructors[name] or [self.vm.objects.decls[name]]}
        self.public_reports = {self.names[k]: v for k, v in self.reports.items() if k not in hidden}
        return {name: [effect for effect, _ in report.escaping]
                for name, report in self.public_reports.items()}

    def violation(self, node, reason, report, names):
        evidence = tuple(item for item in report.escaping if item[0] in names)
        self.types.fail(node, reason + ": " + ", ".join(names), evidence=evidence)

    def lineage(self, fn):
        for _, signature in self.vm.objects.lineage(None, fn):
            yield signature

    def function(self, fn):
        facts = set()
        for param in parameters(fn):
            key = param.parts[1]
            typ = "".join(param.get("type").words())
            alias = self.vm.aliases.get(typ)
            if (alias and typename(alias.get("type")) in ("int", "nat")
                    and any(nonzero_fact(c.get("expr")) == "value" for c in alias.all("condition"))):
                facts.add(f"int({key})")
        effects = Flow()
        post = []
        for sig in reversed(list(self.lineage(fn))):
            for c in contracts_of(sig):
                if "return" in c.words():
                    post.append(c)
                else:
                    self.condition(c, facts)
        if call := self.vm.objects.delegations.get(id(fn)):
            effects.merge(self.visit(call.get("arguments"), facts))
            effects.merge(self.invocation(call, facts))
            return effects
        if fn.kind in ("classDecl", "constructor"):
            decl = self.vm.objects.decls[fn.parts[0]] if fn.kind == "constructor" else fn
            if self.types.classes[decl.parts[1]].checks:
                effects.add("InvariantViolation", decl, "class invariant")
            if decl.get("namedType"):
                effects.merge(self.invocation(decl, facts))
                if decl.get("arguments"):
                    effects.merge(self.visit(decl.get("arguments"), facts))
            for member in decl.all("member"):
                field = member.get("field")
                if field and field.get("expr"):
                    effects.merge(self.visit(field.get("expr"), facts))
            if fn.kind == "constructor":
                effects.merge(self.visit(fn.get("block"), facts.copy()))
        elif not self.vm.objects.is_abstract(fn):
            effects.merge(self.visit(fn.get("block") or fn.get("expr"), facts.copy()))
        for c in post:
            self.condition(c, facts)
            if "debug" not in c.parts:
                effects.add("PostconditionViolation", c, "postcondition")
        return effects

    def condition(self, c, facts):
        expr = c.get("expr")
        effects = self.visit(expr, facts)
        if self.checking and (names := sorted(effects)):
            self.violation(c, "effect in condition", effects.report(), names)
        if "debug" not in c.parts:
            key = nonzero_fact(expr)
            if key:
                facts.add(key)

    def callback_effects(self, callback, sig, node):
        effects = Flow()
        origins = sig.targets() if isinstance(sig, Signature) else ()
        if not origins and id(callback) in self.vm.checked.selected:
            origins = (self.vm.checked.selected[id(callback)],)
        site = callback or node
        if not origins:
            effects.add("UnknownCall", site, "unresolved callback")
        for fn in origins:
            # The callback is invoked later. Its argument values are unknown.
            inputs = [(None, (site, typ)) for typ in sig.inputs] if isinstance(sig, Signature) else []
            effects.merge(self.call_effects(fn, inputs, site, set()))
        return effects

    def callback_group(self, node):
        effects = Flow()
        for expr, sig in self.types.callbacks[id(node)]:
            effects.merge(self.callback_effects(expr, sig, node))
        return effects

    def invocation(self, node, facts, site=None):
        target, args = self.types.calls.get(id(node), (None, []))
        site = site or node
        effects = Flow()
        if target is failures.PENDING:
            effects.add(failures.PENDING, site, "unresolved overload")
            return effects
        if id(node) in self.types.callbacks:
            restricted = self.types.restricted_callbacks.get(id(node))
            if restricted and restricted[1] not in ("parallelMap", "parallelFilter"):
                # Building a pipeline or wrapping a function does not execute the callback.
                return effects
            label = target if isinstance(target, str) else "callback"
            effects.merge(self.callback_group(node), (Step(site.offset, label),))
            if isinstance(target, str) and target in npm_bridge.for_vm(self.vm).calls:
                effects.add("Npm", site, target)
            return effects
        if any(arg is None for _, (arg, _) in args):
            return effects  # fixed argument expressions are visited separately
        if isinstance(target, tuple):
            for fn in target:
                effects.merge(self.call_effects(fn, args, site, facts))
        elif isinstance(target, Node):
            return self.call_effects(target, args, site, facts)
        else:
            for name in self.primitive(target, args):
                effects.add(name, site, target or "unresolved call")
        return effects

    def primitive(self, target, args):
        if target is None:
            return {"UnknownCall"}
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

    def implementation_effects(self, target, site):
        """Include virtual implementations even when a bound method is a callback."""
        effects = Flow()
        concrete = False
        for key in self.implementations[id(target)]:
            fn = self.entries[key]
            if self.current is not None:
                self.callers[key].add(self.current)
            concrete |= fn.kind != "function" or not self.vm.objects.is_abstract(fn)
            effects.merge(self.flows[key], (Step(site.offset, self.names[key]),), call=True)
        if not concrete:
            limit = bounds(target)
            for name in limit if limit is not None else {"UnknownCall"}:
                if name.startswith("effectOf("):
                    name = self.formals[id(target)].get(name[9:-1], "UnknownCall")
                effects.add(name, site, self.names[id(target)] + " (abstract)")
        return effects

    def call_effects(self, target, args, node, facts):
        effects = Flow()
        if target.kind == "parameter":
            key = target.parts[1]
            effects.add(Formal(key, target.offset), node, key)
            return effects
        if target.kind == "builtin":
            key = target.parts[0]
            if key == "println":
                effects.add("Console", node, key)
            if key == "int" and self.types.int_source(args[0][1][1]) in (None, "String"):
                effects.add("DomainError", node, key)
            return effects
        if target.kind == "bound":
            fn, site = target.parts
            fixed = self.types.calls[id(site)][1]
            it = iter(args)
            merged = [(name, next(it)[1] if pair[0] is None else pair) for name, pair in fixed]
            # Captures belong to the binding scope, not to same-named locals here.
            return self.call_effects(fn, merged, node, set())
        if target.kind == "shift":
            effects.merge(self.callback_group(target), (Step(node.offset, "composition"),))
            return effects
        if target.kind == "lambda":
            body = target.get("expr") or target.get("block")
            if body:
                effects.merge(self.visit(body, set()), (Step(node.offset, "lambda"),))
            else:
                effects.add("UnknownCall", node, "lambda")
            return effects

        params = parameters(target)
        supplied = {k or params[i].parts[1]: pair for i, (k, pair) in enumerate(args) if i < len(params)}
        call = Step(node.offset, self.names[id(target)])
        formals = {slot for key in self.implementations[id(target)] for slot in self.formals[key].values()}
        omitted = set()

        def resolve(formal):
            callback, sig = supplied.get(formal, (None, None))
            if formal not in omitted:
                return self.callback_effects(callback, sig, node)
            # Defaults are evaluated in the callee's scope, after earlier arguments.
            if id(callback) in self.defaults:
                unknown = Flow()
                unknown.add("UnknownCall", node, "recursive default " + formal)
                return unknown
            self.defaults.add(id(callback))
            try:
                value = self.callback_effects(callback, sig, node)
                return value.substitute(formals, resolve)
            finally:
                self.defaults.remove(id(callback))

        nonzero = set()
        for param in params:
            name = param.parts[1]
            if name in supplied:
                expr = supplied[name][0]
                if expr is not node and known_nonzero(expr, facts):
                    nonzero.add(name)
            elif default := param.get("expr"):
                if id(default) in self.defaults:
                    effects.add("UnknownCall", node, "recursive default " + name)
                    continue
                self.defaults.add(id(default))
                try:
                    value = self.visit(default, nonzero).substitute(formals, resolve)
                    effects.merge(value, (call, Step(default.offset, "default " + name)))
                finally:
                    self.defaults.remove(id(default))
                omitted.add(name)
                supplied[name] = (default, self.types.expr_types.get(id(default)))
                if known_nonzero(default, nonzero):
                    nonzero.add(name)

        body = self.implementation_effects(target, node)
        effects.merge(body.substitute(formals, resolve) if formals else body)
        for sig in self.lineage(target):
            for c in contracts_of(sig):
                if "debug" in c.parts or "return" in c.words():
                    continue
                expr = c.get("expr")
                parts = bare(expr)
                if len(parts) == 3 and parts[1] == "!=" and nonzero_fact(expr) in nonzero:
                    continue
                obligation = Flow()
                obligation.add("PreconditionViolation", c, "precondition")
                effects.merge(obligation, (call,))
        return effects

    def visit(self, node, facts):
        k, p = node.kind, node.parts
        if k in ("lambda", "function", "type"):
            return Flow()
        if k == "prefix" and p[0] == "try":
            operand = self.visit(p[1], facts)
            if self.caught_types is not None and id(node) in self.types.try_sites:
                # Protected paths already belong to a nested try. They do not
                # enlarge the outer error type, including after substitution.
                if self.types.review is not None:
                    self.types.review.catch(node, operand)
                old = self.caught_types.get(id(node), "Never")
                self.caught_types[id(node)] = failures.union(old, failures.from_effects(operand.direct))
            return operand.guarded((Step(node.offset, "try"),))
        if k == "block":
            effects = Flow()
            local = facts.copy()
            for stmt in node.all("statement"):
                effects.merge(self.visit(stmt, local))
            return effects
        if k in ("binding", "constant"):
            effects = self.visit(node.get("expr"), facts)
            keys = ([s.parts[0] for s in node.get("unpack").all("slot")]
                    if node.get("unpack") else [p[p.index("=")-1]])
            for key in keys:
                facts.difference_update({key, f"int({key})"})
            for c in node.all("condition"):
                self.condition(c, facts)
                effects.add("ConstraintViolation", c, "constraint")
            return effects
        if k == "loopStmt":
            effects = Flow()
            for state in node.all("loopState"):
                effects.merge(self.visit(state.get("expr"), facts))
                key = state.parts[1]
                facts.difference_update({key, f"int({key})"})
            effects.merge(self.visit(node.get("expr"), facts))
            effects.merge(self.visit(node.get("loopBody"), facts.copy()))
            return effects
        if k == "foreachStmt":
            effects = self.visit(node.get("expr"), facts)
            effects.merge(self.visit(node.get("block"), facts - {p[3], f"int({p[3]})"}))
            if id(node) in self.types.lazy_forces:
                effects.add("Failure", node, "lazy evaluation")
            return effects
        if k == "arm":
            facts = facts.copy()
            for slot in node.get("pattern").all("pattern"):
                if id(slot) not in self.vm.checked.failure_patterns:
                    facts.difference_update({slot.parts[0], f"int({slot.parts[0]})"})
        effects = Flow()
        for child in p:
            if isinstance(child, Node):
                effects.merge(self.visit(child, facts))
        if k == "prefix" and p[0] in ("spawn", "await"):
            task = self.types.task_effects.get(id(node), {"UnknownCall"})
            if task == {"Npm"} and "Npm" in effects.direct:
                # A Promise call already supplies the package and method.
                # Keep await on that route instead of inventing a second origin.
                effects.direct["Npm"] = effects.direct["Npm"].prepend((Step(node.offset, "await"),))
            else:
                for effect in task:
                    effects.add(effect, node, p[0])
        if id(node) in self.types.lazy_forces:
            effects.add("Failure", node, "lazy evaluation")
        if id(node) in self.types.overflow_checks:
            effects.add("Overflow", node, "checked arithmetic")
        if id(node) in self.types.domain_checks:
            effects.add("DomainError", node, "numeric domain")
        if k in ("sum", "product", "power"):
            for rhs in p[2::2]:
                if id(rhs) in self.vm.checked.operators:
                    effects.merge(self.invocation(rhs, facts))
        if k == "product":
            for op, rhs in zip(p[1::2], p[2::2]):
                if id(rhs) not in self.vm.checked.operators and op in ("/", "//", "%") and not known_nonzero(rhs, facts):
                    words = bare(rhs)
                    if len(words) != 4 or words[:2] != ("int", "(") or "".join(words) not in facts:
                        effects.add("DivisionByZero", rhs, op + " divisor")
        if k == "power" and len(p) > 1 and id(p[2]) not in self.vm.checked.operators and not known_nonzero(p[0], facts):
            exponent = bare(p[2])
            if len(exponent) != 1 or not exponent[0].isdigit():
                effects.add("DivisionByZero", node, "power")
        if k in ("creation", "genericCall"):
            effects.merge(self.invocation(node, facts))
        if k == "postfix":
            for i, child in enumerate(p[1:], 1):
                if child == "with":
                    effects.add("InvariantViolation", node, "with")
                elif child == "[" and id(p[i+1]) not in self.types.tuple_indices:
                    effects.add("IndexOutOfBounds", p[i+1], "index")
                elif isinstance(child, Node) and child.kind == "arguments":
                    prev = p[i-1]
                    site = prev if isinstance(prev, Node) and prev.kind != "arguments" else child
                    effects.merge(self.invocation(child, facts, site))
        return effects
