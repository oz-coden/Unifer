"""Check Unifer's EBNF directly. Python 3.10+, no third-party dependencies."""
from collections import Counter
from functools import cache
from pathlib import Path
import re
from dataclasses import dataclass

ROOT = Path(__file__).resolve().parents[1]
RULES = {}
LITERALS = set()
PAIRS = {"(": ")", "[": "]", "{": "}"}
BUILTINS = {"ID", "QID", "INT", "REAL", "STRING", "RESULT", "DOC", "FBEGIN", "FTEXT", "FEND"}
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
    r'|(?P<REAL>[0-9]+(?:\.[0-9]+(?:f32|f64|r|f)?|f32|f64|r|f)(?![a-zA-Z_0-9]))'
    r'|(?P<QID>[a-zA-Z_][a-zA-Z_0-9]*(?:::[a-zA-Z_][a-zA-Z_0-9]*)+)'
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


@dataclass
class Node:
    kind: str
    parts: list
    offset: int

    def all(self, kind):
        return [p for p in self.parts if isinstance(p, Node) and p.kind == kind]

    def get(self, kind):
        return next(iter(self.all(kind)), None)

    def words(self):
        for p in self.parts:
            if isinstance(p, Node):
                yield from p.words()
            else:
                yield p


def context(rule, allowed):
    if rule == "contract":
        return True
    return False if rule == "block" else allowed


def check(source, start="program", *, tree=False):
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
            allow_result = context(value, allow_result)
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
    if not count:
        offset = tokens[farthest][2] if farthest < n else len(source)
        raise SyntaxError(f"{location(source, offset)} near {source[offset:offset+30]!r}")
    if count > 1:
        raise ValueError("ambiguous derivation")
    # Replay only the unique complete derivation, using the cached end positions.
    def build(node, pos, end, allowed):
        kind, value = node
        if kind == "ref" and value in RULES:
            allowed = context(value, allowed)
            children = build(RULES[value], pos, end, allowed)
            return [Node(value, children, tokens[pos][2] if pos < n else len(source))]
        if kind in ("ref", "lit"):
            return [value if kind == "lit" else tokens[pos][0]]
        if kind == "alt":
            child = next(c for c in value if end in match(c, pos, allowed))
            return build(child, pos, end, allowed)
        if kind in ("(", "["):
            return [] if pos == end and kind == "[" else build(value, pos, end, allowed)
        # Backtrack through one sequence or through repeated occurrences.
        previous = {}
        if kind == "seq":
            positions = {pos}
            for i, child in enumerate(value):
                after = set()
                for a in positions:
                    for b in match(child, a, allowed):
                        if b <= end:
                            after.add(b)
                            previous[i, b] = a
                positions = after
            path = []
            for i in reversed(range(len(value))):
                a = previous[i, end]
                path.append((value[i], a, end))
                end = a
        else:
            pending = [pos]
            while pending:
                a = pending.pop()
                for b in match(value, a, allowed):
                    if b <= end and b not in previous:
                        previous[b] = a
                        pending.append(b)
            path = []
            while end != pos:
                path.append((value, previous[end], end))
                end = previous[end]
        return [item for child, a, b in reversed(path) for item in build(child, a, b, allowed)]

    result = build(("ref", start), 0, n, False)[0] if tree else n
    match.cache_clear()
    return result
