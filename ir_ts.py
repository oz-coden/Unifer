"""Emit typed or plain ES2020 modules from verified scalar or Web IR."""
import argparse
import json
from pathlib import Path
import sys

from ir_schema import BRANCHES, COMPARE, validate, tail_sites

TYPES = {"int": "bigint", "bool": "boolean", "String": "string", "void": "void"}
TYPES.update({f"Array<{k}>": f"readonly {v}[]" for k, v in TYPES.items() if k != "void"})


def ts_type(shape):
    if isinstance(shape, str):
        return '{readonly tag: "None"}' if shape == "None" else shape
    kind, *args = shape
    if kind == "Failures":
        return " | ".join(map(string, args)) or "never"
    if kind == "Instance":
        return "Instance" if not args else "Instance<" + " | ".join(map(string, args)) + ">"
    body = ", ".join(map(ts_type, args))
    if kind == "Tuple" or kind.startswith("Tuple:"):
        return f"readonly [{body}]"
    if kind == "Array" and isinstance(args[0], str):
        return f"readonly {body}[]"
    prefix = "" if kind in ("Option", "Result", "Stream", "Sequence") else "Readonly"
    return f"{prefix}{kind}<{body}>"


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


def class_statement(op, dst, args, suspended):
    if op == "guard":
        return f"if (!r{args[0]}) throw new Error({string(args[1])});"
    if op == "variantIs":
        value = f"layout(r{args[0]}).kind === {string(args[1])}"
    elif op == "variantField":
        return (f"requireKind(r{args[0]}, [{string(args[1])}]); "
                f"r{dst} = slot(r{args[0]}, {args[2]});")
    elif op == "instance":
        fields = ", ".join(f"r{r}" for r in args[1:])
        value = f"instance({string(args[0])}, [{fields}])"
    elif op == "slot":
        value = f"slot(r{args[0]}, {args[1]})"
    elif op == "replaceFields":
        edits = ", ".join(f"[{i}, r{r}]" for i, r in args[1:])
        value = f"replaceFields(r{args[0]}, [{edits}])"
    elif op == "dispatch":
        receiver, _, table, *params = args
        values = "".join(f", r{r}" for r in (receiver, *params))
        wait = any(i in suspended for i in table.values())
        prefix = "async " if wait else ""
        targets = ", ".join(f"[{string(k)}]: {prefix}() => f{i}(depth + 1{values})" for k, i in table.items())
        value = ("await " if wait else "") + f"dispatch(r{receiver}, {{{targets}}})"
    elif op in ("minInt", "maxInt"):
        cmp = "<" if op == "minInt" else ">"
        values = ", ".join(f"r{r}" for r in args)
        value = f"[{values}].reduce((a, b) => a {cmp} b ? a : b)"
    else:
        raise ValueError("unknown object instruction")
    return (f"r{dst} = " if dst is not None else "") + value + ";"


def pipeline_statement(op, dst, args, raw, funcs, typed):
    import typed_ops
    shape = string(typed_ops.schema(raw[dst])) if dst is not None else None
    dest = f"r{dst} = "
    if op == "memo.new":
        fn, n, cap, *closed = args
        parameters = []
        for i, t in enumerate(funcs[fn]["types"][:n]):
            typ = "Instance" if t.startswith("@") else ts_type(typed_ops.schema(t))
            parameters.append(f"x{i}" + (": " + typ if typed else ""))
        tail = "".join(f", x{i}" for i in range(n)) + "".join(f", r{r}" for r in closed)
        capacity = "256n" if cap is None else f"r{cap}"
        return dest + f"memoizeValue(({', '.join(parameters)}) => f{fn}(depth + 1{tail}), {capacity});"
    if op == "memo.call":
        _, _, cache, *regs = args
        return dest + f"memoCall(r{cache}, [{', '.join(f'r{r}' for r in regs)}]);"
    if op == "lazy":
        value = f"r{args[0]}"
        if raw[args[0]] == "Range":
            value = f"rangeValues({value})"
        return dest + f"pipeline({shape}, () => {value});"
    if op in ("lazy.take", "lazy.drop"):
        return dest + f"limitValues({shape}, r{args[0]}, r{args[1]}, {str(op == 'lazy.take').lower()});"
    if op == "lazy.first":
        return dest + f"lazyFirst(r{args[0]});"
    if op == "lazy.toArray":
        return dest + f"Array.from(iterate(r{args[0]}));"
    fn, src, *closed = args
    tail = "".join(f", r{r}" for r in closed)
    call = f"f{fn}(depth + 1, x{tail})"
    if op == "generate":
        body = f"let x = r{src}; for (;;) {{ yield x; x = {call}; }}"
    elif op == "unfold":
        body = (f"let x = r{src}; for (;;) {{ const pair = {call}; if (pair.tag === 'None') return; "
                "yield pair.value[0]; x = pair.value[1]; }")
    else:
        loop = f"for (const x of iterate(r{src}))"
        if op == "lazy.each":
            return f"{loop} {{ {call}; }}"
        action = {"lazy.map": f"yield {call};", "lazy.flatMap": f"yield* {call};",
                  "lazy.filter": f"if ({call}) yield x;",
                  "lazy.takeWhile": f"if (!{call}) return; yield x;"}[op]
        body = f"{loop} {{ {action} }}"
    return dest + f"pipeline({shape}, function* () {{ {body} }});"


def statement(ins, pc, types, web, npm=None, suspended=(), typed=False, raw=(), funcs=(), targets=()):
    op, dst, *args = ins
    if op == "return":
        return "return;" if dst is None else f"return r{dst};"
    if op == "print":
        show = "formatValue" if web else "String"
        return f"write({show}(r{dst}));"
    if op in ("jump", "loop_back"):
        return f"pc = {dst}; continue;"
    if op in ("if_true", "if_false"):
        yes, no = (dst, pc + 1) if op == "if_true" else (pc + 1, dst)
        return f"pc = r{args[0]} ? {yes} : {no}; continue;"
    if op == "text":
        return f"r{dst} = {string(args[0])};"
    if web:
        import typed_ops
        import web_runtime
        import web_numeric
        import web_std
        if args and (op in web_std.OPS or op in ("round", "floor", "ceil", "array.sorted", "array.sortedDescending", "array.sum", "array.product")):
            expr = web_std.expression(op, args, raw)
            if expr is not None:
                return ("" if dst is None else f"r{dst} = ") + expr + ";"
        if op in typed_ops.LAZY_OPS + typed_ops.LAZY_CALLBACKS + ("memo.new", "memo.call"):
            return pipeline_statement(op, dst, args, raw, funcs, typed)
        if op in typed_ops.PARALLEL:
            method = "map" if op == "parallelMap" else "filter"
            local = web_runtime.callback(method, args)
            fn, seq, *closed = args
            if fn not in targets:
                return f"r{dst} = {local};"
            packed = ", ".join(f"layout(r{r})" if types[r] == "Instance" else f"r{r}" for r in closed)
            flag = "true" if method == "filter" else "false"
            return (f"r{dst} = await parallelValues(r{seq}, {fn}, depth + 1, [{packed}], "
                    f"{flag}, () => {local});")
        if op == "npm":
            # The verifier restricts names, arity and element types. Copy even
            # for non-mutating methods so host code never receives our arrays.
            name, *regs = args
            import npm_bridge
            method = npm.resolve(name)
            params = method.parameters(len(regs))
            def argument(kind, reg):
                if isinstance(kind, npm_bridge.Callback):
                    annotation = ": " + TYPES[kind.argument] if typed else ""
                    shape = string(typed_ops.schema(kind.argument))
                    captures = "".join(f", r{r}" for r in reg[1:])
                    return f"(v{annotation}) => f{reg[0]}(depth + 1, checked(v, {shape}){captures})"
                if isinstance(kind, npm_bridge.Record):
                    props = []
                    for i, (key, typ) in enumerate(kind.fields):
                        item = f"r{reg}[{i}]"
                        if typ == "Array<String>":
                            item = f"Array.from({item})"
                        props.append(f"[{string(key)}]: {item}")
                    return "{" + ", ".join(props) + "}"
                if kind in ("array", "Array<String>"):
                    return f"Array.from(r{reg})"
                return f"npmIndex(r{reg})" if kind == "index?" else f"r{reg}"
            values = ", ".join(argument(k, r) for k, r in zip(params, regs))
            local = npm_bridge.identifier(method.package)
            call = f"{local}.{method.name}({values})"
            if method.promise:
                call = f"await npmPromise({call})"
            if isinstance(method.result, npm_bridge.Record):
                shape = string(typed_ops.schema(method.result.layout()))
                keys = string([name for name, _ in method.result.fields])
                return f"r{dst} = npmRecord({call}, {keys}, {shape});"
            if params[0] != "array":
                return f"r{dst} = checked({call}, {string(typed_ops.schema(method.result))});"
            array = next(t for t in typed_ops.ARRAYS if TYPES[t] == types[regs[0]])
            shape = typed_ops.schema(array)
            if method.result == "option":
                return f"r{dst} = npmOption({call}, {string(shape[1])});"
            return f"r{dst} = checked({call}, {string(shape)});"
        if op == "namedTuple":
            labels = string(",".join(n or "" for n in args[0]))
            items = ", ".join(f"r{r}" for r in args[1:])
            return f"r{dst} = namedTuple({labels}, {items});"
        if op in web_numeric.OPS:
            expr = web_numeric.emit(op, args, raw[dst])
            return f"r{dst} = {expr};"
        if op == "attempt":
            error, captures = typed_ops.attempt_args(args)
            params = "".join(f", r{r}" for r in captures)
            prefix = "await " if args[0] in suspended else ""
            payload = "failure(e)"
            if error != "Failure":
                shape = typed_ops.schema(error)
                payload = f"checked({payload}, {string(shape)})"
                if typed:
                    payload += " as " + ts_type(shape)
            return (f"try {{ r{dst} = ok({prefix}f{args[0]}(depth + 1{params})); }} "
                    f"catch (e) {{ r{dst} = err({payload}); }}")
        if op == "result.failureIs":
            from failure_types import runtime_names
            names = string(runtime_names(args[1]))
            src = f"r{args[0]}"
            return f'r{dst} = {src}.tag === "Err" && {names}.includes({src}.value);'
        if op in typed_ops.CLASS_OPS:
            return class_statement(op, dst, args, suspended)
        if typed_ops.handles(op) or op in COMPARE:
            expr = web_runtime.expression(op, args, types, raw[dst] if dst is not None else None)
            if expr is not None:
                return f"r{dst} = {expr};"
    if op == "const":
        if types[dst] == "boolean":
            value = "true" if args[0] == "1" else "false"
        else:
            value = f'BigInt("{args[0]}")'
    elif op == "call":
        params = "".join(f", r{r}" for r in args[1:])
        value = ("await " if args[0] in suspended else "") + f"f{args[0]}(depth + 1{params})"
    elif op in ("copy", "neg", "not"):
        value = {"copy": "", "neg": "-", "not": "!"}[op] + f"r{args[0]}"
    elif op in ("//", "%"):
        value = f"{'quotient' if op == '//' else 'remainder'}(r{args[0]}, r{args[1]})"
    else:
        symbol = {"==": "===", "!=": "!=="}.get(op, op)
        left = f"r{args[0]}"
        if typed and symbol in ("===", "!==") and types[args[0]] in ("boolean", "string"):
            # TS narrows registers to disjoint literals, even for legal constants.
            left = f"({left} as {types[args[0]]})"
        value = f"{left} {symbol} r{args[1]}"
    return (f"r{dst} = " if dst is not None else "") + value + ";"


def worker_targets(funcs, dialect):
    """Copy only plain data and flat instances whose layouts survive structured clone."""
    import typed_ops
    plain = typed_ops.ITEMS + typed_ops.ARRAYS
    classes = getattr(dialect, "classes", {})
    def portable(t):
        return t in plain or (t in classes and all(
            slot in plain for k in dialect.kinds(t) for slot in classes[k]["slots"]))
    targets = {}
    for fn in funcs:
        for op, _, *args in fn["code"]:
            if op not in typed_ops.PARALLEL:
                continue
            i = args[0]
            target = funcs[i]
            params = target["types"][:target["params"]]
            if (params[0] in typed_ops.ITEMS and target["returns"] in typed_ops.ITEMS
                    and all(map(portable, params[1:]))):
                targets[i] = [j for j, t in enumerate(params[1:]) if t in classes]
    return targets


def library_binding(index, name, parameters, signature, result, async_, typed):
    """A module alias never shadows a runtime helper. TS keeps the source parameter names."""
    if (len(parameters) != len(signature) or name in ("default", "then") or
            any(not p.isascii() or not p.isidentifier() for p in (name, *parameters))):
        raise ValueError("invalid library binding")
    annotation = ""
    if typed:
        reserved = set(("arguments eval this await yield break case catch class const continue debugger "
                        "default delete do else enum export extends false finally for function if import in "
                        "instanceof new null return super switch throw true try typeof var void while with "
                        "implements interface let package private protected public static").split())
        args = ", ".join(("$" if p in reserved else "") + p + ": " + t for p, t in zip(parameters, signature))
        annotation = f": ({args}) => " + (f"Promise<{result}>" if async_ else result)
    return (f"const $fn{index}{annotation} = $api[{string(name)}];\n"
            f"export {{ $fn{index} as {name} }};")


def emit(program, *, typed=True, npm=None, library=None, _worker=None):
    is_library = library is not None
    web = isinstance(program, dict) and program.get("format") == "unifer.web/1"
    if web:
        import typed_ops
        import web_runtime
        import npm_bridge
        npm = npm or npm_bridge.DEFAULT
        dialect = typed_ops.dialect(program, npm)
        validate(program, extension=dialect, library=is_library)
    elif is_library:
        raise ValueError("library output requires typed IR")
    else:
        validate(program)
    classes = program.get("classes", {}) if web else {}
    names = TYPES.copy()
    public_types = {}
    for tag in classes:
        variants = " | ".join(string(k) for k in dialect.kinds(tag)) or "never"
        public_types[tag] = f"Instance<{variants}>"
        names[tag] = "Instance"
    funcs = program["functions"]
    suspended = typed_ops.async_functions(funcs, npm) if web else set()
    if web:
        for fn in funcs[:program.get("public", len(funcs))]:
            if any(typed_ops.memo(t) for t in (*fn["types"][:fn["params"]], fn["returns"])):
                raise ValueError("memo handles are private")
        for fn in funcs:
            for typ in (*fn["types"], fn["returns"]):
                if typ not in names:
                    names[typ] = ts_type(typed_ops.schema(typ))
                    if "@" in typ:
                        public_types[typ] = ts_type(typed_ops.schema(typ, dialect.kinds))
    public = program.get("public") if web else len(funcs)
    if is_library:
        if len(library) != public or len({name for name, _ in library}) != public:
            raise ValueError("inconsistent library exports")
    elif type(public) is not int or not program["entry"] < public <= len(funcs):
        raise ValueError("invalid public function count")
    if len({fn["name"] for fn in funcs}) != len(funcs):
        raise ValueError("duplicate exported name")

    def ann(typ):
        return ": " + typ if typed else ""

    write = ann("(line: string) => void")
    host = f", host{ann('WebHost')} = {{}}" if web else ""
    host_arg = ", host" if web else ""
    ops = {ins[0] for fn in funcs for ins in fn["code"]}
    runtime_api = _worker is None and not is_library
    lines = [f"// Generated from {program['format']}. Importing this module does not run main."]
    if web:
        lines.append(web_runtime.helpers(typed, bool(classes), public=runtime_api, library=is_library,
                                         precision=program.get("precision", 34), ops=ops))
    prefix = "export " if runtime_api else ""
    lines.append(f"{prefix}function createProgram(write{write} = line => console.log(line){host}) {{")
    targets = {}
    if web and _worker is None and "npm" not in ops and ops.intersection(typed_ops.PARALLEL):
        targets = worker_targets(funcs, dialect)
        if targets:
            source = emit(program, typed=False, npm=npm, library=library, _worker=targets)
            lines.insert(0, web_runtime.worker_helpers(typed, string(source)))
    if "npm" in ops:
        lines.insert(0, npm.imports(npm.dependencies(funcs)))
        lines.insert(1, web_runtime.npm_helpers(typed))
    big = ann("bigint")
    if ops.intersection(("//", "%")):
        lines.extend([f"  function remainder(a{big}, b{big}){big} {{",
                      '    if (b === 0n) throw new Error("DivisionByZero");',
                      "    const r = a % b;",
                      "    return r < 0n ? r + (b < 0n ? -b : b) : r;", "  }"])
    if "//" in ops:
        lines.extend([f"  function quotient(a{big}, b{big}){big} {{",
                      "    return (a - remainder(a, b)) / b;", "  }"])
    exports, bindings = [], []
    for i, fn in enumerate(funcs):
        types = [names[t] for t in fn["types"]]
        n = fn["params"]
        params = "".join(f", r{j}{ann(t)}" for j, t in enumerate(types[:n]))
        prefix = "async " if i in suspended else ""
        def returns(t):
            return ann("Promise<" + t + ">" if prefix else t)
        ret = returns(names[fn["returns"]])
        lines.extend(["", f"  {prefix}function f{i}(depth{ann('number')}{params}){ret} {{",
                      '    if (depth > 512) throw new Error("CallDepthExceeded");'])
        tails = tail_sites(fn, i)
        if tails:
            lines.append("    restart: for (;;) {")
        for j, typ in enumerate(types[n:], n):
            # The verifier establishes initialization on every path, including
            # across switch cases where TypeScript cannot follow the program counter.
            declaration = f"!: {typ}" if typed else ""
            lines.append(f"    let r{j}{declaration};")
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
                if pc in tails:
                    args = ", ".join(f"r{r}" for r in code[pc][3:])
                    params = ", ".join(f"r{j}" for j in range(n))
                    if n:
                        lines.append(indent + f"[{params}] = [{args}];")
                    lines.append(indent + "continue restart;")
                else:
                    lines.append(indent + statement(code[pc], pc, types, web, npm, suspended, typed, fn["types"], funcs, targets))
            if code[stop-1][0] not in (*BRANCHES, "return"):
                lines.append(indent + f"pc = {stop}; continue;")
        if len(spans) > 1:
            lines.extend(['        default: throw new Error("InvalidBlock");', "      }", "    }"])
        if tails:
            lines.append("    }")
        lines.append("  }")
        if i >= public:
            continue
        name = string(library[i][0] if is_library else fn["name"])
        signature = [public_types.get(t, names[t]) for t in fn["types"][:n]]
        params = ", ".join(f"r{j}{ann(t)}" for j, t in enumerate(signature))
        result_type = fn["returns"]
        external_result = public_types.get(result_type, names[result_type])
        ret = returns(external_result)
        if is_library:
            bindings.append(library_binding(i, *library[i], signature, external_result, bool(prefix), typed))
        checks = [f"arguments.length !== {n}"]
        copies = []
        natural = fn.get("naturals", [])
        if not isinstance(natural, list) or any(type(j) is not int or not 0 <= j < n or types[j] != "bigint" for j in natural):
            raise ValueError("invalid natural parameter")
        for j, typ in enumerate(types[:n]):
            if typ == "Instance":
                kinds = string(dialect.kinds(fn["types"][j]))
                copies.append(f"      requireKind(r{j}, {kinds});")
            elif web and typ not in ("string", "boolean", "bigint"):
                shape = string(typed_ops.schema(fn["types"][j], getattr(dialect, "kinds", None)))
                copies.append(f"      r{j} = checked(r{j}, {shape});")
            else:
                checks.append(f'typeof r{j} !== "{typ}"')
        checks.extend(f"r{j} < 0n" for j in natural)
        args = "".join(f", r{j}" for j in range(n))
        result = ("await " if prefix else "") + f"f{i}(0{args})"
        if typed and result_type in classes:
            result += " as " + public_types[result_type]
        # Export detached collection snapshots, including arrays inside tuples,
        # options and maps. Freezing the outer array alone leaves class fields mutable.
        if web and result_type not in classes and result_type not in (*typed_ops.ITEMS, "void"):
            shape = typed_ops.schema(result_type, getattr(dialect, "kinds", None))
            result = f"checked({result}, {string(shape)})"
            if typed and result_type in public_types:
                result += " as " + public_types[result_type]
        exports.extend([f"    [{name}]: {prefix}function({params}){ret} {{",
                        '      if (' + " || ".join(checks) + ') throw new TypeError("InvalidArguments");',
                        *copies, f"      return {result};", "    },"])
    if _worker is not None:
        lines.append("  const targets = {")
        for i, instances in _worker.items():
            args = [f"instance(c[{j}].kind, c[{j}].slots)" if j in instances else f"c[{j}]"
                    for j in range(funcs[i]["params"] - 1)]
            inputs = ", ".join(["depth", "x", *args])
            lines.append(f"    {i}: (depth, x, c) => f{i}({inputs}),")
        lines.extend(["  };", "  self.onmessage = ({data}) => {",
                      "    const {id, depth, xs, closed} = data;",
                      "    try { self.postMessage({out: xs.map(x => targets[id](depth, x, closed))}); }",
                      "    catch (e) { self.postMessage({error: e.message}); }",
                      "  };", "}", "createProgram();"])
        return "\n".join(lines)
    lines.extend(["", "  return Object.freeze({", *exports, "  });", "}", ""])
    if is_library:
        return "\n".join([*lines, "const $api = createProgram();", *bindings])
    entry = string(funcs[program["entry"]]["name"])
    optional = "?: (line: string) => void" if typed else ""
    async_entry = program["entry"] in suspended
    run_type = ann("Promise<void>" if async_entry else "void")
    wait = "await " if async_entry else ""
    run = "async function" if async_entry else "function"
    lines.extend([f"export {run} run(write{optional}{host}){run_type} {{",
                  f"  {wait}createProgram(write{host_arg})[{entry}]();", "}"])
    return "\n".join(lines)


def html(program, source=None, params=None, *, npm_root=None, npm=None):
    js = emit(program, typed=False, npm=npm)
    payload = dict(js=js, ts=emit(program, npm=npm), source=source, ir=program, params=params)
    if program["format"] == "unifer.web/1":
        import typed_ops
        import npm_bridge
        npm = npm or npm_bridge.DEFAULT
        deps = npm.dependencies(program["functions"])
        if deps:
            if npm_root is None:
                raise ValueError("npm project directory required to build offline HTML")
            runtime = "".join(npm_bridge.browser_bundle(npm_root, pkg) for pkg in deps)
            payload["worker"] = runtime + js.removeprefix(npm.imports(deps))
            payload["packages"] = {pkg: npm_bridge.BUNDLES[pkg][1] for pkg in deps}
        payload["shapes"] = {t: typed_ops.schema(t) for fn in program["functions"][:program["public"]]
                             for t in fn["types"][:fn["params"]] if t not in program.get("classes", {})}
    template = Path(__file__).with_name("web_demo.html").read_text(encoding="utf-8")
    return template.replace("/*PROGRAM_DATA*/", string(payload))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path)
    cli.add_argument("--target", choices=("ts", "js", "html"), default="ts")
    cli.add_argument("--npm-bindings", action="append", type=Path, default=[])
    args = cli.parse_args()
    try:
        data = json.loads(args.input.read_text(encoding="utf-8-sig"))
        npm = None
        if args.npm_bindings:
            import npm_bridge
            npm = npm_bridge.Registry(args.npm_bindings)
        output = (html(data, npm_root=args.input.parent, npm=npm) if args.target == "html"
                  else emit(data, typed=args.target == "ts", npm=npm))
        sys.stdout.buffer.write((output + "\n").encode("utf-8"))
    except (ValueError, OSError, RecursionError) as exc:
        sys.exit(str(exc))
