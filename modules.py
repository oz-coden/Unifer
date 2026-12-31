"""Resolve a bounded graph of local Unifer sources, retaining their coordinates."""
from bisect import bisect_right
from pathlib import Path
import re

from grammar.parser import LITERALS, check, location
from packages import STD, MODULES, Packages, find_root
from package_manifest import MANIFEST, PackageError
from namespaces import bind, slot
import npm_bridge
from diagnostics import StaticError, Unsupported
from objects import access

IDENT = r'[a-zA-Z_][a-zA-Z_0-9]*'
NAMESPACE = re.compile(rf'[ \t]*namespace[ \t]+({IDENT}(?:::{IDENT})*)[ \t]*;[^\n]*')
IMPORT = re.compile(rf'[ \t]*import[ \t]+"([^"\r\n]+)"(?:[ \t]+as[ \t]+({IDENT}))?[ \t]*;[^\n]*')
NPM_IMPORT = re.compile(rf'[ \t]*import[ \t]+npm::({IDENT})(?:[ \t]+as[ \t]+({IDENT}))?[ \t]*;[^\n]*')
USE = re.compile(rf'[ \t]*use[ \t]+({IDENT}(?:::{IDENT})*)(?:\.|::)([^;]+);[^\n]*')
SELECTION = re.compile(rf'({IDENT})(?:[ \t]+as[ \t]+({IDENT}))?')
START = re.compile(r'[ \t]*import(?=[ \t"])')
SYNTAX = re.compile(r'(\d+):(\d+) (.*)', re.S)


class ModuleError(ValueError):
    def __init__(self, path, line, message):
        self.path, self.line, self.message = path, line, message
        super().__init__(f"{path}:{line}:1: {message}")


class Project:
    """One entry and its imports form a module. Every directory is a package."""
    @classmethod
    def untitled(cls, source):
        # An unsaved buffer may resolve bundled standard modules and virtual npm imports.
        path = Path("untitled.uf").absolute()
        return cls(path, {path: source}, memory=True)

    def __init__(self, entry, buffers=None, packages=None, *, memory=False, npm=npm_bridge.DEFAULT):
        self.npm = npm
        self.memory = memory
        self.entry = entry if memory else Path(entry).resolve()
        self.packages = packages
        if not memory and self.entry.is_dir():
            self.packages = Packages(self.entry)
            self.entry = self.packages.entries[self.entry]
        if not memory and not self.packages and (root := find_root(self.entry)):
            self.packages = Packages(root)
        if self.packages and self.packages.npm is not None:
            if npm is not npm_bridge.DEFAULT:
                raise ModuleError(self.entry, 1, "--npm-bindings conflicts with managed npm dependencies")
            self.npm = self.packages.registry
        self.library = None
        self.library_names = {}
        if self.packages and self.entry == self.packages.entries[self.packages.root]:
            self.library = self.packages.library
        self.buffers = buffers or {}
        self.original, self.owners, self.namespaces = {}, {}, {}
        self.aliases, self.imports, self.headers = {}, {}, {}
        self.uses, self.use_sites = {}, {}
        self.module_args = set()
        self.resolved, self.declared, self.exports = {}, {}, {}
        self.owners_by_ns = {}
        self.sources, self.starts, self.edges = {}, [], {}
        self.paths, self.symbols = [], {}
        self.active = []
        self.size = 0
        self.visit(self.entry, self.packages.root if self.packages else self.entry.parent)
        self.source = '\n'.join(self.sources.values())

    def target(self, path, line, rel, owner):
        if rel.startswith("std:"):
            name = rel[4:]
            if name not in MODULES:
                raise ModuleError(path, line, f"unknown standard module {name}")
            return STD / (name + ".uf"), STD
        if rel.startswith("pkg:"):
            name = rel[4:]
            if not self.packages or name not in self.packages.edges.get(owner, {}):
                raise ModuleError(path, line, f"undeclared dependency {name}")
            child = self.packages.edges[owner][name]
            return self.packages.entries[child], child
        if ('\\' in rel or ':' in rel or '\0' in rel or not rel.endswith('.uf')
                or rel.startswith('/') or any(p in ('', '.', '..') for p in rel.split('/'))):
            raise ModuleError(path, line, 'expected a relative .uf path below this directory')
        child = (path.parent / rel).resolve()
        if not child.is_relative_to(path.parent) or child.suffix != '.uf':
            raise ModuleError(path, line, "import outside package tree")
        if owner != STD and (self.packages and self.packages.owner(child) != owner or
                             find_root(child) != find_root(path)):
            raise ModuleError(path, line, "use pkg: to cross a package boundary")
        return child, owner

    def accessible_exports(self, path, ns):
        for name, (src, mode, kind) in self.exports.get(ns, {}).items():
            same = self.owners[path] == self.owners[src]
            if mode == "public" or same and (mode == "internal" or
                    mode == "package" and path.parent == src.parent):
                yield name, kind

    def use(self, path, number, match):
        prefix, spec = match.groups()
        ns = self.aliases[path].get(prefix, prefix)
        if ns not in self.imports[path]:
            raise ModuleError(path, number, f"namespace {prefix} is not imported")
        available = dict(self.accessible_exports(path, ns))
        spec = spec.strip()
        if spec == "*":
            choices = [(name, name) for name in available]
        else:
            parts = spec[1:-1].split(",") if spec.startswith("{") and spec.endswith("}") else [spec]
            choices = []
            for part in parts:
                selected = SELECTION.fullmatch(part.strip())
                if not selected:
                    raise ModuleError(path, number, "invalid use selection")
                choices.append((selected[1], selected[2] or selected[1]))
        for name, alias in choices:
            if name not in available:
                raise ModuleError(path, number, f"unknown or inaccessible {prefix}::{name}")
            if alias in LITERALS or alias in ("main", "readText", "writeText", "fetchText"):
                raise ModuleError(path, number, f"reserved use name {alias}")
            full = ns + "::" + name
            if alias in self.aliases[path] or self.uses[path].setdefault(alias, full) != full:
                raise ModuleError(path, number, f"ambiguous use name {alias}, specify as")
            self.use_sites[path, alias] = number

    def visit(self, path, owner):
        if path in self.sources:
            if owner != self.owners[path]:
                raise ModuleError(path, 1, "inconsistent package owner")
            return
        self.owners[path] = owner
        self.aliases[path], self.imports[path] = {}, set()
        self.headers[path] = 0
        self.uses[path] = {}
        selections = []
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
        self.original[path] = src
        ns = ""
        lines = src.split('\n')
        for i, line in enumerate(lines):
            if not line.strip() or line.lstrip().startswith(';'):
                continue
            if match := NAMESPACE.fullmatch(line):
                if self.headers[path]:
                    raise ModuleError(path, i+1, "namespace must precede imports and declarations")
                ns = match[1]
                self.headers[path] = i+1
                lines[i] = line.replace("namespace", ";amespace", 1)
                continue
            if match := USE.fullmatch(line):
                selections.append((i+1, match))
                self.headers[path] = i+1
                lines[i] = line.replace("use", ";se", 1)
                continue
            if not START.match(line):
                break
            if selections:
                raise ModuleError(path, i+1, "imports must precede use declarations")
            npm = NPM_IMPORT.fullmatch(line)
            m = IMPORT.fullmatch(line)
            if npm or (m and m[1].startswith("npm:")):
                name, alias = (npm[1], npm[2]) if npm else (m[1][4:], m[2])
                if self.packages and self.packages.npm is not None and name not in self.packages.npm:
                    raise ModuleError(path, i+1, f"undeclared npm package {name}, use pkg add npm:{name}")
                if name not in self.npm.packages:
                    raise ModuleError(path, i+1, f"unsupported npm package {name}")
                alias = alias or name
                if not re.fullmatch(IDENT, alias) or alias in self.aliases[path] or alias in LITERALS:
                    raise ModuleError(path, i+1, f"invalid or duplicate npm alias {alias}")
                target = "npm::" + name
                self.imports[path].add(target)
                self.aliases[path][alias] = target
                self.exports.setdefault(target, {k: (path, "public", "function") for k in self.npm.packages[name]})
                self.headers[path] = i+1
                lines[i] = line.replace("import", ";mport", 1)
                continue
            if not m:
                raise ModuleError(path, i+1, 'expected import "path.uf";')
            if self.memory and not m.group(1).startswith("std:"):
                raise ModuleError(path, i+1, "save the file before importing local modules")
            rel, alias = m.groups()
            child, child_owner = self.target(path, i+1, rel, owner)
            if child in self.active:
                chain = self.active[self.active.index(child):] + [child]
                raise ModuleError(path, i+1, "cyclic import: " + " -> ".join(p.name for p in chain))
            if child not in self.buffers and not child.is_file():
                raise ModuleError(path, i+1, f"module not found: {rel}")
            self.edges[path, i] = child
            self.visit(child, child_owner)
            self.headers[path] = i+1
            target = self.namespaces[child]
            if target:
                self.imports[path].add(target)
            if not alias and rel.startswith("std:"):
                alias = rel[4:]
            if alias:
                if not target or alias in self.aliases[path]:
                    raise ModuleError(path, i+1, "alias requires a namespace and a unique name")
                self.aliases[path][alias] = target
            # Keep all code point and UTF-16 positions intact.
            lines[i] = line.replace('import', ';mport', 1)
        if ns.split("::")[0] == "npm":
            raise ModuleError(path, 1, "reserved namespace npm")
        if ns.split("::")[0] == "std" and owner != STD and not path.is_relative_to(STD):
            raise ModuleError(path, 1, "reserved namespace std")
        if self.packages and owner not in (STD, self.packages.root):
            name = self.packages.manifests[owner]["name"]
            if ns.split("::")[0] != name or (path == self.packages.entries[owner] and ns != name):
                raise ModuleError(path, 1, f"dependency must use namespace {name}")
        if ns and self.owners_by_ns.setdefault(ns, owner) != owner:
            raise ModuleError(path, 1, f"namespace {ns} belongs to another package")
        for alias, target in self.aliases[path].items():
            if alias == ns or (alias in self.imports[path] and alias != target):
                raise ModuleError(path, 1, f"ambiguous alias {alias}")
        self.namespaces[path] = ns
        for number, match in selections:
            self.use(path, number, match)
        self.active.pop()
        text = '\n'.join(lines)
        if path != self.entry:
            try:
                root = check(text, tree=True)
                if ns:
                    exports = self.exports.setdefault(ns, {})
                    for d in root.parts:
                        item = d.parts[-1]
                        if item.kind != "operatorDecl":
                            for node in [item] + item.all("variant"):
                                name = node.parts[0 if node.kind == "variant" else slot(node)]
                                exports[name] = (path, access(d), node.kind)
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
        if name in self.npm.calls:
            return name.rsplit("::", 1)[0] in self.imports[self.origin(offset)[0]]
        if name not in self.symbols:
            return True
        path, mode = self.symbols[name]
        here = self.origin(offset)[0]
        if path == here:
            return True
        same = self.owners[path] == self.owners[here]
        if not same:
            return mode == "public" and self.namespaces[path] in self.imports[here]
        return mode in ("internal", "public") or mode == "package" and path.parent == here.parent

    def require(self, name, offset):
        if not self.allowed(name, offset):
            path, mode = self.symbols[name]
            raise Unsupported(f"{mode} declaration {name} in {path.name} is not accessible")

    def library_functions(self, vm):
        """Map the explicitly exported entry-file names to resolved functions."""
        namespace = self.namespaces[self.entry]
        names = {}
        for name in self.library["exports"]:
            full = namespace + "::" + name if namespace else name
            fn = vm.functions.get(full)
            if fn is None or self.origin(fn.offset)[0] != self.entry:
                path = self.packages.root / MANIFEST
                raise PackageError(f"{path}: library.exports: {name} is not a function of {self.entry.name}")
            if self.symbols[full][1] != "public":
                vm.offset = fn.offset
                raise StaticError(f"library export {name} must be public")
            if len(vm.groups[full]) != 1 or fn.get("typeParams"):
                vm.offset = fn.offset
                raise StaticError(f"library export {name} needs a single concrete signature")
            names[name] = full
        return names

    def validate(self, root, vm):
        if self.library or len(self.paths) > 1 or self.namespaces[self.entry] or self.imports[self.entry] or "::" in self.source:
            bind(self, root, vm)
