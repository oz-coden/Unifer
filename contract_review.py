"""Collect recoverable contract diagnostics in a non-executable checking pass."""
from dataclasses import dataclass, replace
from bisect import bisect_left

from effect_flow import Flow, Step
from grammar.parser import Node, tokenize
from type_model import unwrap


@dataclass(frozen=True)
class Issue:
    offset: int
    kind: str
    message: str
    items: tuple
    hint: str
    evidence: tuple = ()


class Review:
    def __init__(self, source):
        self.source = source
        self.bounds = None
        self.reset()

    def reset(self):
        self.bindings = {}
        self.origins = {}
        self.issues = {}
        self.caught = {}

    def origin(self, checker, env, expr):
        """Only follow actual call targets or a binding of the same lexical type."""
        term = unwrap(expr)
        while term.kind == "group" and len(term.parts) == 3:
            term = unwrap(term.parts[1])
        if term.kind == "nameUse":
            key = term.parts[0]
            ref = self.bindings.get((key, id(env.get(key))))
            return ref[1] if ref else ()
        if term.kind == "prefix" and term.parts[0] == "try":
            return (Step(term.offset, "try"),)
        site = term.parts[-1] if term.kind == "postfix" else term
        target, _ = checker.calls.get(id(site), (None, ()))
        if isinstance(target, Node) and target.kind == "function":
            return (Step(term.offset, target.parts[1]), Step(target.offset, "return type"))
        return ()

    def bind(self, checker, env, key, typ, node):
        # Keep the type alive while its identity is used. An explicit annotation
        # can widen the failure set independently of the initializer.
        path = ((Step(node.offset, "declared type"),) if node.get("type") else
                self.origin(checker, env, node.get("expr")))
        self.bindings[key, id(typ)] = (typ, path)

    def subject(self, checker, env, node, typ):
        path = self.origin(checker, env, node.get("expr"))
        self.origins[id(node)] = ((str(typ), path),) if path else ()

    def add(self, issue):
        self.issues[issue.offset, issue.kind, issue.message] = issue

    def missing(self, node, message, cases):
        hint = "Handle " + ", ".join(cases) + " without a guard"
        self.add(Issue(node.offset, "missing-case", message, tuple(cases), hint,
                       self.origins.get(id(node), ())))

    def impossible(self, node, slot, message):
        case = "Err(" + slot.parts[0] + ")"
        self.add(Issue(slot.offset, "impossible-case", message, (case,),
                       "Review unreachable branch " + case, self.origins.get(id(node), ())))

    def bound_offset(self, contracts):
        if contracts.parts.index("{") == 1:
            return contracts.offset
        # Generic bounds may precede the effect clause, with comments in between.
        if self.bounds is None:
            tokens = tokenize(self.source)
            self.bounds = [a[2] for a, b in zip(tokens, tokens[1:]) if a[0] == "where" and b[0] == "{"]
        return self.bounds[bisect_left(self.bounds, contracts.offset)]

    def exceeded(self, signature, reason, report, limit, excess):
        at = self.bound_offset(signature.get("contracts"))
        evidence = tuple(item for item in report.escaping if item[0] in excess)
        hint = "Review the call or the effect bound"
        if not any("@" in name or name == "UnknownCall" for name in excess):
            hint += " (if intended, allow where {" + ", ".join(sorted(limit.union(excess))) + "})"
        self.add(Issue(at, "effect-bound", reason + ": " + ", ".join(excess), tuple(excess), hint, evidence))

    def catch(self, node, operand):
        # Keep each try separate, even if the same error is handled elsewhere.
        flow = self.caught.setdefault(node.offset, Flow())
        flow.merge(operand, (Step(node.offset, "try"),))

    def with_paths(self, issue):
        if issue.kind == "missing-case" and issue.evidence:
            _, path = issue.evidence[0]
            if len(path) == 1 and path[0].label == "try":
                flow = self.caught.get(path[0].offset)
                if flow:
                    evidence = tuple((name, route) for name, route in flow.report().escaping
                                     if f"Err({name})" in issue.items)
                    if evidence:
                        return replace(issue, evidence=evidence)
        return issue

    def ordered(self):
        return [self.with_paths(self.issues[k]) for k in sorted(self.issues)]
