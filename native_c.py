"""C99/GMP code generation for a checked subset of the shared typed IR."""
from pathlib import Path
from native_runner import run

from ir_schema import BRANCHES, COMPARE, tail_sites, validate
from diagnostics import Unsupported
import typed_ops
import failure_types as failures

MATH = {"+": "ADD", "-": "SUB", "*": "MUL", "/": "DIV", "**": "POW",
        "//": "QUOT", "%": "MOD", "gcd": "GCD", "lcm": "LCM"}
GROUPS = {"groupBy": "GROUP_BY", "countBy": "COUNT_BY", "sumOf": "SUM_OF",
          "uniqueBy": "UNIQUE_BY", "array.unique": "UNIQUE_BY", "array.frequencies": "COUNT_BY"}
TRANSFORMS = {
    "map": "MAP_ITEMS", "mapIndexed": "INDEXED", "filter": "FILTER", "flatMap": "FLAT",
    "fold": "FOLD", "scan": "SCAN", "all": "ALL", "any": "ANY", "count": "COUNT",
    "partition": "PARTITION", "takeWhile": "TAKE_WHILE", "dropWhile": "DROP_WHILE",
    "find": "FIND", "sortedBy": "SORT_ASC", "sortedByDescending": "SORT_DESC",
}


def literal(s):
    # Octal bytes avoid compiler-dependent source encodings, trigraphs and NUL truncation.
    return '"' + ''.join(f'\\{byte:03o}' for byte in s.encode('utf-8')) + '"'


def vector(items):
    return "(V[]){" + ", ".join(items) + "}" if items else "NULL"


def reg(i):
    return f"r[{i}]"


def args(indices):
    return vector(list(map(reg, indices)))


def compare(op, x, y):
    if op in ("==", "===", "!=", "!=="):
        return f"boolean({'!' if op[0]=='!' else ''}equal({x},{y},{int(len(op)==3)}))"
    return f"boolean(compare({x},{y}) {COMPARE[op]} 0)"


def failure_test(value, typ):
    return " || ".join(f"!strcmp({value},{literal(name)})" for name in failures.runtime_names(typ)) or "0"


def expression(op, a, typ, tags):
    """Build an owned value in v. No instruction overwrites a borrowed operand."""
    x, y, z = [reg(i) for i in (a + [None]*3)[:3]]
    if op == "const":
        return f"v = boolean({a[0]});" if typ == "bool" else f'v = number(INT,"{a[0]}");'
    if op == "text":
        return f'v = text({literal(a[0])},{len(a[0].encode("utf-8"))});'
    if op == "num":
        return f'v = number(RAT,"{a[1]}/{a[2]}");'
    if op == "shift":
        return f'v = shift_integer({y},{z},{int(a[0] == "<<")});'
    if op in ("ratArray", "ratRows"):
        return f'v = rational_items({x},{int(op == "ratRows")});'
    if op == "truncateNumber":
        return f"v = integer(0); mpz_tdiv_q(NUM(v),NUM({x}),DEN({x}));"
    if op in ("intText", "toIntOrNone"):
        return f"v = parse_integer({x},{int(op == 'intText')});"
    if op == "convertNumber":
        return f"v = rational({y});"
    if op in ("numberTest", "numberOp"):
        return expression(a[0],a[1:],typ,tags)
    if op in MATH:
        return f"v = mathop({MATH[op]},{typ.upper()},{x},{y});"
    if op in COMPARE:
        return f"v = {compare(op,x,y)};"
    if op in ("abs", "neg", "numberNeg"):
        return f'v = unary({x},{int(op == "abs")});'
    if op == "not":
        return f"v = boolean(!{x}->id);"
    if op == "copy":
        return f"v = retain({x});"
    if op in ("display", "toString", "factorial", "chars"):
        name = "display" if op == "toString" else op
        return f"v = {name}({x});"
    if op == "concat":
        return "v = fresh(TEXT); " + " ".join(
            f"append(v,{reg(i)}->bytes,{reg(i)}->n);" for i in a)
    if op == "call":
        return f"v = f{a[0]}(depth+1,{args(a[1:])});"
    if op == "attempt":
        error, captures = typed_ops.attempt_args(a)
        check = "" if error == "Failure" else (
            f'if (fault && !({failure_test("fault", error)})) fatal("UnexpectedFailure");\n')
        return (f"v = f{a[0]}(depth+1,{args(captures)});\n{check}"
                "if (fault) { v = wrap(ERR,text(fault,strlen(fault))); fault = NULL; }\n"
                "else v = wrap(OK,v);")
    if op == "result.failureIs":
        item = f"{x}->items[0]"
        test = " || ".join(
            f"({item}->n == {len(name)} && !memcmp({item}->bytes,{literal(name)},{len(name)}))"
            for name in failures.runtime_names(a[1]))
        return f"v = boolean({x}->kind == ERR && ({test}));"
    if op == "instance":
        return f"v = group(OBJECT,{tags[a[0]]},{literal(a[0])},{len(a)-1},{args(a[1:])});"
    if op == "namedTuple":
        labels = literal(",".join(n or "" for n in a[0]))
        return f"v = group(TUPLE,0,{labels},{len(a)-1},{args(a[1:])});"
    if op == "tuple":
        return f"v = group(TUPLE,0,NULL,{len(a)},{args(a)});"
    if op == "dispatch":
        calls = args([a[0],*a[3:]])
        arms = [f"case {tags[tag]}: v = f{i}(depth+1,{calls}); break;" for tag,i in a[2].items()]
        return "\n".join([f"switch ({x}->id) {{", *arms, 'default: fatal("InvalidDispatch");', '}'])
    if op == "variantIs":
        return f"v = boolean({x}->id == {tags[a[1]]});"
    if op == "variantField":
        return f'if ({x}->id != {tags[a[1]]}) fatal("InvalidVariant");\nv = field({x},{a[2]});'
    if op in ("slot", "field"):
        return f"v = field({x},{a[1]});"
    if op == "replaceFields":
        lines = [f"v = group(OBJECT,{x}->id,{x}->name,{x}->n,{x}->items);"]
        for slot,i in a[1:]:
            lines.append(f"store(&v->items[{slot}],retain({reg(i)}));")
        return "\n".join(lines)
    if op in ("minInt","maxInt","minNumber","maxNumber"):
        sign = "<" if op.startswith("min") else ">"
        return "\n".join([f"v = retain({x});"] + [
            f"if (compare({reg(i)},v) {sign} 0) store(&v,retain({reg(i)}));" for i in a[1:]])
    return collection_expression(op, a, typ, x, y, z)


def collection_expression(op, a, typ, x, y, z):
    if op == "none":
        return "v = fresh(NONE);"
    if op == "some":
        return f"v = wrap(SOME,retain({x}));"
    if op in ("isNone","isSome","result.isOk","result.isErr"):
        tag = {"isNone":"NONE","isSome":"SOME","result.isOk":"OK","result.isErr":"ERR"}[op]
        return f"v = boolean({x}->kind == {tag});"
    if op in ("unwrap","result.okValue","result.errValue"):
        tag = {"unwrap":"SOME","result.okValue":"OK","result.errValue":"ERR"}[op]
        return f'if ({x}->kind != {tag}) fatal("InvalidVariant");\nv = field({x},0);'
    if op in ("orElse","result.orElse"):
        tag = "OK" if op.startswith("result") else "SOME"
        return f"v = {x}->kind == {tag} ? field({x},0) : retain({y});"
    if op in typed_ops.OPTION_CALLBACKS + typed_ops.RESULT_CALLBACKS:
        tag = "SOME" if op.startswith("option.") else "ERR" if op == "result.mapError" else "OK"
        params = vector([y+"->items[0]",*map(reg,a[2:])])
        lines = [f"if ({y}->kind != {tag}) v = retain({y});", "else {",
                 f"    v = f{a[0]}(depth+1,{params});"]
        if op == "option.filter":
            lines.append(f"    if (!fault) store(&v,v->id ? retain({y}) : fresh(NONE));")
        elif not op.endswith(".flatMap"):
            lines.append(f"    if (!fault) v = wrap({tag},v);")
        return "\n".join(lines+["}"])
    if op in ("newSet", "newMap"):
        kind = "MAP" if op == "newMap" else "SET"
        items = y if len(a) == 2 else "NULL"
        return f"v = collection({kind},{items},NULL);"
    if op in ("add", "put", "remove"):
        if op == "remove":
            return f"v = collection({x}->kind,{x},{y});"
        value = z if op == "put" else "NULL"
        return f"v = collection({x}->kind,{x},NULL); insert(v,{y},{value});"
    if op == "get":
        return f"v = map_get({x},{y});"
    if op in ("keys", "values"):
        return f'v = project({x},{int(op == "values")});'
    if op in ("entries", "toArray"):
        return f"v = slice({x},0,{x}->n);"
    if op in ("union", "intersection", "difference"):
        method = {"union":"UNION_SET", "intersection":"INTERSECT", "difference":"DIFFERENCE"}[op]
        return f"v = combine({x},{y},{method});"
    if op == "sumOf" and typ == "rat":
        return f"v = aggregate(SUM_RAT,{y},f{a[0]},depth,{len(a)-2},{args(a[2:])});"
    if op in GROUPS:
        if op.startswith("array."):
            return f"v = aggregate({GROUPS[op]},{x},NULL,depth,0,NULL);"
        return f"v = aggregate({GROUPS[op]},{y},f{a[0]},depth,{len(a)-2},{args(a[2:])});"
    if op in ("array.sorted", "array.sortedDescending"):
        order = "SORT_ASC" if op == "array.sorted" else "SORT_DESC"
        return f"v = transform({order},NULL,depth,{x},NULL,0,NULL);"
    if op in TRANSFORMS:
        seeded = op in ("fold","scan")
        closed = a[3:] if seeded else a[2:]
        return (f"v = transform({TRANSFORMS[op]},f{a[0]},depth,{y},"
                f"{z if seeded else 'NULL'},{len(closed)},{args(closed)});")
    if op == "array":
        return "\n".join(["v = fresh(ARRAY);"] + [
            f"extend(v,{reg(i)},0,{reg(i)}->n);" if spread else f"push(v,{reg(i)});"
            for spread,i in a[1:]])
    if op in ("index","array.get"):
        return f'v = get_index({x},{y},{int(op == "array.get")});'
    if op in ("array.first","array.last"):
        index = "0" if op == "array.first" else x+"->n-1"
        return f"v = {x}->n ? wrap(SOME,field({x},{index})) : fresh(NONE);"
    if op in ("size","array.length","array.size"):
        return f"v = integer((long){x}->n);"
    if op in ("array.isEmpty","isEmpty"):
        return f"v = boolean(!{x}->n);"
    if op == "length":
        return f"v = chars({x}); store(&v,integer((long)v->n));"
    if op in ("array.append","array.prepend","array.concat"):
        extra = f"extend(v,{y},0,{y}->n);" if op == "array.concat" else f"push(v,{y});"
        base = f"extend(v,{x},0,{x}->n);"
        return "v = fresh(ARRAY); " + (extra+base if op == "array.prepend" else base+extra)
    if op in ("array.updated","array.updatedAll"):
        return f'v = updated({x},{y},{z},{int(op == "array.updatedAll")});'
    if op in ("array.take","array.drop","array.slice"):
        n = x+"->n"
        start, end = "0", n
        if op == "array.slice":
            start, end = f"position({y},{n},1)", f"position({z},{n},1)"
        elif op == "array.take":
            end = f"count_arg({y},{n})"
        else:
            start = f"count_arg({y},{n})"
        return f"v = slice({x},{start},{end});"
    if op in ("array.contains","contains","in"):
        return f"v = boolean(contains({y},{x}));" if op == "in" else f"v = boolean(contains({x},{y}));"
    if op in ("range.size","range.length"):
        return f"v = range_length({x});"
    if op == "range.sum":
        return f"v = range_sum({x});"
    if op == "range.contains":
        return f"v = boolean(in_range({x},{y}));"
    if op == "range.isEmpty":
        return f"v = range_length({x}); store(&v,boolean(!mpq_sgn(v->q)));"
    if op in ("range.step","range.reversed"):
        factor = y if op == "range.step" else "NULL"
        return f"v = reslice({x},{factor});"
    if op == "range.toArray":
        return f"v = range_array({x});"
    if op == "..":
        return f"v = make_range({x},{y});"
    if op == "lazy":
        return f"v = retain({x});"
    if op == "lazy.each":
        return f"v = each(f{a[0]},depth,{y},{len(a)-2},{args(a[2:])});"
    if op in ("array.sum","array.product"):
        opid, start = ("ADD",0) if op == "array.sum" else ("MUL",1)
        return (f'v = number({typ.upper()},"{start}"); for (size_t j=0; j<{x}->n; j++) '
                f"store(&v,mathop({opid},{typ.upper()},v,{x}->items[j]));")
    if op in ("array.chunked","array.windowed"):
        chunk = op == "array.chunked"
        step = y if chunk else z if len(a) == 3 else "NULL"
        return f"v = windows({x},{y},{step},{int(not chunk)});"
    if op == "array.zip":
        return f"v = zip_values({x},{y});"
    if op == "array.unzip":
        return f"v = unzip_values({x});"
    return text_expression(op, a, x, y, z)


def text_expression(op, a, x, y, z):
    if op == "format":
        return f"v = format_text({x},{len(a)-1},{args(a[1:])});"
    if op == "join":
        return f"v = join_text({x},{y});"
    if op in ("lower","upper"):
        return f'v = change_case({x},{int(op == "upper")});'
    if op in ("split","lines"):
        sep = y if op == "split" else "NULL"
        return f"v = split_text({x},{sep});"
    if op == "replace":
        return f"v = replace_all({x},{y},{z});"
    if op in ("startsWith","endsWith"):
        return f'v = affix({x},{y},{int(op == "endsWith")});'
    if op == "indexOf":
        return f"v = text_position({x},{y});"
    if op == "readText":
        return f"v = read_text({x});"
    if op == "writeText":
        return f"v = write_text({x},{y});"
    if op == "trim":
        return f"v = trim({x});"
    if op == "replaceFirst":
        return f"v = replace_first({x},{y},{z});"
    if op in ("substring","replaceRange"):
        replacement = reg(a[3]) if op == "replaceRange" else "NULL"
        return f"v = subtext({x},{y},{z},{replacement});"
    if op in ("repeat","padStart","padEnd"):
        fill = "NULL" if op == "repeat" else z
        return f'v = fill_text({x},{y},{fill},{int(op == "padStart")});'
    raise Unsupported(f"native C99 does not support {op}")


def function(i, fn, tags):
    n, types, code = fn["params"], fn["types"], fn["code"]
    tails = tail_sites(fn,i)
    labels = {ins[1] for ins in code if ins[0] in BRANCHES}
    if tails:
        labels.add(0)
    size = max(1,len(types)+(n if tails else 0))
    lines = [f"V f{i}(unsigned depth, V const *a) {{", '    if (depth > 512) fatal("CallDepthExceeded");',
             ("    V r[" + str(size) + "] = {NULL};" if size <= 128 else
              f'    V *r = calloc({size},sizeof(V)); if (!r) fatal("OutOfMemory");'),
             "    V v = NULL, result = NULL;",
             "    (void)a; (void)v;"]
    for j in range(n):
        lines.append(f"    r[{j}] = retain(a[{j}]);")
    for pc, (op,d,*a) in enumerate(code):
        if pc in labels:
            lines.append(f"L{pc}:")
        if pc in tails:
            for j, source in enumerate(a[1:]):
                lines.append(f"    store(&r[{len(types)+j}],retain({reg(source)}));")
            for j in range(n):
                lines.append(f"    store(&r[{j}],r[{len(types)+j}]); r[{len(types)+j}] = NULL;")
            lines.append("    goto L0;")
        elif op == "return":
            if d is not None:
                lines.append(f"    result = retain({reg(d)});")
            lines.append("    goto done;")
        elif op in ("jump","loop_back"):
            lines.append(f"    goto L{d};")
        elif op in ("if_true","if_false"):
            lines.append(f'    if ({"!" if op == "if_false" else ""}{reg(a[0])}->id) goto L{d};')
        elif op == "print":
            lines.append(f"    print_value({reg(d)});")
        elif op in ("guard", "assert", "assertEqual"):
            condition = f"equal({reg(a[0])},{reg(a[1])},0)" if op == "assertEqual" else f"{reg(a[0])}->id"
            failure = a[1] if op == "guard" else "AssertionError"
            lines.append(f"    if (!{condition}) {{ fail({literal(failure)}); goto done; }}")
        else:
            typ = types[d] if d is not None else "void"
            if typ in ("real", "f32", "f64"):
                raise Unsupported(f"native C99 does not support {typ}")
            body = expression(op,a,typ,tags)
            lines.extend("    "+s for s in body.splitlines())
            lines.append("    if (fault) { release(v); goto done; }")
            lines.append("    release(v);" if d is None else f"    store(&{reg(d)},v);")
    lines.extend(["done:",f"    for (size_t j=0; j<{size}; j++) release(r[j]);"])
    if size > 128:
        lines.append("    free(r);")
    lines.extend(["    return result;", "}"])
    return "\n".join(lines)


def reachable(funcs, entry):
    """Only main is externally visible in an executable. Keep every dynamic target."""
    seen, pending = set(), [entry]
    while pending:
        i = pending.pop()
        if i in seen:
            continue
        seen.add(i)
        for op, _, *a in funcs[i]["code"]:
            if op == "dispatch":
                pending.extend(a[2].values())
            elif (op in TRANSFORMS or (op in GROUPS and not op.startswith("array."))
                  or op in ("call", "attempt", "lazy.each")
                  or op in typed_ops.OPTION_CALLBACKS + typed_ops.RESULT_CALLBACKS):
                pending.append(a[0])
    return sorted(seen)


def emit(program):
    validate(program, extension=typed_ops.dialect(program))
    funcs = program["functions"]
    tags = {tag:i+1 for i,tag in enumerate(program.get("classes",{}))}
    runtime = Path(__file__).with_name("native_runtime.h").read_text(encoding="utf-8")
    used = reachable(funcs, program["entry"])
    import native_case
    ops = {ins[0] for i in used for ins in funcs[i]["code"]}
    runtime += native_case.quoted_text() + native_case.emit(ops)
    if ops.intersection(("intText", "toIntOrNone")):
        from numeric import decimal_zeros
        zeros = decimal_zeros() if "intText" in ops else (48,)
        parser = Path(__file__).with_name("native_integer.h").read_text(encoding="utf-8")
        runtime += parser.replace("DECIMAL_ZEROS", ", ".join(map(str, zeros)))
    main = "int main(void) {"
    if ops.intersection(("readText","writeText")):
        runtime = "#define _POSIX_C_SOURCE 200809L\n" + runtime
        runtime += Path(__file__).with_name("native_files.h").read_text(encoding="utf-8")
        main = "int main(int argc, char **argv) {\n    configure_files(argc,argv);"
    lines = [runtime, *(f"V f{i}(unsigned, V const *);" for i in used)]
    for i in used:
        fn = funcs[i]
        try:
            lines.append(function(i,fn,tags))
        except Unsupported as exc:
            raise Unsupported(f"{exc} in {fn['name']}") from exc
    lines.extend([main,f"    release(f{program['entry']}(0,NULL));",
                  "#ifdef UNIFER_CHECK_VALUES", '    if (live_values) fatal("LiveValues");', "#endif",
                  "    if (fault) fatal(fault);","    return 0;","}"])
    return "\n".join(lines)
