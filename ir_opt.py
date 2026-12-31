"""Local optimizations of verified, forward-only expression plans."""
from collections import Counter
from dataclasses import replace

from runtime_values import binary

BRANCHES = {"if_true", "if_false", "jump"}
INTEGER_OPS = {"+", "-", "*", "//", "%", "<", "<=", ">", ">=", "==", "!=", "===", "!=="}


def _constant(ins, values):
    """Fold total scalar operations only. Bound work even in an untaken branch."""
    if ins.op == "literal":
        text = ins.data
        if text in ("true", "false") or len(text) <= 64 and text.isascii() and text.isdigit():
            return text == "true" if text in ("true", "false") else int(text)
    if not all(r in values for r in ins.inputs):
        return None
    args = [values[r] for r in ins.inputs]
    if ins.op == "copy":
        return args[0]
    if ins.op == "binary" and ins.data in INTEGER_OPS:
        a, b = args
        if type(a) is int and type(b) is int:
            if not b and ins.data in ("//", "%"):
                return None
            value = binary(ins.data, a, b)
            if value.bit_length() <= 256:
                return value
    return None


def _simplify(code):
    # At joins different predecessors can have assigned different values.
    targets = {i.data for i in code if i.op in BRANCHES}
    reachable = {0}
    values = {}
    result = {}
    for pc, ins in enumerate(code):
        if pc not in reachable:
            continue
        if pc in targets:
            values.clear()
        if ins.op in ("if_true", "if_false"):
            test = values.get(ins.inputs[0])
            if type(test) is bool:
                if test != (ins.op == "if_true"):
                    reachable.add(pc + 1)
                    continue
                ins = replace(ins, op="jump", inputs=())
        if ins.dest is not None:
            val = _constant(ins, values)
            values.pop(ins.dest, None)
            if val is not None:
                values[ins.dest] = val
                if ins.op == "binary":
                    ins = replace(ins, op="const", inputs=(), data=val)
        result[pc] = ins
        if ins.op in BRANCHES:
            reachable.add(ins.data)
        if ins.op != "jump":
            reachable.add(pc + 1)
    return result


def _fuse_updates(code):
    """Consume only fresh, single-use temporaries within a straight-line run."""
    if not any(i.op == "with" for i in code.values()):
        return
    uses = Counter(r for i in code.values() for r in i.inputs)
    definitions = Counter(i.dest for i in code.values())
    targets = {i.data for i in code.values() if i.op in BRANCHES}
    # Keep the final PC. Branches to the start get redirected by compaction.
    for pc in list(code):
        if pc not in code or code[pc].op not in ("construct", "with"):
            continue
        start = code[pc]
        end = pc
        while end + 1 in code and end + 1 not in targets:
            reg = code[end].dest
            consumer = code[end + 1]
            if (consumer.op != "with" or consumer.inputs != (reg,)
                    or uses[reg] != 1 or definitions[reg] != 1):
                break
            end += 1
        if end == pc:
            continue
        fresh = start.op == "construct"
        groups = tuple(code[j].data for j in range(pc + int(fresh), end + 1))
        code[end] = replace(start, op="construct_with" if fresh else "with_chain",
                            data=(groups, start.data[1]) if fresh else groups, dest=code[end].dest)
        for j in range(pc, end):
            del code[j]


def optimize(plan, vm=None):
    """Prune unreachable instructions and unused, non-failing computations."""
    code = _simplify(plan.code)
    _fuse_updates(code)
    # For each original PC compute the live-in registers and next retained PC.
    # A branch needs the union of both successor sets.
    live = [0] * (len(plan.code) + 1)
    next_pc = [0] * len(live)
    kept = []
    for pc in reversed(range(len(plan.code))):
        live[pc] = live[pc+1]
        next_pc[pc] = next_pc[pc+1]
        ins = code.get(pc)
        if ins is None:
            continue
        if ins.op == "jump":
            if next_pc[ins.data] == next_pc[pc+1]:
                continue
            live[pc] = live[ins.data]
        elif ins.op in BRANCHES:
            live[pc] |= live[ins.data]
        if ins.dest is not None:
            bit = 1 << ins.dest
            if not live[pc] & bit and (ins.op == "const" or
                    ins.op == "literal" and _constant(ins, {}) is not None):
                continue
            live[pc] &= ~bit
        for r in ins.inputs:
            live[pc] |= 1 << r
        kept.append(ins)
        next_pc[pc] = len(kept)

    # Remove holes in both instruction and register numbering.
    regs = {}
    final = []
    for ins in reversed(kept):
        if ins.dest is not None:
            regs.setdefault(ins.dest, len(regs))
        data = len(kept) - next_pc[ins.data] if ins.op in BRANCHES else ins.data
        final.append(replace(ins, dest=regs.get(ins.dest), inputs=tuple(regs[r] for r in ins.inputs), data=data))
    result = replace(plan, types=tuple(plan.types[r] for r in regs), code=tuple(final))
    result.verify()
    return result
