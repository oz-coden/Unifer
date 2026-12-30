"""Check Unifer's EBNF directly. Python 3.10+, no third-party dependencies."""
from collections import Counter
from functools import cache
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
RULES = {}
LITERALS = set()
PAIRS = {"(": ")", "[": "]", "{": "}"}
BUILTINS = {"ID", "INT", "REAL", "STRING", "RESULT", "DOC", "FBEGIN", "FTEXT", "FEND"}
references = set()


def parse_rule(line):
    """Read a production with nested groups, optionals and repetitions."""
    tokens = re.findall(r'"[^"]*"|[A-Za-z]+|\S', line)
    name, equals = tokens[:2]
    if equals != "=" or name in RULES:
        raise ValueError(line)
    stream = iter(tokens[2:])

    def group(end):
        branches, parts = [], []
        for token in stream:
            if token in ("|", end):
                if not parts:
                    raise ValueError(line)
                branches.append(("seq", tuple(parts)))
                parts = []
                if token == end:
                    return "alt", tuple(branches)
            elif token in PAIRS:
                parts.append((token, group(PAIRS[token])))
            elif token.startswith('"'):
                LITERALS.add(token[1:-1])
                parts.append(("lit", token[1:-1]))
            elif token.isalpha():
                references.add(token)
                parts.append(("ref", token))
            else:
                raise ValueError(line)
        raise ValueError(line)

    RULES[name] = group(";")
    if next(stream, None):
        raise ValueError(line)


for line in (ROOT / "grammar/unifer.ebnf").read_text(encoding="utf-8").splitlines():
    if line.strip():
        parse_rule(line)

unknown = references - RULES.keys() - BUILTINS
if unknown:
    raise ValueError(unknown)

# Keep > as individual tokens. A shift consumes two contiguous tokens.
operators = sorted((s for s in LITERALS if not s.isalpha() and s != ">>"), key=len, reverse=True)
lexer = re.compile(
    r'(?P<skip>\s+)|(?P<end>;[^\r\n]*)|(?P<STRING>"(?:[^"\\\r\n]|\\["\\nrt{}])*")'
    r'|(?P<REAL>[0-9]+(?:\.[0-9]+(?:f32|f64)?|f32|f64))'
    r'|(?P<INT>[0-9]+)|(?P<ID>[a-zA-Z_][a-zA-Z_0-9]*)'
    r'|(?P<op>' + '|'.join(map(re.escape, operators)) + ')'
)


def location(source, i):
    return f"{source.count(chr(10), 0, i)+1}:{i-source.rfind(chr(10), 0, i)}"


fragment = re.compile(r'(?:[^"{}\\\r\n]|\\["\\nrt{}])+')

def tokenize(source):
    # Each frame counts braces in an embedded expression. Zero means text.
    frames = []
    tokens = []
    i = 0
    while i < len(source):
        if frames and frames[-1] == 0:
            if source[i] == '"':
                tokens.append(('"', "FEND", i))
                frames.pop()
                i += 1
            elif source[i] == "{":
                tokens.append(("{", "lit", i))
                frames[-1] = 1
                i += 1
            else:
                text = fragment.match(source, i)
                if not text:
                    raise SyntaxError(f"{location(source, i)} invalid interpolated text")
                tokens.append((text.group(), "FTEXT", i))
                i = text.end()
            continue
        if source.startswith('$"', i):
            frames.append(0)
            tokens.append(('$"', "FBEGIN", i))
            i += 2
            continue
        m = lexer.match(source, i)
        if not m:
            raise SyntaxError(f"{location(source, i)} unknown token {source[i:i+12]!r}")
        word = m.group()
        if frames:
            if "\n" in word or "\r" in word or m.lastgroup == "end":
                raise SyntaxError(f"{location(source, i)} unexpected line end in interpolation")
            if word == "{":
                frames[-1] += 1
            elif word == "}":
                frames[-1] -= 1
        if m.lastgroup == "end":
            # Leading semicolons start comment-only lines, even inside a multiline expression.
            line_start = max(source.rfind("\n", 0, i), source.rfind("\r", 0, i)) + 1
            if source[line_start:i].strip():
                tokens.append((";", "lit", i))
            elif word.startswith(";;"):
                tokens.append((word, "DOC", i))
        elif m.lastgroup != "skip":
            category = "lit" if word in LITERALS else m.lastgroup
            tokens.append((word, category, i))
        i = m.end()

    if frames:
        raise SyntaxError("unclosed interpolation")
    return tokens


def check(source, start="program"):
    tokens = tokenize(source)
    n = len(tokens)
    farthest = 0

    def advance(front, node, allow_result):
        result = Counter()
        for pos, ways in front.items():
            for end, count in match(node, pos, allow_result).items():
                result[end] = min(2, result[end] + ways * count)
        return result

    @cache
    def match(node, pos, allow_result):
        nonlocal farthest
        kind, value = node
        if kind == "ref" and value in RULES:
            if value == "nameUse":
                # Prefer a complete generic call over a comparison plus shift.
                for alternative in RULES[value][1]:
                    ends = match(alternative, pos, allow_result)
                    if ends:
                        return ends
                return {}
            if value == "contract":
                allow_result = True
            elif value == "block":
                allow_result = False
            return match(RULES[value], pos, allow_result)
        if kind in ("lit", "ref"):
            farthest = max(farthest, pos)
            if pos == n:
                return {}
            word, category, offset = tokens[pos]
            if value == ">>":
                if word == ">" and pos+1 < n and tokens[pos+1] == (">", "lit", offset+1):
                    return {pos+2: 1}
                return {}
            if value == "RESULT":
                return {pos+1: 1} if allow_result and word == "return" else {}
            return {pos+1: 1} if value == (word if kind == "lit" else category) else {}
        if kind == "(":
            return match(value, pos, allow_result)
        if kind == "alt":
            counts = Counter()
            for branch in value:
                counts.update(match(branch, pos, allow_result))
            return counts
        current = {pos: 1}
        if kind == "seq":
            for child in value:
                current = advance(current, child, allow_result)
                if not current:
                    break
            return current
        counts = Counter(current)
        while current:
            if kind == "{" and any(i in match(value, i, allow_result) for i in current):
                raise ValueError("empty repetition")
            current = advance(current, value, allow_result)
            counts.update(current)
            if kind == "[":
                break
        return counts

    count = match(("ref", start), 0, False).get(n, 0)
    match.cache_clear()
    if not count:
        offset = tokens[farthest][2] if farthest < n else len(source)
        raise SyntaxError(f"{location(source, offset)} near {source[offset:offset+30]!r}")
    if count > 1:
        raise ValueError("ambiguous derivation")
    return n


def regression():
    valid = [
        "Array<Array<int, 2>> grid() = [[1, 2]];",
        "Result<int, A | B> f() = try read();",
        "int f(int x) = x >> 2;",
        "autoFn compose() = f >> g;",
        "bool between(int x) = 0 < x < 10;",
        "typeOf(x) copy() = x;",
        "U apply<T, U>((T) -> U f, T x) where {effectOf(f)} = f(x);",
        "void f() { auto x = new(3);\nauto g = add(1, _);\n_ = g(4);\n}",
        "int f() = match (x) { Some(y) if y > 0 => y, _ => 0 };",
        "int f() where {} { return 1;\n}",
        "int f() where debug return >= 0 = 2 ** -3 ** 2;",
        'String f() = "; //"; a comment',
        "int f() = 7 // 2;",
        "int f() = a ? b : c ? d : e;",
        "class C { private int n = 1 where n > 0;\n}",
        "void f() { auto a = [...b, ...c];\ng(...a);\n}",
        "void f() { int g(int a) = a;\n_ = g(0);\n}",
        "int f() = 1; 日本語のコメント @",
        "int f() = 1;; old spelling",
        "; comment\nint f() = 1\n  ; between lines\n + 2;",
        "bool f() = a <= b < c <= d;",
        "bool f() = a > b >= c > d;",
        "int g() = f<T>(x);",
        "int g() = f < T > (x);",
        "int g() = f<Array<int>>(x);",
        "int g() = a.f<T, U>(x, y);",
        "int g() = outer(f<A, B>(x));",
        "int g() = a < b >> (c);",
        ';; example\n;; @param x value\nint f(int x) = x; ordinary',
        'int f() = 1;; ordinary',
        'String s() = "{x};";',
        r'String s() = $"\\ \{x\} {a + b};";',
        'String s() = $"{f(";", 1)}";',
        'String s() = $"{match (x) { A => 1, B => 2 }}";',
        'String s() = $"{f($"inner {x}")}";',
        'String s() = String.format("{1}: {0}", a, b);',
        'const int n = twice(3);',
        'bool ok(int n) = n in 0..limit - 1;',
        'void f() {\n foreach (int i in 1..3) {\n print(i);\n }\n}',
        'int f() = g(1, y: 2, z: 3);',
        'void f() {\n auto k = new Knight(strength: 20);\n}',
        'void f() {\n auto g = f(x: _, y: 2);\n}',
    ]
    invalid = [
        "int f() = 1", "int f() { return 1; }",
        "int f() = a > > b;", "Array<Array<int> f() = [];",
        "void f() { where x > 0;\n}", "int f() where {IO,} = 1;",
        "int f() where {} where {} = 1;", "int f() = return;",
        "int f() = 2 ** ;", "void f() { auto (x,) = pair;\n}",
        "int f() = match (x) { _ -> 0 };", "int f() = 1.;",
        "int f() = 1;\ngarbage", "int f() = 1;\n@",
        "bool f() = a < b > c;", "bool f() = a >= b < c;",
        "bool f() = a < b <= c >= d;", "bool f() = a > b > c <= d;",
        "int g() = f<>(x);", "int f() = 1\n; comment",
        "void f() { foreach (int x in xs) print(x);\n}",
        "void f() { auto a = ;\n}", "void f() {",
        ';; orphan',
        'String s() = $"{}";',
        'String s() = $"{x";',
        'String s() = $"x}";',
        'String s() = $"{a + }";',
        'String s() = $"not closed;',
        'int f() = g(x: 1, 2);',
        'int f() = g(x: );',
        'const int n;',
        'bool ok() = x in 1..2..3;',
    ]
    if check("void f() {\n attack(); heal();\n}") != check("void f() {\n attack();\n}"):
        raise AssertionError("text after semicolon was tokenized")
    for source in valid:
        check(source)
    for source in invalid:
        try:
            check(source)
        except SyntaxError:
            continue
        raise AssertionError(f"unexpected acceptance: {source}")
    print(f"{len(RULES)} rules, {len(valid)} positive and {len(invalid)} negative cases passed")


if __name__ == "__main__":
    paths = list(map(Path, sys.argv[1:])) or sorted((ROOT / "examples").glob("*.uf"))
    for path in paths:
        try:
            print(path.name, check(path.read_text(encoding="utf-8")), "tokens")
        except (SyntaxError, ValueError) as exc:
            raise SystemExit(f"{path}: {exc}") from exc
    if not sys.argv[1:]:
        regression()
