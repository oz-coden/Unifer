"""Standalone scalar IR verifier and C99/GMP emitter. Uses only Python's standard library."""
import json
import re
import sys
from pathlib import Path

# Embedded from ir_schema.py for standalone use. Verified by test_architecture.
FORMAT = "unifer.scalar/1"
ARITH = {"+": "add", "-": "sub", "*": "mul", "//": "div", "%": "mod"}
COMPARE = {"<": "<", "<=": "<=", ">": ">", ">=": ">=", "==": "==", "!=": "!=",
           "===": "==", "!==": "!="}
BRANCHES = ("jump", "if_true", "if_false", "loop_back")


def require(test, reason):
    if not test:
        raise ValueError("invalid scalar IR: " + reason)


def index(i, size):
    return type(i) is int and 0 <= i < size


def validate(program, *, extension=None, library=False):
    dialect = extension.FORMAT if extension else FORMAT
    allowed = extension.valid if extension else lambda t: t in ("int", "bool")
    require(isinstance(program, dict) and program.get("format") == dialect, "format")
    funcs = program.get("functions")
    require(isinstance(funcs, list), "functions")
    if library:
        require(extension is not None and "entry" not in program and
                type(program.get("public")) is int and 0 < program["public"] <= len(funcs), "library roots")
    else:
        require(index(program.get("entry"), len(funcs)), "entry")
    for fn in funcs:
        require(isinstance(fn, dict) and isinstance(fn.get("name"), str), "function")
        types = fn.get("types")
        require(isinstance(types, list) and all(allowed(t) for t in types), "types")
        require(index(fn.get("params"), min(len(types), 128) + 1)
                and (fn.get("returns") == "void" or allowed(fn.get("returns"))), "signature")
    if not library:
        main = funcs[program["entry"]]
        require(main["params"] == 0 and main["returns"] == "void", "main signature")
    for fn in funcs:
        check_body(fn, funcs, extension)


def check_body(fn, funcs, extension):
    def accepts(want, got):
        return want == got or (extension is not None and extension.accepts(want, got))

    code, types = fn.get("code"), fn["types"]
    require(isinstance(code, list) and code, "body")
    require(isinstance(code[-1], list) and code[-1] and code[-1][0] == "return", "missing return")
    incoming = {0: (1 << fn["params"]) - 1}
    initialized = []
    for pc, ins in enumerate(code):
        require(isinstance(ins, list) and len(ins) >= 2 and type(ins[0]) is str, "instruction")
        op, dst, *args = ins
        require(pc in incoming, "unreachable instruction")
        ready = incoming.pop(pc)
        initialized.append(ready)

        def read(r):
            require(index(r, len(types)) and (ready >> r) & 1, "uninitialized register")
            return types[r]

        edges = [pc + 1]
        if op == "return":
            require(not args and pc == len(code)-1, "return position")
            require(accepts(fn["returns"], "void" if dst is None else read(dst)), "return type")
            continue
        if op == "loop_back":
            # Back edges must preserve every initialization proved on entry.
            require(not args and index(dst, pc) and initialized[dst] & ready == initialized[dst],
                    "loop target")
            continue
        if op in BRANCHES:
            require(index(dst, len(code)) and dst > pc, "branch target")
            if op == "jump":
                require(not args, "jump")
                edges = [dst]
            else:
                require(len(args) == 1 and read(args[0]) == "bool", "branch condition")
                edges.append(dst)
        elif op == "print":
            require(not args, "print")
            read(dst)
        else:
            if op == "call":
                require(args and index(args[0], len(funcs)), "callee")
                target = funcs[args[0]]
                require(len(args) - 1 == target["params"] and
                        all(accepts(t, read(r)) for t, r in zip(target["types"], args[1:])), "arguments")
                typ = target["returns"]
            elif extension and extension.handles(op):
                typ = extension.check(op, args, read, funcs)
            elif op == "const":
                require(index(dst, len(types)) and len(args) == 1 and type(args[0]) is str
                        and re.fullmatch(r"-?[0-9]+", args[0]), "constant")
                typ = types[dst]
                require(typ == "int" or typ == "bool" and args[0] in ("0", "1"), "boolean")
            elif op in ("copy", "not", "neg"):
                require(len(args) == 1, "unary")
                typ = read(args[0])
                require(op == "copy" or typ == ("bool" if op == "not" else "int"), "unary type")
            elif op in ARITH or op in COMPARE:
                require(len(args) == 2, "binary arity")
                a, b = map(read, args)
                equality = op in ("==", "!=", "===", "!==")
                require(accepts(a, b) or accepts(b, a) or
                        (extension and equality and extension.comparable(a, b)), "binary")
                require(read(args[0]) == "int" or (extension and read(args[0]) == "String" and op in COMPARE) or op in ("==", "!=", "===", "!=="), "binary type")
                typ = "bool" if op in COMPARE else "int"
            else:
                raise ValueError(f"unsupported scalar IR opcode {op}")
            if typ == "void":
                require(dst is None, "void result")
            else:
                require(index(dst, len(types)) and accepts(types[dst], typ), "destination")
                ready |= 1 << dst
        for edge in edges:
            require(edge < len(code), "missing return")
            incoming[edge] = incoming.get(edge, ready) & ready


def tail_sites(fn, index):
    """A self-call is terminal if only unconditional moves lead to its return."""
    code = fn["code"]
    sites = set()
    for pc, ins in enumerate(code):
        if ins[0] != "call" or ins[2] != index:
            continue
        result = ins[1]
        cursor = pc + 1
        while True:
            op, dst, *args = code[cursor]
            if op == "jump":
                cursor = dst
            elif op == "copy" and args[0] == result:
                result = dst
                cursor += 1
            else:
                if op == "return" and dst == result:
                    sites.add(pc)
                break
    return sites


def signature(i, fn):
    params = "".join(f", mpz_srcptr a{j}" for j in range(fn["params"]))
    return f"void f{i}(unsigned depth, mpz_ptr out{params})"


def instruction(ins, types):
    op, dst, *args = ins
    d = "NULL" if dst is None else f"r[{dst}]"
    if op == "const":
        return f'mpz_set_str({d}, "{args[0]}", 10);'
    if op == "return":
        return "(void)out;" if dst is None else f"mpz_set(out, {d});"
    if op == "print":
        if types[dst] == "bool":
            return f'puts(mpz_sgn({d}) ? "true" : "false");'
        return f'gmp_printf("%Zd\\n", {d});'
    if op == "call":
        params = "".join(f", r[{j}]" for j in args[1:])
        return f"f{args[0]}(depth + 1, {d}{params});"
    if op in ("jump", "loop_back"):
        return f"goto L{dst};"
    x = f"r[{args[0]}]"
    if op in ("if_false", "if_true"):
        cond = "!" if op == "if_false" else ""
        return f"if ({cond}mpz_sgn({x})) goto L{dst};"
    if op in ("copy", "neg"):
        return f"mpz_{'set' if op == 'copy' else 'neg'}({d}, {x});"
    if op == "not":
        return f"mpz_set_ui({d}, !mpz_sgn({x}));"
    y = f"r[{args[1]}]"
    if op in COMPARE:
        return f"mpz_set_ui({d}, mpz_cmp({x}, {y}) {COMPARE[op]} 0);"
    if op in ("//", "%"):
        check = f'if (!mpz_sgn({y})) fail("DivisionByZero");\n    '
        if op == "//":
            # Both signs must leave a nonnegative Euclidean remainder.
            return (check + f"if (mpz_sgn({y}) > 0) mpz_fdiv_q({d}, {x}, {y}); "
                    + f"else mpz_cdiv_q({d}, {x}, {y});")
        return check + f"mpz_mod({d}, {x}, {y});"
    return f"mpz_{ARITH[op]}({d}, {x}, {y});"


def emit(program):
    validate(program)
    funcs = program["functions"]
    lines = ['#include <stdio.h>', '#include <stdlib.h>', '#include <gmp.h>',
             'static void fail(const char *s) { fputs(s, stderr); fputc(10, stderr); exit(1); }']
    lines.extend(signature(i, fn) + ";" for i, fn in enumerate(funcs))
    for i, fn in enumerate(funcs):
        labels = {ins[1] for ins in fn["code"] if ins[0] in BRANCHES}
        tails = tail_sites(fn, i)
        if tails:
            labels.add(0)
        scratch = len(fn["types"])
        n = max(1, scratch + (fn["params"] if tails else 0))
        lines.extend([signature(i, fn) + " {",
                      '    if (depth > 512) fail("CallDepthExceeded");',
                      f'    mpz_t *r = calloc({n}, sizeof *r);',
                      '    if (!r) fail("OutOfMemory");',
                      f'    for (size_t j = 0; j < {n}; ++j) mpz_init(r[j]);'])
        for j in range(fn["params"]):
            lines.append(f"    mpz_set(r[{j}], a{j});")
        for pc, ins in enumerate(fn["code"]):
            if pc in labels:
                lines.append(f"L{pc}:")
            if pc in tails:
                for j, r in enumerate(ins[3:]):
                    lines.append(f"    mpz_set(r[{scratch+j}], r[{r}]);")
                for j in range(fn["params"]):
                    lines.append(f"    mpz_swap(r[{j}], r[{scratch+j}]);")
                lines.append("    goto L0;")
            else:
                lines.append("    " + instruction(ins, fn["types"]))
        lines.extend([f"    for (size_t j = 0; j < {n}; ++j) mpz_clear(r[j]);", "    free(r);", "}"])
    lines.append(f'int main(void) {{ f{program["entry"]}(0, NULL); return 0; }}')
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python3 ir_c.py program.json > program.c")
    try:
        print(emit(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))))
    except (ValueError, OSError, RecursionError) as exc:
        sys.exit(str(exc))
