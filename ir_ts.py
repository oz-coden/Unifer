"""Emit typed or plain ES2020 modules from verified scalar or Web IR."""
import argparse
import json
from pathlib import Path
import sys

from ir_c import BRANCHES, COMPARE, validate

TYPES = {"int": "bigint", "bool": "boolean", "String": "string", "void": "void"}
TYPES.update({f"Array<{k}>": f"readonly {v}[]" for k, v in TYPES.items() if k != "void"})


def string(value):
    # Names appear only as quoted property keys, never as source identifiers.
    return json.dumps(value, ensure_ascii=True).replace("<", r"\u003c")


def blocks(code):
    """A straight-line function needs no dispatcher. Branches target block starts."""
    starts = {0}
    for pc, ins in enumerate(code):
        if ins[0] in BRANCHES:
            starts.update((pc + 1, ins[1]))
    starts = sorted(starts)
    return list(zip(starts, starts[1:] + [len(code)]))


def statement(ins, pc, types, web):
    op, dst, *args = ins
    if op == "return":
        return "return;" if dst is None else f"return r{dst};"
    if op == "print":
        show = "formatValue" if web else "String"
        return f"write({show}(r{dst}));"
    if op == "jump":
        return f"pc = {dst}; continue;"
    if op in ("if_true", "if_false"):
        yes, no = (dst, pc + 1) if op == "if_true" else (pc + 1, dst)
        return f"pc = r{args[0]} ? {yes} : {no}; continue;"
    if op == "text":
        return f"r{dst} = {string(args[0])};"
    if web:
        import web_ops
        import web_runtime
        if web_ops.handles(op) or op in COMPARE:
            expr = web_runtime.expression(op, args, types)
            if expr is not None:
                return f"r{dst} = {expr};"
    if op == "const":
        if types[dst] == "boolean":
            value = "true" if args[0] == "1" else "false"
        else:
            value = f'BigInt("{args[0]}")'
    elif op == "call":
        params = "".join(f", r{r}" for r in args[1:])
        value = f"f{args[0]}(depth + 1{params})"
    elif op in ("copy", "neg", "not"):
        value = {"copy": "", "neg": "-", "not": "!"}[op] + f"r{args[0]}"
    elif op in ("//", "%"):
        value = f"{'quotient' if op == '//' else 'remainder'}(r{args[0]}, r{args[1]})"
    else:
        symbol = {"==": "===", "!=": "!=="}.get(op, op)
        value = f"r{args[0]} {symbol} r{args[1]}"
    return (f"r{dst} = " if dst is not None else "") + value + ";"


def emit(program, *, typed=True):
    web = isinstance(program, dict) and program.get("format") == "unifer.web/1"
    if web:
        import web_ops
        import web_runtime
        validate(program, extension=web_ops)
    else:
        validate(program)
    funcs = program["functions"]
    public = program.get("public") if web else len(funcs)
    if type(public) is not int or not program["entry"] < public <= len(funcs):
        raise ValueError("invalid public function count")
    if len({fn["name"] for fn in funcs}) != len(funcs):
        raise ValueError("duplicate exported name")

    def ann(typ):
        return ": " + typ if typed else ""

    write = ann("(line: string) => void")
    lines = [f"// Generated from {program['format']}. Importing this module does not run main.",
             *([web_runtime.helpers(typed)] if web else []),
             f"export function createProgram(write{write} = line => console.log(line)) {{"]
    ops = {ins[0] for fn in funcs for ins in fn["code"]}
    big = ann("bigint")
    if ops.intersection(("//", "%")):
        lines.extend([f"  function remainder(a{big}, b{big}){big} {{",
                      '    if (b === 0n) throw new Error("DivisionByZero");',
                      "    const r = a % b;",
                      "    return r < 0n ? r + (b < 0n ? -b : b) : r;", "  }"])
    if "//" in ops:
        lines.extend([f"  function quotient(a{big}, b{big}){big} {{",
                      "    return (a - remainder(a, b)) / b;", "  }"])
    exports = []
    for i, fn in enumerate(funcs):
        types = [TYPES[t] for t in fn["types"]]
        n = fn["params"]
        params = "".join(f", r{j}{ann(t)}" for j, t in enumerate(types[:n]))
        ret = ann(TYPES[fn["returns"]])
        lines.extend(["", f"  function f{i}(depth{ann('number')}{params}){ret} {{",
                      '    if (depth > 512) throw new Error("CallDepthExceeded");'])
        for j, typ in enumerate(types[n:], n):
            initial = {"boolean": "false", "bigint": "0n", "string": '""'}.get(typ, "[]")
            lines.append(f"    let r{j}{ann(typ)} = {initial};")
        code = fn["code"]
        spans = blocks(code)
        indent = "    "
        if len(spans) > 1:
            lines.extend(["    let pc = 0;", "    for (;;) {", "      switch (pc) {"])
            indent = "          "
        for start, stop in spans:
            if len(spans) > 1:
                lines.append(f"        case {start}:")
            for pc in range(start, stop):
                lines.append(indent + statement(code[pc], pc, types, web))
            if code[stop-1][0] not in (*BRANCHES, "return"):
                lines.append(indent + f"pc = {stop}; continue;")
        if len(spans) > 1:
            lines.extend(['        default: throw new Error("InvalidBlock");', "      }", "    }"])
        lines.append("  }")
        if i >= public:
            continue
        name = string(fn["name"])
        checks = [f"arguments.length !== {n}"]
        copies = []
        for j, typ in enumerate(types[:n]):
            if typ.startswith("readonly "):
                item = typ[9:-2]
                checks.append(f"!Array.isArray(r{j})")
                copies.extend([f"      r{j} = Array.from(r{j});",
                               f'      if (r{j}.some(x => typeof x !== "{item}")) throw new TypeError("InvalidArguments");'])
            else:
                checks.append(f'typeof r{j} !== "{typ}"')
        args = "".join(f", r{j}" for j in range(n))
        result = f"f{i}(0{args})"
        if TYPES[fn["returns"]].startswith("readonly "):
            result = f"Object.freeze({result})"
        exports.extend([f"    [{name}]: function({params[2:]}){ret} {{",
                        '      if (' + " || ".join(checks) + ') throw new TypeError("InvalidArguments");',
                        *copies, f"      return {result};", "    },"])
    entry = string(funcs[program["entry"]]["name"])
    optional = "?: (line: string) => void" if typed else ""
    lines.extend(["", "  return Object.freeze({", *exports, "  });", "}", "",
                  f"export function run(write{optional}){ann('void')} {{",
                  f"  createProgram(write)[{entry}]();", "}"])
    return "\n".join(lines)


def html(program, source=None, params=None):
    js = emit(program, typed=False)
    payload = dict(js=js, ts=emit(program), source=source, ir=program, params=params)
    template = Path(__file__).with_name("web_demo.html").read_text(encoding="utf-8")
    return template.replace("/*PROGRAM_DATA*/", string(payload))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path)
    cli.add_argument("--target", choices=("ts", "js", "html"), default="ts")
    args = cli.parse_args()
    try:
        data = json.loads(args.input.read_text(encoding="utf-8-sig"))
        output = html(data) if args.target == "html" else emit(data, typed=args.target == "ts")
        sys.stdout.buffer.write((output + "\n").encode("utf-8"))
    except (ValueError, OSError, RecursionError) as exc:
        sys.exit(str(exc))
