"""Ordered immutable collections, Unicode text operations and explicit file grants."""
from dataclasses import dataclass
from pathlib import Path
import os
import stat

from objects import Unsupported, Fault

FILES = {"readText": "FileRead", "writeText": "FileWrite"}
LIMIT = 4 * 1024 * 1024


class TextFiles:
    """Each exact host path is exposed only under its file name."""
    def __init__(self, reads=(), writes=()):
        self.grants = {}
        for op, paths in (("readText", reads), ("writeText", writes)):
            for raw in paths:
                path = Path(raw).absolute()
                key = op, path.name
                if not path.name or key in self.grants:
                    raise ValueError(f"duplicate or empty {op} name: {path.name}")
                self.grants[key] = path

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
class Collection:
    kind: str
    pairs: tuple = ()

    def __iter__(self):
        return (k for k, _ in self.pairs)

    def __len__(self):
        return len(self.pairs)

    def index(self, key, equal):
        return next((i for i, (k, _) in enumerate(self.pairs) if equal(k, key)), None)

    def put(self, key, value, equal):
        i = self.index(key, equal)
        if i is None:
            return Collection(self.kind, self.pairs + ((key, value),))
        if self.kind == "Set":
            return self
        return Collection(self.kind, self.pairs[:i] + ((self.pairs[i][0], value),) + self.pairs[i+1:])

    def same(self, other, equal, strict):
        if self.kind != other.kind or len(self.pairs) != len(other.pairs):
            return False
        for key, value in self.pairs:
            i = other.index(key, equal)
            if i is None or not equal((key, value), other.pairs[i], strict):
                return False
        return True

    def invoke(self, op, args, equal, case, product):
        if op == "size":
            return len(self.pairs)
        if op == "isEmpty":
            return not self.pairs
        if op in ("keys", "toArray"):
            return [k for k, _ in self.pairs]
        if op == "values":
            return [v for _, v in self.pairs]
        if op == "entries":
            return [product(pair) for pair in self.pairs]
        if op in ("union", "intersection", "difference"):
            other = args[0]
            if op == "union":
                return Collection("Set", self.pairs + tuple(
                    pair for pair in other.pairs if self.index(pair[0], equal) is None))
            return Collection("Set", tuple(pair for pair in self.pairs
                if (other.index(pair[0], equal) is not None) == (op == "intersection")))
        if op in ("put", "add"):
            return self.put(args[0], args[1] if op == "put" else None, equal)
        i = self.index(args[0], equal)
        if op == "contains":
            return i is not None
        if op == "remove":
            return self if i is None else Collection(self.kind, self.pairs[:i] + self.pairs[i+1:])
        if op == "get":
            return case("Option", "None", ()) if i is None else case("Option", "Some", (self.pairs[i][1],))
        raise Unsupported(f"unknown collection operation {op}")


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
