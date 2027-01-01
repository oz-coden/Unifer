"""Resolve a syntax tree once, publishing analysis before evaluation and lowering."""
from dataclasses import dataclass, field, fields
from functools import cache
from pathlib import Path
from types import MappingProxyType

from declarations import expand_aliases, prepare_constants
from diagnostics import Unsupported, StaticError
from effects import Effects
import failure_types as failures
from grammar.parser import Node, check
import ir
from numeric import NUMERIC
from overloads import groups, normalize
from runtime_values import Function
from type_model import Applied
from typecheck import Checker, mark_tail_calls
from valueops import Case, FILES


@dataclass(frozen=True, slots=True)
class AnalysisTables:
    """Syntax identities are local to one syntax tree. Seal each table before execution."""
    coercions: dict = field(default_factory=dict)
    lazy_items: dict = field(default_factory=dict)
    tail_sites: dict = field(default_factory=dict)
    loop_types: dict = field(default_factory=dict)
    native: dict = field(default_factory=dict)
    aggregate_types: dict = field(default_factory=dict)
    tuple_types: dict = field(default_factory=dict)
    selected: dict = field(default_factory=dict)
    operators: dict = field(default_factory=dict)
    type_arguments: dict = field(default_factory=dict)
    case_types: dict = field(default_factory=dict)
    enum_parameters: dict = field(default_factory=dict)
    failure_patterns: dict = field(default_factory=dict)
    match_types: dict = field(default_factory=dict)

    def snapshot(self, checker):
        """Detach the published tables from mutable checking and inference state."""
        tables = {f.name: dict(getattr(self, f.name)) for f in fields(self)}
        tables["type_arguments"] = {
            k: MappingProxyType(dict(v)) for k, v in checker.type_arguments.items()
        }
        tables["case_types"] = {name: tuple(types) for name, types in checker.cases.items()}
        tables["enum_parameters"] = {
            name: tuple(checker.variables[name]) for name in checker.vm.enums
        }
        return AnalysisTables(**{k: MappingProxyType(v) for k, v in tables.items()})


@cache
def core_declarations():
    path = Path(__file__).with_name("stdlib") / "core.uf"
    return tuple(check(path.read_text(encoding="utf-8"), tree=True).parts)


def declare_enum(vm, item):
    name = item.parts[1]
    if name in vm.enums:
        raise Unsupported(f"duplicate enum {name}")
    vm.enums[name] = {}
    for variant in item.all("variant"):
        tag = variant.parts[0]
        fields = tuple(variant.parts[3::3])
        if tag in vm.tags or len(set(fields)) != len(fields):
            raise Unsupported(f"duplicate case or field in {tag}")
        vm.enums[name][tag] = fields
        vm.tags[tag] = name
        vm.globals[tag] = Function(tag) if fields else Case(name, tag, ())


def check_arms(vm, node, name, error=None, *, review=None):
    vm.offset = node.offset
    cases = vm.enums[name]
    missing = set(cases)
    uncovered = set()
    typed_errors = name == "Result" and failures.is_failure(error)
    if typed_errors:
        missing.remove("Err")
        if error != failures.PENDING:
            uncovered = failures.members(error)
    for arm in node.all("arm"):
        pattern = arm.get("pattern")
        tag = pattern.parts[0]
        if tag == "_":
            if not arm.get("conditional"):
                missing.clear()
                uncovered.clear()
            continue
        if tag not in cases:
            raise Unsupported(f"unknown {name} case: {tag}")
        slots = pattern.all("pattern")
        keys = [p.parts[0] for p in slots]
        if len(keys) != len(cases[tag]):
            raise Unsupported(f"wrong pattern arity: {tag}")
        names = [k for k in keys if k != "_"]
        if (len(set(names)) != len(names) or any(
                not k.isidentifier() or k in vm.tags or k in ("true", "false")
                for k in names) or any(len(p.parts) > 1 for p in slots)):
            raise Unsupported("expected distinct bindings or _ in case pattern")
        if name == "Result" and tag == "Err" and error is not None:
            slot = slots[0]
            vm.offset = slot.offset
            if not typed_errors and keys[0] in failures.NAMES:
                raise StaticError(f"Err({keys[0]}) requires a failure type, got {error}")
            try:
                test = failures.pattern(keys[0], error)
            except failures.ImpossiblePattern as exc:
                if review is None:
                    raise
                review.impossible(node, slot, str(exc))
                # Preserve the pattern as a test, never as a new variable.
                test = failures.FailurePattern(keys[0])
            if test:
                vm.checked.failure_patterns[id(slot)] = test
            if not arm.get("conditional"):
                uncovered = {e for e in uncovered if test and not failures.accepts(test.name, e)}
        if not arm.get("conditional"):
            missing.discard(tag)
    missing.update(f"Err({t})" for t in uncovered)
    if missing:
        vm.offset = node.offset
        message = f"non-exhaustive match on {name}: missing {', '.join(sorted(missing))}"
        if review is None or not typed_errors:
            raise StaticError(message)
        review.missing(node, message, sorted(missing))


def check_program(vm, root, entry, try_types=None, *, review=None):
    checker = getattr(vm, "checker_class", Checker)(vm)
    if review is not None:
        # Preliminary try types and call targets can change between passes.
        review.reset()
        checker.review = review
    checker.try_types = try_types
    checker.run(root)
    if entry is not None:
        checker.check_type_uses(entry)
        if expr := entry.get("expr"):
            checker.entry_type = checker.infer(expr, checker.globals)
        else:
            checker.block(Node("block", [entry], 0), checker.globals.copy(), "void")
    return checker


def resolve(vm, root, entry=None, *, interactive=False, review=None):
    """Resolve declarations and check a fresh program without evaluating it."""
    if vm.project:
        vm.project.validate(root, vm)
    # Identical local declarations from standalone examples need no second copy.
    local = {tuple(d.words()) for d in root.parts if d.get("enumDecl")}
    root.parts[:0] = [d for d in core_declarations() if tuple(d.words()) not in local]
    expand_aliases(root, entry)
    functions = []
    for decl in root.parts:
        item = decl.parts[-1]
        vm.offset = item.offset
        if item.kind in ("function", "operatorDecl"):
            normalize(item)
            name = item.parts[1]
            if name in FILES:
                raise Unsupported(f"reserved host function: {name}")
            if name == "fetchText":
                raise Unsupported("reserved host function: fetchText")
            functions.append(item)
        elif item.kind == "classDecl":
            for member in item.all("member"):
                if op := member.get("operatorDecl"):
                    normalize(op, method=True)
            vm.objects.declare(item)
        elif item.kind == "enumDecl":
            declare_enum(vm, item)
        elif item.kind == "alias" and item.parts[0] == "distinct":
            name = item.parts[2]
            if name in vm.aliases or name in NUMERIC | failures.TYPES | {"bool", "String", "Array", "Task", "Running", "Self"}:
                raise StaticError(f"conflicting distinct type {name}")
            vm.aliases[name] = item
        elif item.kind not in ("binding", "constant", "alias"):
            raise Unsupported(item.kind)
    vm.groups = groups(functions, vm.objects.decls)
    vm.functions = {name: group[0] for name, group in vm.groups.items()}
    duplicates = vm.aliases.keys() & (vm.functions.keys() | vm.enums.keys() | vm.objects.decls.keys())
    if duplicates:
        raise StaticError(f"conflicting distinct type {min(duplicates)}")
    collisions = vm.tags.keys() & (vm.functions.keys() | vm.aliases.keys())
    if collisions:
        raise Unsupported(f"conflicting enum case: {min(collisions)}")
    for name in vm.objects.decls:
        vm.objects.layout(name)
    vm.objects.check_permits(interactive)
    checker = check_program(vm, root, entry, review=review)
    pending = set(checker.try_sites)
    while pending:
        # Resolve calls before inferring failures. Recheck the same tree so
        # annotations, joins, generic calls and editor hints see final types.
        checker.finish_arguments()
        analysis = Effects(checker)
        analysis.solve()
        inferred = analysis.infer_try_types()
        # Nested overloaded calls may require another round. Every round
        # must finish at least one site and never reopen a completed one.
        waiting = {key for key, error in inferred.items() if error is failures.PENDING}
        if waiting and not waiting < pending:
            checker.fail(next(node for key, node in checker.try_sites.items() if key in waiting),
                         "cyclic try inference: annotate the Result argument")
        pending = waiting
        vm.checked = AnalysisTables()
        vm.objects.clear_selections()
        checker = check_program(vm, root, entry, inferred, review=review)
    if vm.project and vm.project.library:
        vm.project.library_names = vm.project.library_functions(vm)
    return checker


def check_effects(checker):
    """Last step shared by editor diagnostics and full compilation. Never evaluate code."""
    checker.finish_arguments()
    analysis = Effects(checker)
    analysis.public_effects = analysis.run()
    if checker.try_types is not None:
        for key, actual in analysis.infer_try_types().items():
            if not failures.accepts(checker.try_types.get(key, "Failure"), actual):
                checker.fail(checker.try_sites[key], "unstable try inference: specify the call signature")
    checker.vm.effects = analysis.public_effects
    checker.vm.effect_reports = MappingProxyType(analysis.public_reports)
    return analysis


def analyze(vm, root, checker, entry=None):
    if checker.review is not None:
        raise StaticError("diagnostic analysis cannot be used for execution or export")
    analysis = check_effects(checker)
    vm.checked.lazy_items.update({site: typ.item for site, typ in checker.suffix_types.items()
                            if isinstance(typ, Applied) and typ.name in ("Stream", "Sequence")})
    mark_tail_calls(checker, root)
    vm.checked = vm.checked.snapshot(checker)
    prepare_constants(vm, root, entry)
    if vm.engine == "ir":
        vm.plans = ir.compile_program(checker, root, entry)
    return analysis
