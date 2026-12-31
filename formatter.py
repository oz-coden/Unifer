"""Token-preserving source formatting shared by the CLI and editor."""
import argparse
from pathlib import Path
import re
import sys

from grammar.parser import check, tokenize
from modules import IMPORT, NAMESPACE, NPM_IMPORT, USE


def header(line):
    return any(rule.fullmatch(line) for rule in (IMPORT, NAMESPACE, NPM_IMPORT, USE))


def validate(source):
    # Project directives are parsed by the module loader before the grammar.
    # Keep those lines opaque without resolving any paths or npm dependencies.
    lines = source.split("\n")
    for i, line in enumerate(lines):
        if header(line):
            lines[i] = ""
        elif line.strip() and not line.lstrip().startswith(";"):
            break
    check("\n".join(lines))


def separator(prev, word, before):
    if word in (')', ']', ',', ';', ':', '.', '..') or prev in ('(', '[', '.', '..'):
        return ''
    if word == '}' and prev == '{':
        return ''
    if word in ('(', '[') and prev in ('auto', 'imm', 'mut', 'if', 'foreach', 'match', '=', 'return', '=>', '->', 'where', 'try'):
        return ' '
    if word in ('(', '[') and (re.fullmatch(r'\w+(?:::\w+)*', prev) or prev in (')', ']', '>')):
        return ''
    if prev == '!' or prev in ('-', '+') and before in ('', '(', '[', '=', ',', 'return', ':', '*', '/'):
        return ''
    return ' '


def formatted(source, tokens, options):
    indent = ' ' * max(1, min(16, options.get('tabSize', 4))) if options.get('insertSpaces', True) else '\t'
    lines, depth, index, start = [], 0, 0, 0
    last = ""
    ternary = []
    for raw in re.findall(r'[^\r\n]*(?:\r\n?|\n|$)', source):
        stop = start + len(raw)
        line = raw.rstrip('\r\n')
        eol = raw[len(line):]
        parts = []
        while index < len(tokens) and tokens[index][2] < stop:
            parts.append(tokens[index])
            index += 1
        if header(line):
            lines.append(raw)
            start = stop
            continue
        closing = 0
        for word, kind, _ in parts:
            if word not in ('}', ']', ')'):
                break
            closing += 1
        continuation = 0
        if parts and parts[0][1] != "DOC":
            if parts[0][0] in (".", "=", "where", "&&", "||", "=>"):
                continuation = 1
            if last in ("=", "=>", "?", ":", "&&", "||", "+", "-", "*", "/"):
                continuation = 2 if last in ("?", ":") else 1
        out = indent * max(0, depth - closing + continuation)
        before = prev = ''
        end = start
        interpolation = 0
        for word, kind, at in parts:
            if prev:
                if word == ":" and ternary and ternary[-1] == depth and not interpolation:
                    out += " "
                elif interpolation or prev in ('<', '>') or word in ('<', '>'):
                    out += source[end:at]
                else:
                    out += separator(prev, word, before)
            out += word
            if kind == 'FBEGIN':
                interpolation += 1
            elif kind == 'FEND':
                interpolation -= 1
            elif not interpolation and kind == 'lit':
                depth += int(word in ('{','[','(')) - int(word in ('}',']',')'))
                if word == "?":
                    ternary.append(depth)
                elif word == ":" and ternary and ternary[-1] == depth:
                    ternary.pop()
            if kind != "DOC":
                last = word
            before, prev = prev, word
            end = at + len(word)
        # Everything after a semicolon belongs to the comment, including whitespace.
        tail = source[end:start+len(line)]
        out += tail if parts else tail.lstrip(' \t')
        lines.append((out if line.strip() else '') + eol)
        start = stop
    result = ''.join(lines)
    if source == result:
        return source
    lexemes = lambda seq: [(w, k) for w, k, _ in seq]
    try:
        if lexemes(tokens) != lexemes(tokenize(result)):
            return source
        validate(result)
    except (ValueError, SyntaxError, RecursionError):
        return source
    return result


def format_source(source, width=4):
    validate(source)
    return formatted(source, tokenize(source), {"tabSize": width})


def command(argv):
    parser = argparse.ArgumentParser(prog="unifer fmt", description=__doc__)
    parser.add_argument("files", nargs="+", help="UTF-8 sources or - for stdin")
    parser.add_argument("--indent", type=int, choices=range(1, 17), default=4)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="print changed paths and exit 1")
    mode.add_argument("--write", action="store_true", help="update files in place")
    args = parser.parse_args(argv)
    if len(args.files) > 1 and not (args.check or args.write):
        parser.error("multiple files require --check or --write")
    if "-" in args.files and (args.write or len(args.files) != 1):
        parser.error("stdin requires a single source and cannot use --write")
    changed = {}
    try:
        for name in args.files:
            raw = sys.stdin.buffer.read() if name == "-" else Path(name).read_bytes()
            bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
            result = bom + format_source(raw.decode("utf-8-sig"), args.indent).encode("utf-8")
            if result != raw:
                changed[name] = result
            if not (args.check or args.write):
                sys.stdout.buffer.write(result)
        for name, data in changed.items():
            if args.write:
                Path(name).write_bytes(data)
            elif args.check:
                print(name)
    except (ValueError, SyntaxError, RecursionError, OSError) as exc:
        print(f"{name}: {exc}", file=sys.stderr)
        return 2
    return int(args.check and bool(changed))
