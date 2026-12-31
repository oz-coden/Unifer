"""Effect paths shared by inference, diagnostic reporters and editor clients."""
from dataclasses import dataclass
from functools import cache
from typing import NamedTuple


PARENT = {
    child: parent
    for parent, children in {
        "Effect": "Failure SideEffect",
        "Failure": "MathError SystemError ContractError FormatError IndexOutOfBounds",
        "MathError": "DivisionByZero Overflow DomainError",
        "SystemError": "FileNotFound PermissionDenied NetworkError",
        "ContractError": "AssertionError InvariantViolation ConstraintViolation PreconditionViolation PostconditionViolation",
        "SideEffect": "IO Network Random Clock Npm",
        "IO": "FileRead FileWrite Console",
    }.items() for child in children.split()
}


def covered(effect, limits):
    while effect not in limits:
        if effect not in PARENT:
            return False
        effect = PARENT[effect]
    return True


class Formal(NamedTuple):
    """A captured callback and a same-named parameter occupy different slots."""
    name: str
    offset: int

    def __str__(self):
        return f"effectOf({self.name})"


class Step(NamedTuple):
    offset: int
    label: str


@dataclass(frozen=True, slots=True, eq=False)
class Route:
    """Share the callee's suffix. Traversal is iterative even for long chains."""
    steps: tuple[Step, ...]
    size: int
    tail: "Route | None" = None

    def prepend(self, steps):
        if not steps:
            return self
        return Route(tuple(steps), len(steps) + self.size, self)

    def __len__(self):
        return self.size

    def __iter__(self):
        route = self
        while route is not None:
            yield from route.steps
            route = route.tail

    def better_than(self, other):
        if self.size != other.size:
            return self.size < other.size
        return self is not other and tuple(self) < tuple(other)


class Report(NamedTuple):
    """A snapshot free of AST references. Each item pairs an effect with its path."""
    escaping: tuple[tuple[str, Route], ...]
    caught: tuple[tuple[str, Route], ...]


def _prefer(paths, name, path):
    old = paths.get(name)
    if old is None or path.better_than(old):
        paths[name] = path
        return True
    return False


class Flow:
    """Keep the shortest witness per effect, breaking ties by source location.

    A symbolic callback can be invoked both inside and outside try. Keep
    both routes until substitution. Only the protected route filters failures.
    """
    __slots__ = ("direct", "protected")

    def __init__(self):
        self.direct = {}
        self.protected = {}

    def add(self, name, site, label):
        _prefer(self.direct, name, Route((Step(site.offset, label),), 1))

    def merge(self, other, prefix=(), *, call=False):
        changed = False
        for name, path in other.direct.items():
            changed |= _prefer(self.direct, name, path.prepend(prefix))
        for name, path in other.protected.items():
            # A callee's locally caught failures never become caller obligations.
            if not call or isinstance(name, Formal):
                changed |= _prefer(self.protected, name, path.prepend(prefix))
        return changed

    def guarded(self, prefix=()):
        result = Flow()
        for name, path in self.direct.items():
            if name == "Effect":
                _prefer(result.direct, "SideEffect", path.prepend(prefix))
                _prefer(result.protected, "Failure", path.prepend(prefix))
            elif isinstance(name, Formal) or covered(name, {"Failure"}):
                _prefer(result.protected, name, path.prepend(prefix))
            else:
                _prefer(result.direct, name, path.prepend(prefix))
        for name, path in self.protected.items():
            _prefer(result.protected, name, path.prepend(prefix))
        return result

    def substitute(self, formals, resolve):
        """Resolve each formal once, without substituting inside the caller's argument."""
        result = Flow()
        actuals = {}
        for guarded, paths in ((False, self.direct), (True, self.protected)):
            for name, path in paths.items():
                if name not in formals:
                    _prefer(result.protected if guarded else result.direct, name, path)
                    continue
                if name not in actuals:
                    actuals[name] = resolve(name.name)
                actual = actuals[name]
                result.merge(actual.guarded() if guarded else actual, tuple(path))
        return result

    def report(self, formals=None):
        def display(name):
            # A bound on the inner f cannot permit a captured outer f.
            if isinstance(name, Formal) and formals and name.name in formals and formals[name.name] != name:
                return f"effectOf({name.name}@{name.offset})"
            return str(name)

        escaping = {}
        for name, path in self.direct.items():
            _prefer(escaping, display(name), path)
        caught = {}
        for name, path in self.protected.items():
            if isinstance(name, Formal):
                _prefer(escaping, display(name), path)
            else:
                caught[name] = path
        return Report(tuple(sorted(escaping.items())), tuple(sorted(caught.items())))

    def __iter__(self):
        return (name for name, _ in self.report().escaping)


def describe(paths, position=None, *, caught=False):
    for effect, path in paths:
        title = "caught " + effect if caught else effect
        yield f"  {title}: " + " -> ".join(step.label for step in path)
        if position:
            for step in path:
                yield f"    {position(step.offset)}  {step.label}"


def details(report, position=None):
    yield from describe(report.escaping, position)
    yield from describe(report.caught, position, caught=True)


def listing(reports, position=None):
    position = cache(position) if position else None
    for name, report in reports.items():
        yield name + " {" + ", ".join(e for e, _ in report.escaping) + "}"
        if position:
            yield from details(report, position)


def diagnostic(error, position):
    return "\n".join((str(error), *describe(getattr(error, "evidence", ()), position)))
