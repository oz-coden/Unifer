"""Prove single-use transfers of fresh class values inside checked blocks."""
from collections import Counter
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from grammar.parser import Node
from objects import Instance
from typecheck import base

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
    incoming: tuple[Instance, dict] | None = None
    summary: Summary | None = None
    outgoing: tuple[Instance, dict] | None = None


def _captures(node):
    # Both kinds snapshot the entire environment, even for implicit captures.
    return node.kind in ("function", "lambda") or any(
        _captures(child) for child in node.parts if isinstance(child, Node))


def _receiver(plan, plans, vm):
    """Accept p.with(...), including reads of actual fields before the first write."""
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
        if not plan or _captures(expr) or plan.code[-2].op not in FRESH:
            continue
        receiver = _receiver(plan, plans, vm)
        result[id(fn)] = Summary(fn, plan, bool(params and receiver == params[0].parts[1]))
    # Resolve by declaration, not spelling: locals can shadow global functions.
    return {site: result[id(target)] for site, (target, _) in checker.calls.items()
            if id(target) in result}


def _direct_call(plan, summaries):
    fn = plan.code[0]
    call = plan.code[-2]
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
            receiver = _receiver(stmt.expr, plans, vm)
            summary = _direct_call(stmt.expr, summaries)
            if summary:
                code[i] = replace(stmt, summary=summary)
                call = stmt.expr.code[-2]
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
        if source.expr.code[-2].op not in FRESH and not source.summary:
            continue
        code[i] = replace(source, keep=True)
        code[j] = replace(code[j], take=name)
    return tuple(code)
