"""Closed unions of failure types, using the same hierarchy as effect bounds."""
from dataclasses import dataclass

from diagnostics import Fault, StaticError
from effect_flow import Formal, PARENT, covered


NAMES = frozenset(name for name in PARENT if covered(name, {"Failure"}))
TYPES = NAMES | {"Never"}
LEAVES = NAMES.difference(PARENT.values())


class _Pending:
    """During call resolution only the upper bound is known."""
    def __str__(self):
        return "Failure"


PENDING = _Pending()


def valid(typ):
    return isinstance(typ, str) and (typ in TYPES or
                                    (" | " in typ and all(t in NAMES for t in typ.split(" | "))))


def is_failure(typ):
    return typ == PENDING or valid(typ)


def members(typ):
    return set() if typ == "Never" else set(typ.split(" | "))


def runtime_names(typ):
    limits = members(typ)
    return sorted(t for t in LEAVES if covered(t, limits))


def union(*types):
    if PENDING in types:
        return PENDING
    names = set().union(*(members(t) for t in types))
    # A family subsumes its descendants. Keep the type open when only an
    # upper bound is known, even if the current set of leaves is finite.
    return " | ".join(sorted(t for t in names if not covered(t, names - {t}))) or "Never"


def from_effects(effects):
    if PENDING in effects:
        return PENDING
    if any(isinstance(e, Formal) or e in ("UnknownCall", "Effect") for e in effects):
        return "Failure"
    return union(*(e for e in effects if e in NAMES))


def accepts(want, got):
    if PENDING in (want, got):
        return True
    limits = members(want)
    return all(covered(t, limits) for t in members(got))


@dataclass(frozen=True)
class FailurePattern:
    name: str

    def matches(self, value):
        return isinstance(value, Fault) and covered(str(value), {self.name})


class ImpossiblePattern(StaticError):
    """A known failure type disjoint from the current Err payload."""


def pattern(key, error):
    """A lowercase name or _ still binds or ignores the entire Err payload."""
    if not is_failure(error) or not key[0].isupper():
        return None
    if key not in NAMES:
        if error == PENDING:
            return None
        raise StaticError(f"unknown failure pattern Err({key})")
    if error != PENDING and not any(
            covered(key, {t}) or covered(t, {key}) for t in members(error)):
        raise ImpossiblePattern(f"impossible pattern Err({key}) for {error}")
    return FailurePattern(key)
