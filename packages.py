"""Exact-version Unifer packages with explicit, opt-in npm installation."""
import argparse
import hashlib
from pathlib import Path
from package_manifest import (STD, MODULES, MANIFEST, LOCK, PackageError, read_json, save,
                              relative, valid_name, valid_version)


class Packages:
    def __init__(self, root, override=None):
        self.root = root.resolve()
        self.manifests, self.entries, self.edges, self.names = {}, {}, {}, {}
        self.library = self.npm = self.registry = None
        self.visit(self.root, [], override)

    def visit(self, path, stack, override=None):
        if path in stack:
            raise PackageError("cyclic package dependency: " + " -> ".join(
                self.manifests[p]["name"] for p in stack + [path]))
        if path in self.manifests:
            return
        if len(stack) >= 32 or len(self.manifests) >= 128:
            raise PackageError("package graph too large")
        m = read_json(path / MANIFEST) if override is None else override
        if (not isinstance(m, dict) or set(m) - {"npm", "library"} != {"name", "version", "entry", "dependencies"}
                or not valid_name(m["name"]) or not valid_version(m["version"])
                or not isinstance(m["dependencies"], dict)):
            raise PackageError(f"invalid {path / MANIFEST}")
        if "library" in m:
            import npm_bridge
            spec = m["library"]
            if (not isinstance(spec, dict) or set(spec) != {"name", "exports"}
                    or not isinstance(spec["name"], str) or len(spec["name"]) > 214
                    or not npm_bridge.PACKAGE.fullmatch(spec["name"])
                    or spec["name"] in ("node_modules", "favicon.ico")):
                raise PackageError(f"{path / MANIFEST}: invalid npm library name or fields")
            names = spec["exports"]
            if not isinstance(names, list) or not names:
                raise PackageError(f"{path / MANIFEST}: library.exports must be a nonempty array")
            seen = set()
            for symbol in names:
                if (not isinstance(symbol, str) or not symbol.isascii() or not symbol.isidentifier()
                        or symbol in ("main", "then", "default")):
                    raise PackageError(f"{path / MANIFEST}: invalid library export {symbol!r}")
                if symbol in seen:
                    raise PackageError(f"{path / MANIFEST}: duplicate library export {symbol}")
                seen.add(symbol)
            if path == self.root:
                self.library = spec
        if "npm" in m:
            if path != self.root and m["npm"]:
                raise PackageError("managed npm dependencies must be declared at the project root")
            import npm_project
            registry = npm_project.registry(m["npm"])
            if path == self.root:
                self.npm, self.registry = m["npm"], registry
        name = m["name"]
        if name in self.names:
            raise PackageError(f"conflicting packages named {name}")
        entry = relative(path, path, m["entry"])
        if entry.suffix != ".uf" or not entry.is_file():
            raise PackageError(f"invalid package entry: {entry}")
        self.names[name] = path
        self.manifests[path], self.entries[path] = m, entry
        self.edges[path] = {}
        for key, spec in sorted(m["dependencies"].items()):
            if (not valid_name(key) or not isinstance(spec, dict) or set(spec) != {"path", "version"}
                    or not valid_version(spec["version"])):
                raise PackageError(f"invalid dependency {key} in {name}")
            child = relative(self.root, path, spec["path"])
            self.visit(child, stack + [path])
            target = self.manifests[child]
            if (key, spec["version"]) != (target["name"], target["version"]):
                raise PackageError(f"{name} requires {key}@{spec['version']}, found "
                                   f"{target['name']}@{target['version']}")
            self.edges[path][key] = child
        if self.owner(entry) != path:
            raise PackageError(f"entry crosses package boundary: {entry}")

    def owner(self, path):
        return next((d for d in path.parents if d in self.manifests), None)

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): m for p, m in self.manifests.items()}

    def lock(self, project):
        files = {}
        def digest(text):
            return hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()
        files["std:core"] = digest((STD / "core.uf").read_text(encoding="utf-8"))
        for path, source in project.original.items():
            if path.is_relative_to(STD):
                key = "std:" + path.stem
            elif self.owner(path) != self.root:
                key = path.relative_to(self.root).as_posix()
            else:
                continue
            files[key] = digest(source)
        result = {"format": 1, "packages": self.snapshot(), "sha256": files}
        if self.npm:
            import npm_project
            result["npm"] = npm_project.installed(self.root, self.npm)
        return result

    def verify(self, project):
        if read_json(self.root / LOCK) != self.lock(project):
            raise PackageError("dependency lock mismatch: review changes before running pkg lock")


def find_root(entry):
    return next((p for p in entry.parents if (p / MANIFEST).is_file()), None)


def command(argv, machine):
    cli = argparse.ArgumentParser(prog="unifer.py pkg")
    cli.add_argument("--project", type=Path, default=Path.cwd())
    sub = cli.add_subparsers(dest="op", required=True)
    init = sub.add_parser("init")
    init.add_argument("name")
    init.add_argument("--lib", action="store_true")
    add = sub.add_parser("add")
    add.add_argument("path", help="local path, npm:lodash, npm:validator or npm:NAME@X.Y.Z")
    add.add_argument("--exports", nargs="+", help="selected exports of a custom npm package")
    add.add_argument("--types", help="declaration file relative to the npm package")
    sub.add_parser("install", help="restore managed npm dependencies from unifer.lock.json")
    sub.add_parser("remove").add_argument("name")
    for op in ("tree", "lock", "verify"):
        sub.add_parser(op)
    args = cli.parse_args(argv)
    root = args.project.resolve()
    path = root / MANIFEST
    if args.op == "init":
        if not valid_name(args.name):
            raise PackageError("expected a package identifier other than std or npm")
        root.mkdir(parents=True, exist_ok=True)
        entry = root / ("lib.uf" if args.lib else "main.uf")
        if path.exists() or path.is_symlink() or entry.is_symlink():
            raise PackageError("existing manifest or symlink")
        created = not entry.exists()
        if created:
            with entry.open("x", encoding="utf-8") as out:
                if args.lib:
                    out.write(f"namespace {args.name};\n\npublic int identity(int value) = value;\n")
                else:
                    out.write('void main() {\n    println("Hello, Unifer!");\n}\n')
        m = dict(name=args.name, version="0.1.0", entry=entry.name, dependencies={})
        if args.lib and created:
            m["library"] = {"name": args.name.lower(), "exports": ["identity"]}
        Packages(root, m)
        save(path, m)
        print(path)
        return
    if (args.op == "install" or (args.op == "add" and args.path.startswith("npm:"))
            or (args.op == "remove" and args.name.startswith("npm:"))):
        import npm_project
        return npm_project.change(root, args, Packages)
    if args.op == "add" and (args.exports or args.types):
        raise PackageError("--exports and --types require npm:NAME@X.Y.Z")
    if args.op in ("add", "remove"):
        m = read_json(path)
        if not isinstance(m, dict) or not isinstance(m.get("dependencies"), dict):
            raise PackageError("invalid manifest")
        deps = m["dependencies"]
        if args.op == "add":
            child = relative(root, root, Path(args.path).as_posix())
            other = read_json(child / MANIFEST)
            if not isinstance(other, dict) or not valid_name(other.get("name")):
                raise PackageError("invalid dependency manifest")
            key = other["name"]
            rel = child.relative_to(root).as_posix()
            if key in deps and (not isinstance(deps[key], dict) or deps[key].get("path") != rel):
                raise PackageError(f"{key} already registered at a different path")
            deps[key] = dict(path=rel, version=other.get("version"))
        elif deps.pop(args.name, None) is None:
            raise PackageError(f"unknown dependency {args.name}")
        Packages(root, m)
        save(path, m)
        print(path)
        return
    graph = Packages(root)
    if args.op == "tree":
        for p, m in graph.manifests.items():
            print(f"{m['name']}@{m['version']} ({p.relative_to(root).as_posix()}) -> "
                  + ", ".join(graph.edges[p]))
        for name, spec in sorted((graph.npm or {}).items()):
            print(f"npm:{name}@{spec['version']} ({len(graph.registry.packages[name])} exports)")
        return
    vm = machine.from_file(graph.entries[root], packages=graph)
    if args.op == "verify":
        graph.verify(vm.project)
    vm.run(check_only=True)
    if args.op == "lock":
        save(root / LOCK, graph.lock(vm.project))
    print(f"{args.op} OK")
