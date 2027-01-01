"""Type descriptors and structural relations for the shared serialized IR."""
import re
import failure_types as failures

import ir_library
import ir_numeric

ITEMS = ("int", "bool", "String")
ARRAYS = tuple(f"Array<{item}>" for item in ITEMS)
SETS = tuple(f"Set<{t}>" for t in (*ITEMS, "rat"))
MAPS = tuple(f"Map<{k}, {v}>" for k in ITEMS for v in ITEMS + ARRAYS)
OPTIONS = tuple(f"Option<{t}>" for t in ITEMS + ARRAYS)
GROUPS = tuple(f"Array<{t}>" for t in ARRAYS)


def parts(text):
    """Split a normalized list of types only at top-level commas."""
    depth = start = 0
    out = []
    for i, ch in enumerate(text):
        if ch in "<(":
            depth += 1
        elif ch in ">)":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(text[start:i])
            start = i + 2
    return out + [text[start:]]


def product_type(items, names=()):
    return "(" + ", ".join((names[i] + ": " if names and names[i] else "") + str(t)
                            for i, t in enumerate(items)) + ")"


def slots(t):
    """Only the leading identifier labels a slot, even in a nested tuple."""
    for part in parts(t[1:-1]):
        name, colon, typ = part.partition(": ")
        yield (name, typ) if colon and name.isidentifier() else (None, part)


def fields(t):
    return [typ for _, typ in slots(t)]


def labels(t):
    names = [name for name, _ in slots(t)]
    return names if any(names) else []


def valid_labels(names):
    given = [n for n in names if n is not None]
    return all(isinstance(n, str) and n.isidentifier() for n in given) and len(set(given)) == len(given)


def product(t):
    if not isinstance(t, str) or not (t.startswith("(") and t.endswith(")")):
        return False
    # Walk the whole product iteratively so external IR cannot exhaust the stack.
    pending = [t]
    while pending:
        current = pending.pop()
        names, items = zip(*slots(current))
        if len(items) < 2 or not valid_labels(names) or product_type(items, names) != current:
            return False
        for x in items:
            if x.startswith("(") and x.endswith(")"):
                pending.append(x)
            elif not (x in ITEMS + ARRAYS + OPTIONS + NUMBERS + ir_library.VALUES + ("Array<rat>", "Option<rat>")
                      or class_item(x) or x.startswith("Option<") and x.endswith(">") and class_item(x[7:-1])):
                return False
    return True


def class_item(t):
    """A concrete class element, possibly under one Array wrapper."""
    return isinstance(t, str) and (class_tag(t) or
        t.startswith("Array<") and t.endswith(">") and class_tag(t[6:-1]))


def class_container(t, classes):
    if not isinstance(t, str) or "@" not in t or not (product(t) or array(t) or option(t) or is_result(t)):
        return False

    def known(item):
        if "@" not in item:
            return True
        if item.startswith("@"):
            return item in classes
        if item.startswith("("):
            return all(map(known, fields(item)))
        return all(map(known, parts(item[item.index("<") + 1:-1])))

    return known(t)


JSON_ITEMS = ("Json", "Array<Json>")
RESULT_ITEMS = ITEMS + ARRAYS + JSON_ITEMS


NUMBERS = ir_numeric.KINDS


def result_item(t):
    return (t == "Range" or t in RESULT_ITEMS + NUMBERS + ir_library.VALUES
            or failures.valid(t) or class_item(t) or product(t) or is_result(t))


def is_result(t):
    if not isinstance(t, str) or not t.startswith("Result<"):
        return False
    # Peel nested attempts iteratively. Limit the depth of emitted JS schemas.
    for _ in range(64):
        if not t.endswith(">") or ", " not in t:
            return False
        error = error_type(t)
        if error != "String" and not failures.valid(error):
            return False
        t = primary(t)
        if not t.startswith("Result<"):
            return result_item(t)
    return False


def primary(t):
    return t[7:].rsplit(", ", 1)[0]


def error_type(t):
    return t[:-1].rsplit(", ", 1)[1]


def array(t):
    return t in ("Array<Json>", "Array<rat>", "Array<Array<rat>>") or t in ARRAYS + GROUPS or (isinstance(t, str) and t.startswith("Array<") and t.endswith(">")
                           and (product(t[6:-1]) or class_item(t[6:-1])))


def option(t):
    return t in OPTIONS + ("Option<Json>", "Option<Array<Json>>", "Option<Array<rat>>") or (isinstance(t, str) and t.startswith("Option<") and t.endswith(">")
                            and (t[7:-1] in NUMBERS or product(t[7:-1]) or class_item(t[7:-1])))


def lazy(t):
    return (isinstance(t, str) and t.startswith(("Stream<", "Sequence<")) and t.endswith(">")
            and "@" not in t and array("Array<" + t.split("<", 1)[1]))


def memo(t):
    return isinstance(t, str) and re.fullmatch(r"Memo#[0-9]+[.][0-9]+", t) is not None


def valid(t):
    return isinstance(t, str) and "@" not in t and (is_result(t) or t in NUMBERS + ir_library.VALUES + ir_library.TASKS or t in ("None", "Range", "Json") or failures.valid(t) or t in ITEMS + SETS + MAPS or product(t) or array(t)
            or option(t) or lazy(t) or memo(t))


def schema(t, kinds=None):
    """A small structural descriptor for validating JS and browser arguments."""
    if t.startswith("@"):
        return ["Instance", *(kinds(t) if kinds else [])]
    if memo(t):
        return "Memo"
    if t == "Range":
        return "IntRange"
    if t in ir_library.VALUES:
        return "U" + t
    if t in ir_library.TASKS:
        return "UTask" if t.startswith("Task") else "URunning"
    if t in ("None", "Json", "Failure") + NUMBERS:
        return t
    if failures.valid(t):
        return ["Failures", *failures.runtime_names(t)]
    if t in ITEMS:
        return {"int": "bigint", "bool": "boolean", "String": "string"}[t]
    if product(t):
        kind = "Tuple" + (":" + ",".join(x or "" for x in labels(t)) if labels(t) else "")
        return [kind, *(schema(x, kinds) for x in fields(t))]
    kind, args = t[:-1].split("<", 1)
    return [kind, *(schema(a, kinds) for a in (parts(args) if kind in ("Map", "Result") else [args]))]


def class_tag(name):
    if not name.startswith("@") or len(name) > 1024:
        return False
    full, marker, case = name[1:].partition("$")
    if marker and not all(k.isidentifier() for k in case.split("::")):
        return False
    head, sep, args = full.partition("<")
    if not all(k.isidentifier() for k in head.split("::")):
        return False
    if not sep:
        return True
    depth = 1
    for i, c in enumerate(args):
        if c == "<":
            depth += 1
        elif c == ">":
            depth -= 1
            if depth == 0:
                return i > 0 and i == len(args) - 1
        elif not (c.isalnum() or c in "_ ,()"):
            return False
    return False


def comparable(a, b):
    """Equality of structures reads each runtime value. Assignment is stricter."""
    return ((a in SETS and b in SETS) or (a in MAPS and b in MAPS)
            or any(test(a) and test(b) for test in (array, product, option, is_result, class_tag)))


def accepts(want, got):
    if is_result(want) and is_result(got) and primary(want) == primary(got):
        want, got = error_type(want), error_type(got)
    if failures.valid(want) and failures.valid(got):
        return failures.accepts(want, got)
    return got == "None" and option(want)
