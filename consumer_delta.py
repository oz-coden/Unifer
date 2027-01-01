"""Compare one frozen application with two real library source trees."""
from copy import copy

import consumer_api
import library_api
import npm_library
from diagnostics import Unsupported
from modules import ModuleError
from package_manifest import PackageError
from packages import Packages, find_root


def substitute(graph, current, previous):
    """Rewire only resolved edges to the selected dependency. Never write a manifest."""
    old = previous.root
    if current == old or old in graph.manifests:
        raise PackageError("select a separate previous library source directory")
    if graph.manifests[current]["name"] != previous.manifests[old]["name"]:
        raise PackageError("previous Unifer package name does not match the checked library")
    if previous.npm:
        raise PackageError("managed npm dependencies must be declared at the project root")
    view = copy(graph)
    view.manifests, view.entries, view.edges, view.names = {}, {}, {}, {}

    def include(src, path, depth):
        name = src.manifests[path]["name"]
        if depth >= 32:
            raise PackageError("package graph too large after substitution")
        if name in view.names:
            if view.names[name] != path:
                raise PackageError(f"conflicting packages named {name} after substitution")
            return
        if len(view.names) >= 128:
            raise PackageError("package graph too large after substitution")
        view.names[name] = path
        view.entries[path] = src.entries[path]
        view.manifests[path] = src.manifests[path]
        view.edges[path] = {}
        for key, child in src.edges[path].items():
            target, dest = (previous, old) if src is graph and child == current else (src, child)
            include(target, dest, depth + 1)
            view.edges[path][key] = dest

    include(graph, graph.root, 0)
    return view


def atoms(diagnostics):
    """Split a single clause's excess set, independent of witness or display wording."""
    for issue in diagnostics:
        for item in issue["items"] or [None]:
            key = (issue["file"], issue["line"], issue["column"], issue["kind"],
                   item if item is not None else issue["message"])
            if len(issue["items"]) < 2:
                yield key, issue
                continue
            if issue["kind"] == "effect-bound":
                message = "Effect exceeds bound: " + item
                hint = "Review this call or the effect bound"
                evidence = [e for e in issue["evidence"] if e["name"] == item]
            else:
                message = "Non-exhaustive match on Result: missing " + item
                hint = "Handle " + item + " without a guard"
                evidence = [e for e in issue["evidence"] if e["name"].startswith("Result<")
                            or item == "Err(" + e["name"] + ")"]
            yield key, dict(issue, items=[item], message=message, hint=hint, evidence=evidence)


def compare(before, after, *, new_only=False):
    old, new = dict(atoms(before["diagnostics"])), dict(atoms(after["diagnostics"]))
    counts = dict(new=0, existing=0, resolved=0, unknown=0)
    current, previous = [], []
    for key, issue in new.items():
        status = "existing" if key in old else "new" if before["complete"] else "unknown"
        counts[status] += 1
        if not new_only or status == "new":
            current.append(dict(issue, status=status))
    for key, issue in old.items():
        if key not in new:
            status = "resolved" if after["complete"] else "unknown"
            counts[status] += 1
            if not new_only:
                previous.append(dict(issue, status=status))
    comparison = dict(previousOk=before["ok"], previousComplete=before["complete"],
                      counts=counts, previousOnly=previous, newOnly=new_only)
    return dict(after, diagnostics=current, comparison=comparison)


def inspect(machine, previous, consumer, *, precision, locked, new_only):
    """The app's lock describes its current dependencies, not the virtual old graph."""
    app = consumer.resolve()
    root = app if app.is_dir() else find_root(app)
    if root is None:
        raise PackageError("--consumer requires an application package")
    graph = Packages(root)
    entry = graph.entries[root] if app.is_dir() else app
    project = machine.project
    target = project.packages.root
    if target == root or graph.entries.get(target) != project.entry:
        raise PackageError("--consumer must import the checked library through pkg:")
    historical = substitute(graph, target, previous.packages)
    buffers = {**project.buffers, **project.original}

    def check(packages, library, locked):
        try:
            vm = machine.from_file(entry, machine.debug, precision=precision,
                                   packages=packages, buffers=buffers)
        except ModuleError as exc:
            if locked:
                raise PackageError(f"cannot verify consumer lock: {exc}") from exc
            problem = dict(file=str(exc.path), line=exc.line, column=1, kind="module-error",
                           items=[], message=exc.message, hint="", evidence=[])
            return dict(entry=str(entry), ok=False, complete=False, diagnostics=[problem])
        buffers.update(vm.project.original)
        return consumer_api.inspect(vm, library, locked=locked)

    after = check(graph, project, locked)
    for path, source in previous.original.items():
        if path in buffers and buffers[path] != source:
            raise PackageError(f"inconsistent shared source: {path}")
        buffers[path] = source
    before = check(historical, previous, False)
    return compare(before, after, new_only=new_only)


def check_update(machine, current, previous_path, consumer, *, precision, locked=False,
                 new_only=False, baseline=None):
    previous = machine.from_file(previous_path, machine.debug, precision=precision,
                                 buffers=machine.project.buffers)
    if not previous.project.library:
        raise PackageError("--previous-lib requires the previous library source package")
    if locked:
        previous.project.packages.verify(previous.project)
    try:
        previous.prepare()
        old = npm_library.describe(previous)[0]["unifer"]["api"]
    except (Unsupported, SyntaxError, ArithmeticError, RecursionError) as exc:
        raise PackageError(f"previous library {previous.project.entry}: {exc}") from exc
    if baseline is not None and old != library_api.load(baseline):
        raise PackageError("previous library source does not match the API baseline")
    report = library_api.compare(old, current)
    report["consumer"] = inspect(machine, previous.project, consumer, precision=precision,
                                 locked=locked, new_only=new_only)
    return report
