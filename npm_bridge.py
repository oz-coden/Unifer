"""Typed npm imports. Only audited array signatures are exposed to Web IR."""
import hashlib
import json
from pathlib import Path

NAMESPACE = "npm::lodash"


def _load():
    # Trusted compiler data only. A project or an IR file cannot supply methods.
    path = Path(__file__).with_name("npm_lodash.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["format"] != "unifer.npm/1" or data["package"] != "lodash":
        raise ValueError("invalid bundled npm declarations")
    for name, spec in data["methods"].items():
        if (not name.isidentifier() or name.startswith("_") or name == "constructor"
                or spec["params"] not in (["array"], ["array", "array"], ["array", "index?"],
                                          ["array", "index?", "index?"])
                or spec["result"] not in ("array", "option")):
            raise ValueError(f"unsupported npm declaration: {name}")
    return data["methods"]


METHODS = _load()
CALLS = {NAMESPACE + "::" + name: name for name in METHODS}


def parameters(name, count):
    params = METHODS[name]["params"]
    if count > len(params) or any(not p.endswith("?") for p in params[count:]):
        return None
    return params[:count]


def signature(name):
    spec = METHODS[name]
    args = ["Array<T>" if k == "array" else "[int]" for k in spec["params"]]
    result = "Array<T>" if spec["result"] == "array" else "Option<T>"
    return f"{name}<T>({', '.join(args)}) → {result}"


IMPORT = 'import lodash from "lodash";'


def browser_bundle(root):
    """Embed the locked browser distribution and its notice without running npm."""
    package = Path(root) / "node_modules" / "lodash"

    def verified(file, digest):
        path = package / file
        if path.is_file() and path.stat().st_size <= 1_000_000:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() == digest:
                return data.decode("utf-8")
        raise ValueError(f"expected lodash@4.18.1 in {package} for offline HTML (missing or changed {file})")

    notice = verified("LICENSE", "f71e8ed126b46346494aad5486874cd8f0aafe95092ed67d2e3cb6110f939abc")
    library = verified("lodash.min.js", "a8d7e6291ad80256f976ace90824a71018d2f706992c9107b20bdced97bee27b")
    return "/*!\n" + notice + "\n*/\n" + library + "\nconst lodash = self._;\n"
