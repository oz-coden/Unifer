"""Embed the build Python's Unicode case mappings only when referenced."""
from functools import lru_cache


@lru_cache(maxsize=2)
def tables(upper):
    rows, classes = [], []
    convert = str.upper if upper else str.lower
    for cp in range(0x110000):
        ch = chr(cp)
        changed = convert(ch)
        if changed != ch:
            data = changed.encode("utf-8")
            rows.append('{%d,%d,"%s"}' % (cp, len(data), ''.join(f'\\{x:03o}' for x in data)))
        if not upper:
            # Final_Sigma depends on cased neighbors, skipping case-ignorable
            # characters. Ask the same Unicode implementation used by the VM.
            if ("AΣ" + ch).lower()[1] == "σ":
                kind = 1
            elif ("AΣ" + ch + "A").lower()[1] == "σ":
                kind = 2
            else:
                continue
            if classes and classes[-1][1] == cp - 1 and classes[-1][2] == kind:
                classes[-1][1] = cp
            else:
                classes.append([cp, cp, kind])
    return ",\n".join(rows), ",\n".join("{%d,%d,%d}" % tuple(row) for row in classes)


def emit(operations):
    if not operations.intersection(("lower", "upper")):
        return ""
    lower, classes = tables(False) if "lower" in operations else ("{0,0,0}", "{0,0,0}")
    upper = tables(True)[0] if "upper" in operations else "{0,0,0}"
    return RUNTIME.replace("LOWER_ROWS", lower).replace("UPPER_ROWS", upper).replace("CASE_CLASSES", classes)


RUNTIME = r'''
struct Mapping { unsigned cp, size; const char *replacement; };
static const struct Mapping lower_rows[] = {LOWER_ROWS};
static const struct Mapping upper_rows[] = {UPPER_ROWS};
static const struct { unsigned lo, hi, kind; } case_classes[] = {CASE_CLASSES};
static unsigned case_class(unsigned cp) {
    size_t lo=0, hi=sizeof case_classes/sizeof *case_classes;
    while (lo < hi) {
        size_t mid = lo+(hi-lo)/2;
        if (cp < case_classes[mid].lo) hi=mid;
        else if (cp > case_classes[mid].hi) lo=mid+1;
        else return case_classes[mid].kind;
    }
    return 0;
}
static V change_case(V s, int upper) {
    const struct Mapping *table = upper ? upper_rows : lower_rows;
    size_t count = upper ? sizeof upper_rows/sizeof *table : sizeof lower_rows/sizeof *table;
    V out = fresh(TEXT);
    int preceded = 0;
    for (size_t i=0; i<s->n;) {
        size_t start = i;
        unsigned cp = codepoint(s,&i);
        if (!upper && cp == 0x3a3 && preceded) {
            unsigned after = 0;
            for (size_t j=i; j<s->n;) {
                after = case_class(codepoint(s,&j));
                if (after != 2) break;
            }
            if (after != 1) { literal(out,"\317\202"); continue; }
        }
        if (!upper) {
            unsigned kind = case_class(cp);
            if (kind != 2) preceded = kind == 1;
        }
        size_t lo=0, hi=count;
        while (lo<hi) {
            size_t mid = lo+(hi-lo)/2;
            if (table[mid].cp < cp) lo=mid+1;
            else hi=mid;
        }
        if (lo<count && table[lo].cp == cp && table[lo].size)
            append(out,table[lo].replacement,table[lo].size);
        else append(out,s->bytes+start,i-start);
    }
    return out;
}
'''

@lru_cache(maxsize=1)
def quoted_text():
    """Compact non-ASCII intervals for repr-style quoting in containers."""
    ranges = []
    for cp in range(128, 0x110000):
        if chr(cp).isprintable():
            continue
        if ranges and ranges[-1][1] + 1 == cp:
            ranges[-1][1] = cp
        else:
            ranges.append([cp, cp])
    return QUOTING.replace("RANGES", ",\n".join("{%d,%d}" % tuple(x) for x in ranges))


QUOTING = """
static int escaped_scalar(unsigned cp) {
    static const struct { unsigned lo, hi; } data[] = {RANGES};
    size_t lo = 0, hi = sizeof data/sizeof *data;
    while (lo < hi) {
        size_t mid = lo + (hi - lo)/2;
        if (cp < data[mid].lo) hi = mid;
        else if (cp > data[mid].hi) lo = mid + 1;
        else return 1;
    }
    return 0;
}
"""
