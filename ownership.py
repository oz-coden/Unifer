"""Track exclusive object fields and collection storage in checked expressions and blocks."""
from collections import Counter
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from grammar.parser import Node
from type_model import Applied, base

if TYPE_CHECKING:
    from ir import Plan


FRESH = {"construct", "construct_with", "with", "with_chain"}


@dataclass(frozen=True, slots=True)
class Summary:
    function: Node
    body: "Plan"
    consumes_first: bool


@dataclass(slots=True)
class Transfer:
    """A one-statement capability. Only an eligible producer sets outgoing."""
    incoming: tuple[object, object] | None = None
    summary: Summary | None = None
    outgoing: tuple[object, object] | None = None

    def owns(self, value):
        return self.incoming is not None and self.incoming[0] is value

    def publish(self, value, owner):
        self.outgoing = (value, owner)
        return value


def result_site(plan):
    pc = len(plan.code) - 2
    while pc and plan.code[pc].op == "coerce" and plan.code[pc].inputs == (plan.code[pc-1].dest,):
        pc -= 1
    return pc


def collection_edits(plan, vm):
    """Follow the result backwards through a straight line of built-in updates."""
    code = plan.code
    end = result_site(plan)
    if code[end].op not in ("call", "array") or any(
            i.op in ("if_true", "if_false", "jump", "ast", "closure", "hole") for i in code):
        return plan
    defs = {ins.dest: pc for pc, ins in enumerate(code) if ins.dest is not None}
    uses = Counter(r for ins in code for r in ins.inputs)
    pc = end
    edits = []
    source = None
    while True:
        op = code[pc]
        if op.op == "array":
            edits.append(pc)
            if op.inputs and op.data[0]:
                spread = code[defs[op.inputs[0]]]
                if spread.op == "spread":
                    source = code[defs[spread.inputs[0]]]
            break
        if op.op != "call":
            source = op
            break
        fn = code[defs[op.inputs[0]]]
        if fn.op == "constructor" and fn.data[0] in ("Map", "Set"):
            edits.append(pc)
            break
        if fn.op != "member":
            break
        key, site = fn.data
        reg = fn.inputs[0]
        typ = plan.types[reg]
        if isinstance(typ, Applied) and typ.name == "array":
            if key not in ("map", "filter") or key in vm.functions:
                break
        elif (vm.checked.native.get(id(site)) != key or key not in
              ("put", "add", "remove", "union", "intersection", "difference")):
            break
        if uses[reg] != 1:
            break
        edits.append(pc)
        pc = defs[reg]
    if not edits:
        return plan
    receiver = source.data if source is code[0] and source.op == "load" else None
    return replace(plan, edits=frozenset(edits), receiver=receiver)


def _captures(node):
    # Both kinds snapshot the entire environment, even for implicit captures.
    return node.kind in ("function", "lambda") or any(
        _captures(child) for child in node.parts if isinstance(child, Node))


def _receiver(plan, plans, vm, words):
    """Accept p.with(...), including reads of actual fields before the first write."""
    if plan.edits:
        return plan.receiver if plan.receiver and words[plan.receiver] == 1 else None
    if len(plan.code) != 3:
        return None
    load, update, _ = plan.code
    if load.op != "load" or update.op not in ("with", "with_chain") or update.inputs != (load.dest,):
        return None
    layout = vm.objects.layouts.get(base(plan.types[load.dest]))
    if not layout:
        return None
    key = load.data
    groups = (update.data,) if update.op == "with" else update.data
    for index, group in enumerate(groups):
        for change in group:
            expr = change.get("expr")
            occurrences = sum(word == key for word in expr.words())
            if not occurrences:
                continue
            # A later group must still see the original binding. Do not reuse it.
            if index:
                return None
            code = plans[id(expr)].code
            for ins, after in zip(code, code[1:]):
                if ins.op == "load" and ins.data == key:
                    if (after.op != "member" or after.inputs != (ins.dest,)
                            or after.data[0] not in layout.fields):
                        return None
                    occurrences -= 1
            # Opaque nodes, delayed expressions and nested scopes are not proven.
            if occurrences:
                return None
    return key


def summarize(plans, checker):
    """Find fresh results and direct top-level updaters. Keep the resolved declaration for a runtime guard."""
    vm = checker.vm
    result = {}
    for group in vm.groups.values():
        if len(group) != 1:
            continue
        fn = group[0]
        params = fn.get("parameters").all("parameter")
        if (fn.get("typeParams") or any(p.get("expr") for p in params)
                or fn.get("contracts").all("contract")):
            continue
        expr = fn.get("expr")
        if not expr:
            stmts = fn.get("block").all("statement")
            if len(stmts) != 1 or stmts[0].parts[0] != "return":
                continue
            expr = stmts[0].get("expr")
        plan = plans.get(id(expr))
        if not plan or _captures(expr) or (not plan.edits and plan.code[-2].op not in FRESH):
            continue
        receiver = _receiver(plan, plans, vm, Counter(expr.words()))
        result[id(fn)] = Summary(fn, plan, bool(params and receiver == params[0].parts[1]))
    # Resolve by declaration, not spelling: locals can shadow global functions.
    return {site: result[id(target)] for site, (target, _) in checker.calls.items()
            if id(target) in result}


def _direct_call(plan, summaries):
    fn = plan.code[0]
    call = plan.code[result_site(plan)]
    if (fn.op != "load" or call.op != "call" or call.inputs[0] != fn.dest
            or any(call.data[1]) or any(i.op in ("hole", "spread") for i in plan.code)):
        return None
    summary = summaries.get(id(call.data[0]))
    if summary and summary.function.parts[1] == fn.data:
        return summary
    return None


def transfers(block, statements, plans, summaries, vm):
    """A local has exactly one consumer and no other reads or environment snapshots."""
    if len(statements) < 2 or not any(s.op == "let" for s in statements):
        return tuple(statements)
    sources = {}
    uses = {}
    code = list(statements)
    for i, (node, stmt) in enumerate(zip(block.all("statement"), code, strict=True)):
        if _captures(node):
            sources.clear()
            uses.clear()
            continue
        words = Counter(node.words())
        receiver = None
        if stmt.op in ("let", "return") and stmt.expr:
            receiver = _receiver(stmt.expr, plans, vm, words)
            summary = _direct_call(stmt.expr, summaries)
            if summary:
                code[i] = replace(stmt, summary=summary)
                call = stmt.expr.code[result_site(stmt.expr)]
                arg = stmt.expr.code[1]
                if (summary.consumes_first and arg.op == "load" and call.inputs[1:2] == (arg.dest,)
                        and words[arg.data] == 1):
                    receiver = arg.data
        for key in words:
            if key in sources:
                if key not in uses and receiver == key:
                    uses[key] = i
                else:
                    uses[key] = None
        if stmt.op == "let":
            sources[stmt.name] = i

    # Walk forward so a consumed update's result can continue to the next call.
    for name, i in sources.items():
        if uses.get(name) is None:
            continue
        j = uses[name]
        source = code[i]
        if not source.expr.edits and source.expr.code[-2].op not in FRESH and not source.summary:
            continue
        code[i] = replace(source, keep=True)
        code[j] = replace(code[j], take=name)
    return tuple(code)
