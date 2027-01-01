"""Build an ESM package from explicit Unifer entry-file exports, without running user code."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from diagnostics import Unsupported
from package_manifest import PackageError, read_json, save
from overloads import inputs
import ir_ts
import ir_types
import failure_types as failures
import npm_project
import scalar_ir

OUTPUTS = ("index.mjs", "index.d.mts", "package.json")
MARKER = ".unifer-library"


def boundary(shape):
    """Check that a JS caller can create and consume this public shape."""
    if isinstance(shape, str):
        return shape in ("string", "boolean", "bigint", "IntRange", "Failure", "None", *ir_types.NUMBERS)
    kind, *items = shape
    if kind == "Failures":
        return all(t in failures.LEAVES for t in items)
    return (kind.split(":")[0] in ("Array", "Tuple", "Map", "Set", "Option", "Result")
            and all(map(boundary, items)))


def prepare(vm, *, typed=True):
    project = vm.project
    if not project or not project.library_names:
        raise PackageError("--build-lib needs the entry of a package with library.exports in unifer.json")
    graph = project.packages
    names = project.library_names
    program = scalar_ir.lower(vm, "library", exports=tuple(names.values()))
    effects, bindings = {}, []
    for (name, full), fn in zip(names.items(), program["functions"][:program["public"]], strict=True):
        decl = vm.functions[full]
        vm.offset = decl.offset
        effects[name] = vm.effects[full]
        required = set(effects[name]).intersection({"Network", "FileRead", "FileWrite"})
        if required:
            raise Unsupported(f"library export {name} requires a host for {', '.join(sorted(required))}")
        for t in [*fn["types"][:fn["params"]], fn["returns"]]:
            if t != "void" and not boundary(ir_types.schema(t)):
                raise Unsupported(f"library export {name} cannot expose {t} to JavaScript")
        bindings.append((name, tuple(p.parts[1] for p in inputs(decl))))

    dependencies = {}
    package = project.library["name"]
    for key in project.npm.dependencies(program["functions"]):
        if not graph.npm or key not in graph.npm:
            raise PackageError(f"register npm:{key} in unifer.json before packaging")
        if key == package:
            raise PackageError(f"npm library {key} cannot import itself")
        dependencies[key] = graph.npm[key]["version"]
    manifest = {
        "name": package, "version": graph.manifests[graph.root]["version"],
        "type": "module", "private": True, "files": list(OUTPUTS[:2]),
        "exports": {".": {"types": "./index.d.mts", "import": "./index.mjs"}},
        "types": "./index.d.mts", "dependencies": dependencies,
        "unifer": {"effects": effects},
    }
    source = ir_ts.emit(program, typed=typed, npm=project.npm, library=bindings)
    return manifest, source


def compile_module(source, base, output):
    compiler = shutil.which("tsc")
    if not compiler:
        raise PackageError("--build-lib requires the TypeScript compiler (tsc) on PATH")
    # Resolve imports from the project's managed installation. No install or
    # user npm scripts are run, and only referenced declaration packages apply.
    with TemporaryDirectory(dir=base) as folder:
        tmp = Path(folder)
        (tmp / "index.mts").write_bytes(source.encode("utf-8"))
        args = [compiler, "--strict", "--target", "ES2022", "--module", "NodeNext",
                "--declaration", "--noEmitOnError", "--pretty", "false", "--typeRoots", "types",
                "--outDir", "out", "index.mts"]
        try:
            proc = subprocess.run(args, cwd=tmp, capture_output=True, encoding="utf-8",
                                  errors="replace", timeout=120)
        except subprocess.TimeoutExpired as exc:
            raise PackageError("TypeScript library build timed out") from exc
        if proc.returncode:
            reason = (proc.stdout + proc.stderr).strip()[:2000]
            raise PackageError(f"TypeScript library build failed: {reason}")
        for name in OUTPUTS[:2]:
            shutil.copyfile(tmp / "out" / name, output / name)


def fingerprints(folder):
    return {f: hashlib.sha256((folder / f).read_bytes()).hexdigest() for f in OUTPUTS}


def install(folder, destination):
    """Replace only an empty directory or an intact earlier build, restoring it on failure."""
    backup = folder.parent / "previous"
    if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
        raise PackageError(f"expected a library output directory: {destination}")
    if destination.exists():
        entries = list(destination.iterdir())
        if entries and ({p.name for p in entries} != {*OUTPUTS, MARKER}
                        or any(p.is_symlink() or not p.is_file() for p in entries)
                        or read_json(destination / MARKER) != fingerprints(destination)):
            raise PackageError(f"refusing to overwrite modified or unrelated files in {destination}")
        destination.rename(backup)
    try:
        folder.rename(destination)
    except BaseException:
        if backup.exists():
            backup.rename(destination)
        raise


def build(vm, destination, *, check_only=False):
    manifest, source = prepare(vm)
    if check_only:
        return
    graph = vm.project.packages
    base = None
    if manifest["dependencies"]:
        npm_project.installed(graph.root, graph.npm)
        base = npm_project.location(graph.root)
    destination = Path(destination).absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        output = Path(temp) / "package"
        output.mkdir()
        compile_module(source, base, output)
        # Conditional exports are processed in order. Keep "types" before "import".
        (output / "package.json").write_bytes((json.dumps(manifest, indent=2) + "\n").encode())
        save(output / MARKER, fingerprints(output))
        install(output, destination)
    print(f"{manifest['name']}@{manifest['version']} -> {destination}")
