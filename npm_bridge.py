"""Typed npm imports. Only audited array signatures are exposed to Web IR."""
import hashlib
from pathlib import Path

NAMESPACE = "npm::lodash"
ARITY = {
    "uniq": 1, "reverse": 1, "tail": 1, "initial": 1,
    "union": 2, "intersection": 2, "difference": 2, "xor": 2,
}
CALLS = {NAMESPACE + "::" + name: name for name in ARITY}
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
