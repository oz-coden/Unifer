"""Portable manifest and lockfile primitives shared by package managers."""
import json
import os
from pathlib import Path
import re
import tempfile

STD = Path(__file__).resolve().parent / "stdlib"
MODULES = ("math", "text", "collections", "io", "structures", "linear", "stats")
MANIFEST = "unifer.json"
LOCK = "unifer.lock.json"
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")


class PackageError(ValueError):
    pass


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise PackageError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 262144:
            raise PackageError(f"missing or invalid {path}")
        return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs)
    except (OSError, ValueError, RecursionError) as exc:
        raise PackageError(f"{path}: {exc}") from exc


def save(path, obj):
    data = json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    if path.is_symlink() or len(data.encode()) > 262144:
        raise PackageError(f"invalid target or metadata too large: {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        out.write(data.encode())
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def relative(root, base, name):
    if (not isinstance(name, str) or not name or name.startswith("/") or
            any(c in name for c in ("\\", ":", "\0"))):
        raise PackageError(f"invalid relative path: {name!r}")
    path = (base / name).resolve()
    if not path.is_relative_to(root):
        raise PackageError(f"path outside package tree: {name}")
    return path


def valid_name(s):
    return isinstance(s, str) and NAME.fullmatch(s) and s not in ("std", "npm")


def valid_version(s):
    return isinstance(s, str) and VERSION.fullmatch(s)
