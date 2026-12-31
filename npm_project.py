"""Project-scoped npm dependencies. Only explicit CLI operations invoke npm."""
from pathlib import Path
from contextlib import contextmanager
from copy import deepcopy
import json
import re
import shutil
import subprocess
import tempfile

import npm_bridge
from package_manifest import LOCK, MANIFEST, PackageError, read_json, save, valid_version

HERE = Path(__file__).resolve().parent
DEMO = HERE / "examples/npm" if (HERE / "examples/npm").is_dir() else HERE.parent / "npm"
MARKER = ".unifer-managed"
FLAGS = ["--ignore-scripts", "--no-audit", "--no-fund", "--no-bin-links",
         "--prefer-offline", "--fetch-retries=1", "--lockfile-version=3", "--workspaces=false"]


def registry(specs):
    if not isinstance(specs, dict) or len(specs) > 64:
        raise PackageError("expected up to 64 npm packages")
    result = npm_bridge.Registry()
    for name, spec in specs.items():
        if (not npm_bridge.PACKAGE.fullmatch(name) or len(name) > 214
                or not isinstance(spec, dict) or not valid_version(spec.get("version"))):
            raise PackageError(f"invalid npm dependency: {name}")
        if name in npm_bridge.BUNDLES:
            if set(spec) != {"version"} or spec["version"] != npm_bridge.BUNDLES[name][1]:
                raise PackageError(f"unsupported version or override for npm:{name}")
        else:
            profile = spec.get("bindings")
            if (set(spec) != {"version", "bindings"} or not isinstance(profile, dict)
                    or profile.get("package") != name):
                raise PackageError(f"missing or mismatched npm bindings for {name}")
            try:
                result.register(profile, name)
            except ValueError as exc:
                raise PackageError(str(exc)) from exc
    return result


def versions(specs):
    deps = {key: spec["version"] for key, spec in specs.items()}
    # Generated TS keeps explicit imports. Include matching declarations so
    # a strict TypeScript build works in the managed directory, too.
    for name in specs.keys() & npm_bridge.BUNDLES.keys():
        declaration = read_json(HERE / f"npm_{name}.json")["declarations"]
        package, version = declaration.rsplit("@", 1)
        if package in deps:
            raise PackageError(f"reserved declaration dependency {package}")
        deps[package] = version
    return deps


def location(root):
    parent = root / ".unifer"
    target = parent / "npm"
    if parent.is_symlink() or target.is_symlink() or target.resolve() != target:
        raise PackageError("invalid npm installation path")
    if target.exists():
        marker = target / MARKER
        if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 32 or marker.read_bytes() != b"unifer.npm/1\n":
            raise PackageError("refusing to replace unmanaged .unifer/npm")
    return target


def check_lock(lock, specs):
    entries = lock.get("packages") if isinstance(lock, dict) else None
    if (not isinstance(entries, dict) or lock.get("lockfileVersion") != 3
            or not isinstance(entries.get(""), dict)
            or entries[""].get("dependencies") != versions(specs)):
        raise PackageError("npm lock mismatch")
    for key, value in entries.items():
        if not key:
            continue
        if (not re.fullmatch(r"(?:node_modules/(?:@[\w.-]+/)?[\w.-]+/)*node_modules/(?:@[\w.-]+/)?[\w.-]+", key)
                or any(p in (".", "..") for p in key.split("/"))
                or not isinstance(value, dict) or value.get("link")
                or not str(value.get("resolved", "")).startswith("https://registry.npmjs.org/")
                or not str(value.get("integrity", "")).startswith("sha512-")):
            raise PackageError(f"unsupported npm lock entry: {key}")
    for name, version in versions(specs).items():
        if entries.get("node_modules/" + name, {}).get("version") != version:
            raise PackageError(f"npm lock mismatch for {name}")
    return lock


def installed(root, specs):
    return validate_install(location(root), specs)


def validate_install(target, specs):
    try:
        lock = check_lock(read_json(target / "package-lock.json"), specs)
        for name, version in versions(specs).items():
            base = target / "node_modules" / name
            data = read_json(base / "package.json")
            if (base.resolve() != base or not isinstance(data, dict)
                    or data.get("name") != name or data.get("version") != version):
                raise PackageError(f"unexpected installed npm package {name}")
        return lock
    except PackageError as exc:
        raise PackageError(f"{exc} (run pkg install to restore npm dependencies)") from exc


def execute(args, cwd):
    try:
        proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=180)
    except subprocess.TimeoutExpired as exc:
        raise PackageError(f"{args[0]} timed out") from exc
    if proc.returncode:
        raise PackageError(proc.stderr.strip()[-2000:] or f"{args[0]} failed")
    return proc.stdout


def install(folder, deps, lock=None):
    folder.mkdir()
    save(folder / "package.json", {"private": True, "name": "unifer-managed", "dependencies": deps})
    if lock:
        save(folder / "package-lock.json", lock)
    npm = shutil.which("npm")
    if not npm:
        raise PackageError("npm is required for package installation")
    execute([npm, "ci" if lock else "install", *FLAGS], folder)


def generate(work, stage, name, args):
    base = stage / "node_modules" / name
    meta = read_json(base / "package.json")
    rel = args.types or meta.get("types") or meta.get("typings") or "index.d.ts"
    if not isinstance(rel, str):
        raise PackageError("expected a declaration file path")
    types = (base / rel).resolve()
    if not types.is_relative_to(base) or not types.is_file():
        raise PackageError("missing declaration file inside package, specify --types")
    # Keep the compiler separate from the target package and use the same
    # integrity-pinned TypeScript distribution as the declaration tests.
    compiler = work / "compiler"
    ref = read_json(DEMO / "package-lock.json")["packages"]["node_modules/typescript"].copy()
    ref.pop("dev", None)
    deps = {"typescript": ref["version"]}
    install(compiler, deps, {"name": "unifer-managed", "lockfileVersion": 3,
            "packages": {"": {"name": "unifer-managed", "dependencies": deps}, "node_modules/typescript": ref}})
    shutil.copyfile(DEMO / "bindings.js", compiler / "bindings.js")
    result = execute(["node", "bindings.js", "--package", name, str(types), *args.exports], compiler)
    return json.loads(result)


def change(root, args, load_graph):
    graph = load_graph(root)
    manifest = graph.manifests[root]
    original = deepcopy(manifest)
    specs = manifest.setdefault("npm", {})
    lock = custom = None
    if args.op == "install":
        if not specs:
            raise PackageError("no managed npm dependencies")
        saved = read_json(root / LOCK)
        if not isinstance(saved, dict) or saved.get("packages") != graph.snapshot():
            raise PackageError("dependency lock mismatch")
        lock = check_lock(saved.get("npm"), specs)
    elif args.op == "remove":
        name = args.name[4:]
        if specs.pop(name, None) is None:
            raise PackageError(f"unknown npm dependency {name}")
    else:
        name = args.path[4:]
        name, sep, version = name.rpartition("@") if "@" in name[1:] else (name, "", "")
        if not npm_bridge.PACKAGE.fullmatch(name) or len(name) > 214:
            raise PackageError("invalid npm package name")
        if name in specs:
            raise PackageError(f"already registered npm:{name}")
        if name in npm_bridge.BUNDLES:
            pinned = npm_bridge.BUNDLES[name][1]
            if args.exports or args.types or (sep and version != pinned):
                raise PackageError(f"use npm:{name}@{pinned} with its bundled bindings")
            version = pinned
        else:
            if not valid_version(version) or not args.exports:
                raise PackageError("use npm:NAME@X.Y.Z --exports FUNCTION ...")
            custom = name
        specs[name] = {"version": version}

    target = location(root)
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        work = Path(temp)
        stage, old = work / "npm", work / "previous"
        if specs:
            install(stage, versions(specs), lock)
            resolved = validate_install(stage, specs)
            if lock and resolved != lock:
                raise PackageError("npm changed the dependency lock")
            if custom:
                specs[custom]["bindings"] = generate(work, stage, custom, args)
            (stage / MARKER).write_bytes(b"unifer.npm/1\n")
            (stage / ".gitignore").write_text("*\n", encoding="utf-8")
        load_graph(root, manifest)
        with commit_guard(target.parent):
            commit(root, target, stage, old, original, manifest, args.op)
    print("npm " + args.op + " OK")


def commit(root, target, stage, old, original, manifest, op):
    if read_json(root / MANIFEST) != original or location(root) != target:
        raise PackageError("project changed during npm installation")
    if target.exists():
        target.rename(old)
    try:
        if manifest["npm"]:
            stage.rename(target)
        if op != "install":
            save(root / MANIFEST, manifest)
    except BaseException:
        if manifest["npm"] and not stage.exists():
            target.rename(stage)
        if old.exists():
            old.rename(target)
        raise


@contextmanager
def commit_guard(parent):
    guard = parent / ".npm-write"
    try:
        guard.mkdir()
    except FileExistsError as exc:
        raise PackageError("another npm update is committing") from exc
    try:
        yield
    finally:
        guard.rmdir()
