"""Explicit npm package profiles shared by the checker, IR and Web targets."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

# Only pinned, reviewed distributions are eligible for offline embedding.
# Global name, version, JS digest, license digest.
BUNDLES = {
    "lodash": ("_", "4.18.1",
               "a8d7e6291ad80256f976ace90824a71018d2f706992c9107b20bdced97bee27b",
               "f71e8ed126b46346494aad5486874cd8f0aafe95092ed67d2e3cb6110f939abc"),
    "validator": ("validator", "13.15.35",
                  "ec77eead710c43af48a4de7cb032833daf05569b165a00146d7e3f25934c6877",
                  "683b3c34623e01daad41cb2a3d0a93578c590f8d0206cbd8b0b579fb7def2603"),
}
PACKAGE = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")
VALUES = ("String", "bool", "Array<String>")


@dataclass(frozen=True)
class Record:
    fields: tuple

    def __str__(self):
        return "(" + ", ".join(f"{typ} {name}" for name, typ in self.fields) + ")"

    def layout(self):
        return "(" + ", ".join(f"{key}: {typ}" for key, typ in self.fields) + ")"


@dataclass(frozen=True)
class Callback:
    argument: str
    result: str

    def __str__(self):
        return f"({self.argument}) -> {self.result}"


def descriptor(value, *, parameter=False):
    if value in VALUES:
        return value
    if isinstance(value, dict) and set(value) == {"fields"}:
        fields = value["fields"]
        if (isinstance(fields, list) and 2 <= len(fields) <= 8
                and all(isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str)
                        and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", pair[0])
                        and pair[0] not in ("prototype", "constructor", "then")
                        and pair[1] in VALUES for pair in fields)
                and len({pair[0] for pair in fields}) == len(fields)):
            return Record(tuple(map(tuple, fields)))
    if parameter and isinstance(value, dict) and set(value) == {"callback"}:
        types = value["callback"]
        if isinstance(types, list) and len(types) == 2 and all(t in ("String", "bool") for t in types):
            return Callback(*types)
    raise ValueError("invalid npm signature descriptor")


@dataclass(frozen=True)
class Method:
    package: str
    name: str
    params: tuple
    result: object
    promise: bool = False

    def parameters(self, count):
        if count > len(self.params) or any(p != "index?" for p in self.params[count:]):
            return None
        return self.params[:count]

    def signature(self):
        labels = {"array": "Array<T>", "index?": "[int]", "option": "Option<T>"}
        args = ", ".join(labels.get(k, str(k)) for k in self.params)
        generic = "<T>" if self.params[0] == "array" else ""
        prefix = "await " if self.promise else ""
        return f"{prefix}{self.name}{generic}({args}) → {labels.get(self.result, self.result)}"


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate npm binding key")
    return data


class Registry:
    def __init__(self, profiles=()):
        self.packages = {}
        self.calls = {}
        self.styles = {}
        for package in BUNDLES:
            self._load(Path(__file__).with_name(f"npm_{package}.json"), package)
        for path in profiles:
            self._load(Path(path))

    def _load(self, path, expected=None):
        if not path.is_file() or path.stat().st_size > 1_000_000:
            raise ValueError(f"missing or oversized npm profile: {path}")
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_object)
        self.register(data, path, expected)

    def register(self, data, path, expected=None):
        if not isinstance(data, dict) or data.get("format") != "unifer.npm/1":
            raise ValueError("invalid npm profile")
        package, methods = data.get("package"), data.get("methods")
        if (not isinstance(package, str) or not PACKAGE.fullmatch(package) or len(package) > 214
                or (expected and package != expected) or package in self.packages
                or data.get("style") not in ("default", "namespace")
                or not isinstance(methods, dict) or not methods):
            raise ValueError(f"invalid or duplicate npm package in {path}")
        self.styles[package] = data["style"]
        self.packages[package] = tuple(methods)
        for name, spec in methods.items():
            if (not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name)
                    or name in ("constructor", "prototype", "default") or not isinstance(spec, dict)):
                raise ValueError(f"invalid npm export: {name}")
            params, result = spec.get("params"), spec.get("result")
            generic = (params in (["array"], ["array", "array"], ["array", "index?"],
                                  ["array", "index?", "index?"]) and result in ("array", "option"))
            promise = spec.get("promise", False)
            if type(promise) is not bool or (promise and generic):
                raise ValueError(f"invalid npm promise: {package}.{name}")
            if not generic:
                if not isinstance(params, list) or not 1 <= len(params) <= 8:
                    raise ValueError(f"invalid npm signature: {package}.{name}")
                params = [descriptor(t, parameter=True) for t in params]
                result = descriptor(result)
            self.calls[f"npm::{package}::{name}"] = Method(package, name, tuple(params), result, promise)

    def resolve(self, key):
        # Web IR written through 0.21 used bare Lodash method names.
        if isinstance(key, str):
            return self.calls.get(key if "::" in key else "npm::lodash::" + key)

    def dependencies(self, functions):
        return sorted({self.resolve(i[2]).package for fn in functions for i in fn["code"] if i[0] == "npm"})

    def imports(self, packages):
        lines = []
        for pkg in packages:
            local = identifier(pkg)
            target = local if self.styles[pkg] == "default" else "* as " + local
            lines.append(f"import {target} from {json.dumps(pkg)};")
        return "\n".join(lines)


DEFAULT = Registry()


def for_vm(vm):
    return vm.project.npm if vm.project else DEFAULT


def identifier(package):
    return package if package in BUNDLES else "npm_" + package.encode("ascii").hex()


def browser_bundle(root, package):
    """Use only known distributions. Profiles cannot provide local paths or JS."""
    if package not in BUNDLES:
        raise ValueError(f"offline HTML does not support {package}, use --emit-js or --emit-ts")
    global_name, version, js_hash, license_hash = BUNDLES[package]
    directory = Path(root) / "node_modules" / package

    def verified(file, digest):
        path = directory / file
        if path.is_file() and path.stat().st_size <= 1_000_000:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() == digest:
                return data.decode("utf-8")
        raise ValueError(f"expected {package}@{version} in {directory} for offline HTML (missing or changed {file})")

    notice = verified("LICENSE", license_hash)
    library = verified(package + ".min.js", js_hash)
    return f"/*!\n{notice}\n*/\n{library}\nconst {identifier(package)} = self[{json.dumps(global_name)}];\n"
