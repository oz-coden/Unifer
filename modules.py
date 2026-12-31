"""Resolve a bounded graph of local Unifer sources, retaining their coordinates."""
from bisect import bisect_right
from pathlib import Path
import re

from grammar.parser import Node, check, location
from objects import access, Unsupported

IMPORT = re.compile(r'[ \t]*import[ \t]+"([^"\r\n]+)"[ \t]*;[^\n]*')
START = re.compile(r'[ \t]*import(?=[ \t"])')
SYNTAX = re.compile(r'(\d+):(\d+) (.*)', re.S)


class ModuleError(ValueError):
    def __init__(self, path, line, message):
        self.path, self.line, self.message = path, line, message
        super().__init__(f"{path}:{line}:1: {message}")


class Project:
    """One entry and its imports form a module. Every directory is a package."""
    def __init__(self, entry, buffers=None):
        self.entry = Path(entry).resolve()
        self.buffers = buffers or {}
        self.sources, self.starts, self.edges = {}, [], {}
        self.paths, self.symbols = [], {}
        self.active = []
        self.size = 0
        self.visit(self.entry)
        self.source = '\n'.join(self.sources.values())

    def visit(self, path):
        if path in self.sources:
            return
        if len(self.active) >= 64 or len(self.sources) + len(self.active) >= 256:
            raise ModuleError(path, 1, "module graph too large")
        self.active.append(path)
        try:
            src = self.buffers.get(path)
            if src is None:
                if not path.is_file():
                    raise ModuleError(path, 1, "module not found")
                with path.open(encoding="utf-8-sig") as stream:
                    src = stream.read(4_194_305)
        except (OSError, UnicodeError) as exc:
            raise ModuleError(path, 1, str(exc)) from exc
        self.size += len(src)
        if self.size > 4_194_304:
            raise ModuleError(path, 1, "module sources exceed 4 Mi characters")
        lines = src.split('\n')
        for i, line in enumerate(lines):
            if not line.strip() or line.lstrip().startswith(';'):
                continue
            if not START.match(line):
                break
            m = IMPORT.fullmatch(line)
            if not m:
                raise ModuleError(path, i+1, 'expected import "path.uf";')
            rel = m[1]
            if ('\\' in rel or ':' in rel or '\0' in rel or not rel.endswith('.uf')
                    or rel.startswith('/') or any(p in ('', '.', '..') for p in rel.split('/'))):
                raise ModuleError(path, i+1, 'expected a relative .uf path below this directory')
            child = (path.parent / rel).resolve()
            if not child.is_relative_to(path.parent) or child.suffix != '.uf':
                raise ModuleError(path, i+1, "import outside package tree")
            if child in self.active:
                chain = self.active[self.active.index(child):] + [child]
                raise ModuleError(path, i+1, "cyclic import: " + " -> ".join(p.name for p in chain))
            if child not in self.buffers and not child.is_file():
                raise ModuleError(path, i+1, f"module not found: {rel}")
            self.edges[path, i] = child
            self.visit(child)
            # Keep all code point and UTF-16 positions intact.
            lines[i] = line.replace('import', ';mport', 1)
        self.active.pop()
        text = '\n'.join(lines)
        if path != self.entry:
            try:
                check(text)
            except (SyntaxError, ValueError) as exc:
                m = SYNTAX.match(str(exc))
                raise ModuleError(path, int(m[1]) if m else 1, str(exc)) from exc
        start = self.starts[-1] + len(self.sources[self.paths[-1]]) + 1 if self.paths else 0
        self.starts.append(start)
        self.paths.append(path)
        self.sources[path] = text

    def origin(self, offset):
        i = max(0, bisect_right(self.starts, offset)-1)
        return self.paths[i], offset-self.starts[i]

    def describe(self, offset):
        path, local = self.origin(offset)
        return f"{path}:{location(self.sources[path],local)}"

    def allowed(self, name, offset):
        if name not in self.symbols:
            return True
        path, mode = self.symbols[name]
        here = self.origin(offset)[0]
        return (path == here or mode in ('internal','public') or
                mode == 'package' and path.parent == here.parent)

    def require(self, name, offset):
        if not self.allowed(name, offset):
            path, mode = self.symbols[name]
            raise Unsupported(f"{mode} declaration {name} in {path.name} is not accessible")

    def validate(self, root, vm):
        if len(self.paths) == 1:
            return
        for decl in root.parts:
            item = decl.parts[-1]
            vm.offset = item.offset
            path = self.origin(item.offset)[0]
            mode = access(decl)
            if item.kind == 'constant':
                names = [item.parts[item.parts.index('=')-1]]
            elif item.kind == 'operatorDecl':
                names = ['operator ' + item.parts[2]]
            elif item.kind == 'alias' and item.parts[0] == 'distinct':
                names = [item.parts[2]]
            else:
                names = [item.parts[1]]
            names.extend(v.parts[0] for v in item.all('variant'))
            for name in names:
                if name == 'main' and path != self.entry:
                    raise Unsupported('only the entry file can declare main')
                pair = (path, mode)
                if name in self.symbols and self.symbols[name] != pair:
                    raise Unsupported(f"conflicting module declaration: {name}")
                self.symbols[name] = pair

        def types(node):
            if node.kind in ('namedType', 'pattern'):
                vm.offset = node.offset
                self.require(node.parts[0], node.offset)
            for child in node.parts:
                if isinstance(child, Node):
                    types(child)
        types(root)
