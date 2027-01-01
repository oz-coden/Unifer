"""Check one consumer against the actual Unifer sources of a library update."""
import re

from contract_review import Issue, Review
from diagnostics import Unsupported
from frontend import check_effects
from grammar.parser import check, location
from modules import SYNTAX
from package_manifest import PackageError


def position(project, offset):
    path, local = project.origin(offset)
    line, column = map(int, location(project.sources[path], local).split(":"))
    return dict(file=str(path), line=line, column=column)


def record(project, issue):
    # A captured formal's raw offset includes all preceding dependencies.
    # Localize it before comparing two independently assembled syntax trees.
    def localize(text):
        return re.sub(r"(effectOf\(\w+@)(\d+)\)",
                      lambda m: m[1] + project.describe(int(m[2])) + ")", text)

    evidence = [dict(name=localize(name), steps=[dict(position(project, step.offset), label=step.label)
                                      for step in path]) for name, path in issue.evidence]
    return dict(position(project, issue.offset), kind=issue.kind, message=localize(issue.message) if issue.kind == "effect-bound" else issue.message,
                items=list(map(localize, issue.items)), hint=issue.hint, evidence=evidence)


def inspect(vm, library, *, locked=False):
    project = vm.project
    graph = project.packages
    root = library.packages.root
    if (not graph or graph.root == root or graph.entries.get(root) != library.entry
            or library.entry not in project.paths):
        raise PackageError("--consumer must import the checked library through pkg:")
    if graph.manifests[root] != library.packages.manifests[root]:
        raise PackageError("library manifest changed during API inspection")
    if locked:
        graph.verify(project)
    review = Review(vm.source)
    complete = False
    try:
        tree = check(vm.source, tree=True)
        check_effects(vm.resolve(tree, review=review))
        complete = True
    except SyntaxError as exc:
        match = SYNTAX.match(str(exc))
        at = 0
        if match:
            at = sum(len(x) + 1 for x in vm.source.split("\n")[:int(match[1])-1]) + int(match[2])-1
        review.add(Issue(at, "syntax-error", match[3] if match else str(exc), (), ""))
    except (Unsupported, ValueError, ArithmeticError, RecursionError) as exc:
        review.add(Issue(vm.offset, "check-error", str(exc), (), "", getattr(exc, "evidence", ())))
    diagnostics = [record(project, issue) for issue in review.ordered()]
    return dict(entry=str(project.entry), ok=complete and not diagnostics,
                complete=complete, diagnostics=diagnostics)


def describe(result):
    def at(item):
        return f"{item['file']}:{item['line']}:{item['column']}"

    state = "OK" if result["ok"] else "failed" if result["complete"] else "incomplete"
    yield f"Consumer {result['entry']} ({state})"
    items = result["diagnostics"]
    if comparison := result.get("comparison"):
        yield "  " + ", ".join(f"{n} {k}" for k, n in comparison["counts"].items())
        if not comparison["previousComplete"] or not result["complete"]:
            yield "  Comparison incomplete. Unconfirmed differences are marked unknown."
        items = items + comparison["previousOnly"]
    for item in items:
        status = item["status"].upper() + " " if "status" in item else ""
        yield f"  {status}{at(item)}  {item['message']}"
        if item["hint"] and item.get("status") != "resolved":
            yield "    " + item["hint"]
        for evidence in item["evidence"]:
            yield "    " + evidence["name"]
            for step in evidence["steps"]:
                yield f"      {at(step)}  {step['label']}"
