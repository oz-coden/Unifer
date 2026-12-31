"""Ordered immutable collections, Unicode text operations and explicit file grants."""
from dataclasses import dataclass
from pathlib import Path
import os
import stat
import sys

from diagnostics import Fault, Unsupported
from objects import Instance

FILES = {"readText": "FileRead", "writeText": "FileWrite"}
LIMIT = 4 * 1024 * 1024


class TextFiles:
    """Each exact host path is exposed only under its file name."""
    def __init__(self, reads=(), writes=(), listings=()):
        self.grants = {}
        for op, paths in (("readText", reads), ("writeText", writes), ("list", listings)):
            for raw in paths:
                path = Path(raw).absolute()
                key = op, path.name
                if not path.name or key in self.grants:
                    raise ValueError(f"duplicate or empty {op} name: {path.name}")
                self.grants[key] = path

    def inspect(self, op, name, case):
        def err(code):
            return case("Result", "Err", (code,))

        directory = self.grants.get(("list", name))
        file = self.grants.get(("readText", name))
        if op == "exists" and file and directory and file != directory:
            return err("AmbiguousName")
        path = directory if op == "list" else file or directory
        if path is None:
            return err("PermissionDenied")
        try:
            mode = path.lstat().st_mode
            if not (stat.S_ISDIR(mode) if path == directory else stat.S_ISREG(mode)):
                return err("PermissionDenied")
            if op == "exists":
                return case("Result", "Ok", (True,))
            with os.scandir(path) as entries:
                names = sorted(entry.name for entry in entries)
            for item in names:
                item.encode("utf-8")
            return case("Result", "Ok", (names,))
        except FileNotFoundError:
            if op == "exists":
                return case("Result", "Ok", (False,))
            return err("FileNotFound")
        except PermissionError:
            return err("PermissionDenied")
        except UnicodeError:
            return err("InvalidUtf8")
        except OSError:
            return err("IOError")

    def invoke(self, op, args, case):
        def err(code):
            return case("Result", "Err", (code,))

        path = self.grants.get((op, args[0]))
        if path is None:
            return err("PermissionDenied")
        try:
            if op == "readText":
                if not stat.S_ISREG(path.lstat().st_mode):
                    return err("PermissionDenied")
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
                with os.fdopen(os.open(path, flags), "rb") as stream:
                    data = stream.read(LIMIT + 1)
                if len(data) > LIMIT:
                    return err("TooLarge")
                value = data.decode("utf-8-sig")
            else:
                data = args[1].encode("utf-8")
                if len(data) > LIMIT:
                    return err("TooLarge")
                with path.open("xb") as stream:
                    value = stream.write(data)
            return case("Result", "Ok", (value,))
        except FileExistsError:
            return err("AlreadyExists")
        except FileNotFoundError:
            return err("FileNotFound")
        except PermissionError:
            return err("PermissionDenied")
        except UnicodeError:
            return err("InvalidUtf8")
        except OSError:
            return err("IOError")


@dataclass(frozen=True)
class Distinct:
    """A checked value and its fully qualified Unifer type name."""
    name: str
    value: object


def underlying(value):
    while isinstance(value, Distinct):
        value = value.value
    return value


@dataclass
class TupleValue:
    items: tuple
    labels: tuple = ()

    def __post_init__(self):
        # Typed positional tuples and literals have the same equality and hash.
        if self.labels and not any(self.labels):
            self.labels = ()


@dataclass(frozen=True)
class Case:
    enum: str
    tag: str
    fields: tuple


# One persistent radix tree maps hashes to collision buckets. A second maps
# monotonically increasing slots to pairs, so walking it gives insertion order.
# A branch skips all nibbles shared by its children. A leaf holds one full code.
@dataclass(slots=True, eq=False)
class _Leaf:
    code: int
    value: object
    owner: object = None


@dataclass(slots=True, eq=False)
class _Branch:
    code: int  # representative key, only its prefix above shift is significant
    shift: int
    children: list
    owner: object = None


_EMPTY = (None,) * 16
_MASK = (1 << sys.hash_info.width) - 1


def _get(tree, code):
    while isinstance(tree, _Branch):
        tree = tree.children[(code >> tree.shift) & 15]
    return tree.value if tree is not None and tree.code == code else ()


def _write(tree, code, value, owner=None):
    """Copy shared paths. A private edit token permits changing matching nodes."""
    if tree is None:
        return _Leaf(code, value, owner)
    private = owner is not None and tree.owner is owner
    difference = tree.code ^ code
    if isinstance(tree, _Leaf) and not difference:
        if value is None:
            return None
        if private:
            tree.value = value
            return tree
        return _Leaf(code, value, owner)
    if isinstance(tree, _Leaf) or difference >> (tree.shift + 4):
        shift = (difference.bit_length() - 1) & ~3
        children = list(_EMPTY)
        children[(tree.code >> shift) & 15] = tree
        children[(code >> shift) & 15] = _Leaf(code, value, owner)
        return _Branch(code, shift, children, owner)
    i = (code >> tree.shift) & 15
    children = tree.children if private else tree.children.copy()
    children[i] = _write(children[i], code, value, owner)
    if children[i] is None and children.count(None) == 15:
        return next(child for child in children if child is not None)
    return tree if private else _Branch(tree.code, tree.shift, children, owner)


def _ordered(tree):
    if isinstance(tree, _Leaf):
        yield tree.value
    elif tree is not None:
        for child in tree.children:
            if child is not None:
                yield from _ordered(child)


def _hash(value):
    """Equal keys must share a bucket. Confirm collisions with Unifer ==."""
    value = underlying(value)
    if type(value) in (int, str, bool, float, type(None)):
        return hash(value)
    if isinstance(value, (tuple, list)):
        return hash(tuple(map(_hash, value)))
    if isinstance(value, TupleValue):
        return hash((value.labels, _hash(value.items)))
    if isinstance(value, Instance):
        return hash((value.kind, frozenset((k, _hash(v)) for k, v in value.fields.items())))
    if isinstance(value, Case):
        return hash((value.enum, value.tag, _hash(value.fields)))
    if isinstance(value, Collection):
        return hash((value.kind, frozenset(_hash(pair) for pair in value.pairs)))
    if isinstance(value, Fault):
        return hash(Fault)
    # Python's numeric hashes agree across equal fractions, decimals and floats.
    # Opaque unhashable values such as closures share a bucket per type.
    try:
        return hash(value)
    except TypeError:
        return hash(type(value))


@dataclass(frozen=True, slots=True, eq=False)
class Collection:
    kind: str
    _buckets: object = None
    _order: object = None
    _size: int = 0
    _next: int = 0

    @property
    def pairs(self):
        return _ordered(self._order)

    def __iter__(self):
        return (k for k, _ in self.pairs)

    def __len__(self):
        return self._size

    def _find(self, key, equal):
        code = _hash(key) & _MASK
        bucket = _get(self._buckets, code)
        for slot, existing in bucket:
            if equal(existing, key):
                return code, bucket, slot
        return code, bucket, None

    def contains(self, key, equal):
        return self._find(key, equal)[2] is not None

    def put(self, key, value, equal, *, owner=None):
        code, bucket, slot = self._find(key, equal)
        if slot is None:
            slot = self._next
            buckets = _write(self._buckets, code, bucket + ((slot, key),), owner)
            order = _write(self._order, slot, (key, value), owner)
            return Collection(self.kind, buckets, order, self._size + 1, slot + 1)
        if self.kind == "Set":
            return self
        original = _get(self._order, slot)[0]
        order = _write(self._order, slot, (original, value), owner)
        return Collection(self.kind, self._buckets, order, self._size, self._next)

    def remove(self, key, equal, *, owner=None):
        code, bucket, slot = self._find(key, equal)
        if slot is None:
            return self
        if self._size == 1:
            return Collection(self.kind)
        rest = tuple(pair for pair in bucket if pair[0] != slot)
        buckets = _write(self._buckets, code, rest or None, owner)
        order = _write(self._order, slot, None, owner)
        return Collection(self.kind, buckets, order, self._size - 1, self._next)

    def same(self, other, equal, strict):
        if self.kind != other.kind or len(self) != len(other):
            return False
        for pair in self.pairs:
            slot = other._find(pair[0], equal)[2]
            if slot is None or not equal(pair, _get(other._order, slot), strict):
                return False
        return True

    def invoke(self, op, args, equal, case, product, *, owner=None):
        if op == "size":
            return len(self)
        if op == "isEmpty":
            return not self
        if op in ("keys", "toArray"):
            return list(self)
        if op == "values":
            return [v for _, v in self.pairs]
        if op == "entries":
            return [product(pair) for pair in self.pairs]
        if op in ("union", "intersection", "difference"):
            other = args[0]
            result = self
            if op == "union":
                for key in other:
                    result = result.put(key, None, equal, owner=owner)
            else:
                for key in (tuple(self) if owner is not None else self):
                    if other.contains(key, equal) != (op == "intersection"):
                        result = result.remove(key, equal, owner=owner)
            return result
        if op in ("put", "add"):
            return self.put(args[0], args[1] if op == "put" else None, equal, owner=owner)
        if op == "contains":
            return self.contains(args[0], equal)
        if op == "remove":
            return self.remove(args[0], equal, owner=owner)
        if op == "get":
            slot = self._find(args[0], equal)[2]
            if slot is None:
                return case("Option", "None", ())
            return case("Option", "Some", (_get(self._order, slot)[1],))
        raise Unsupported(f"unknown collection operation {op}")


def range_call(seq, op, args):
    if op in ("length", "size", "toArray", "sum"):
        # len(range(...)) is limited to the host pointer width.
        n = max(0, -((seq.start - seq.stop) // seq.step))
        if op == "sum":
            return n * (2 * seq.start + (n - 1) * seq.step) // 2
        if op != "toArray":
            return n
        if n > 0xffffffff:
            raise Fault("Overflow")
        return list(seq)
    if op == "isEmpty":
        return not seq
    if op == "contains":
        return args[0] in seq
    if op == "step":
        if args[0] <= 0:
            raise Fault("DomainError")
        return seq[::args[0]]
    if op == "reversed":
        return seq[::-1]
    raise Unsupported(f"unknown range operation {op}")


def keyed(items, op, key, equal):
    """Evaluate keys once in input order, keeping the first equal key."""
    if op in ("sorted", "sortedDescending", "sortedBy", "sortedByDescending"):
        return sorted(items, key=key, reverse=op.endswith("Descending"))
    result = Collection("Map")
    owner = object()
    for x in items:
        k = key(x) if key else x
        slot = result._find(k, equal)[2]
        if op in ("unique", "uniqueBy"):
            if slot is None:
                result = result.put(k, x, equal, owner=owner)
        elif op == "groupBy":
            if slot is None:
                result = result.put(k, [x], equal, owner=owner)
            else:
                # Each bucket is private until the completed Map is returned.
                _get(result._order, slot)[1].append(x)
        else:
            count = 0 if slot is None else _get(result._order, slot)[1]
            result = result.put(k, count + 1, equal, owner=owner)
    if op in ("unique", "uniqueBy"):
        return [x for _, x in result.pairs]
    return result


def array_call(xs, op, args, equal):
    if op in ("sorted", "sortedDescending", "unique", "frequencies"):
        return keyed(xs, op, None, equal)
    if op in ("minOrNone", "maxOrNone"):
        if not xs:
            return Case("Option", "None", ())
        value = min(xs) if op == "minOrNone" else max(xs)
        return Case("Option", "Some", (value,))
    if op in ("length", "size"):
        return len(xs)
    if op == "isEmpty":
        return not xs
    if op == "indices":
        return list(range(len(xs)))
    if op in ("contains", "indexOf"):
        found = next((i for i, x in enumerate(xs) if equal(x, args[0])), -1)
        return found >= 0 if op == "contains" else found
    if op == "append":
        return xs + args
    if op == "prepend":
        return args + xs
    if op == "concat":
        return xs + args[0]
    if op == "reversed":
        return xs[::-1]
    if op == "slice":
        return xs[args[0]:args[1]]
    if op in ("take", "drop"):
        n = max(0, args[0])
        return xs[:n] if op == "take" else xs[n:]
    if op in ("updated", "updatedAll"):
        indices = [args[0]] if op == "updated" else args[0]
        result = xs.copy()
        for i in indices:
            if type(i) is not int or not -len(xs) <= i < len(xs):
                raise Fault("IndexOutOfBounds")
            result[i] = args[1]
        return result
    raise Unsupported(f"unknown array operation {op}")


def text_call(value, op, args):
    if op == "join":
        return args[0].join(value)
    if op == "split":
        return value.split(args[0]) if args[0] else list(value)
    if op == "substring":
        start, end = args
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(value):
            raise Fault("IndexOutOfBounds")
        return value[start:end]
    methods = {"length": len, "isEmpty": lambda s: not s, "trim": str.strip,
               "lower": str.lower, "upper": str.upper, "contains": str.__contains__,
               "startsWith": str.startswith, "endsWith": str.endswith, "replace": str.replace,
               "lines": str.splitlines, "chars": list, "indexOf": str.find}
    return methods[op](value, *args)
