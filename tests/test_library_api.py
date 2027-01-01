"""Check public npm contracts through the same paths as consumers and CI."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
sys.path.insert(0, str(CORE))
from package_manifest import PackageError, save
from unifer import Machine
import library_api as api
import npm_library


class LibraryAPI(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.base = self.root / "api.json"

    def project(self, source, exports=("answer",), version="0.1.0", **fields):
        save(self.root / "unifer.json", dict(name="Sample", version=version, entry="lib.uf",
             dependencies={}, library={"name": "@example/sample", "exports": list(exports)}, **fields))
        (self.root / "lib.uf").write_text(source, encoding="utf-8")

    def snapshot(self, source, *args, **kwargs):
        self.project(source, *args, **kwargs)
        vm = Machine.from_file(self.root)
        vm.prepare()
        data = npm_library.describe(vm)[0]["unifer"]["api"]
        api.validate(data)
        return data

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, "-B", str(CORE / "unifer.py"), *args, "."],
                              cwd=self.root, capture_output=True, encoding="utf-8", timeout=90)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc.stderr if code == 2 else proc.stdout

    def test_stable_public_names_and_order(self):
        old = self.snapshot("namespace A;\npublic int answer(int i) = i;\npublic void log() {}",
                            ("answer", "log"))
        self.assertEqual(self.cli("--emit-api"), api.encode(old))
        new = self.snapshot("namespace B;\npublic void log() {}\nprivate int f(int i) = i;\n"
                            "public int answer(int renamed) = f(renamed);", ("log", "answer"), "0.2.0")
        self.assertEqual(api.compare(old, new)["changes"], [])

    def test_transitive_effects_include_origin(self):
        old = self.snapshot("int answer(int i) = i;")
        save(self.base, old)
        self.project("private int trace(int n) {\n println(n);\n return 12 // n;\n}\nint answer(int n) = trace(n);")
        output = self.cli("--check-api", self.base, code=1)
        for word in ("trace", "println", "lib.uf", "API incompatible"):
            self.assertIn(word, output)
        report = json.loads(self.cli("--api-json", "--check-api", self.base, code=1))
        self.assertFalse(report["compatible"])
        self.assertEqual([(c["kind"], c["detail"]) for c in report["changes"]],
                         [("effect-added", "Console"), ("effect-added", "DivisionByZero")])

    def test_caught_failures_are_not_escaping_effects(self):
        old = self.snapshot("Result<int, DivisionByZero> answer(int i) = try (12 // i);")
        new = self.snapshot("Result<int, IndexOutOfBounds | DivisionByZero> answer(int i) = try (12 // [1,0][i]);")
        save(self.base, old)
        diff = json.loads(self.cli("--check-api", self.base, "--api-json", code=1))
        self.assertEqual(diff["changes"], [dict(export="answer", path="return.Err", kind="failure-added",
                                                detail="IndexOutOfBounds", breaking=True)])
        self.assertTrue(api.compare(new, old)["compatible"])

    def test_input_and_output_variance(self):
        def version(t):
            return self.snapshot(f"Result<int, {t}> answer(Result<int, {t}> value) = value;")
        for a, b in (("Never", "DivisionByZero"), ("DivisionByZero", "MathError"), ("MathError", "Failure")):
            small, large = version(a), version(b)
            for old, new, path in ((small, large, "return.Err"), (large, small, "parameter[1].Err")):
                changes = api.compare(old, new)["changes"]
                self.assertEqual([c["path"] for c in changes if c["breaking"]], [path])

    def test_nested_result(self):
        old = self.snapshot("Result<Result<int, Never>, Never> answer(int i) = try (try i);")
        new = self.snapshot("Result<Result<int, DivisionByZero>, Never> answer(int i) = try (try (12 // i));")
        self.assertEqual([c["path"] for c in api.compare(old, new)["changes"]], ["return.Ok.Err"])

    def test_natural_guard_and_precondition(self):
        old = self.snapshot("int answer(int n) where {} = n;")
        natural = self.snapshot("int answer(nat n) = n;")
        guarded = self.snapshot("int answer(int n) where n != 0 = n;")
        self.assertFalse(api.compare(old, natural)["compatible"])
        self.assertTrue(api.compare(natural, old)["compatible"])
        self.assertEqual(api.compare(old, guarded)["changes"][0]["detail"], "PreconditionViolation")
        self.assertTrue(api.compare(guarded, old)["compatible"])

    def test_async_through_private_call(self):
        def version(promise):
            method = {"params": ["String"], "result": "bool"}
            if promise:
                method["promise"] = True
            bindings = dict(format="unifer.npm/1", package="example", style="namespace", methods={"contains": method})
            return self.snapshot('import "npm:example" as ext;\nprivate bool inner(String x) = '
                                 + ("await " if promise else "") + "ext.contains(x);\nbool answer(String x) = inner(x);",
                                 npm={"example": dict(version="1.2.3", bindings=bindings)})
        a, b = version(False), version(True)
        for old, new in ((a, b), (b, a)):
            diff = api.compare(old, new)
            self.assertFalse(diff["compatible"])
            self.assertEqual([c["kind"] for c in diff["changes"]], ["async-changed"])

    def test_export_and_signature_changes(self):
        old = self.snapshot("int answer() = 1;")
        new = self.snapshot("int answer() = 1;\nvoid more() {}", ("answer", "more"))
        self.assertTrue(api.compare(old, new)["compatible"])
        changed = self.snapshot("bool answer(int n) = true;")
        diff = api.compare(new, changed)
        self.assertEqual([c["kind"] for c in diff["changes"] if c["breaking"]],
                         ["arity-changed", "type-changed", "export-removed"])

    def test_invalid_or_incomplete_metadata_fails_closed(self):
        old = self.snapshot("int answer() = 1;")
        for data in (dict(unifer={"effects": {}}), dict(old, format="unifer.api/2"),
                     dict(old, exports={"answer": dict(old["exports"]["answer"], effects=["Typo"])}),
                     dict(old, exports={"answer": dict(old["exports"]["answer"], returns=["int"])}),
                     dict(old, exports={}), dict(unifer={"api": old}, name="wrong", version="0.1.0")):
            save(self.base, data)
            with self.assertRaises(PackageError):
                api.load(self.base)
        self.base.write_text('{"exports": {}, "exports": {}}')
        self.assertIn("duplicate JSON key", self.cli("--check-api", self.base, code=2))
        save(self.base, dict(old, name="other"))
        self.assertIn("mismatch", self.cli("--check-api", self.base, code=2))

    def test_example_baseline(self):
        examples = ROOT / "extension" if (ROOT / "extension").exists() else ROOT / "examples"
        project = examples / "npm/heading-ids"
        vm = Machine.from_file(project)
        vm.prepare()
        current = npm_library.describe(vm)[0]["unifer"]["api"]
        self.assertEqual(current, api.load(project / "api.json"))

    def test_combined_dry_run(self):
        old = self.snapshot("int answer(int n) = n;")
        save(self.base, old)
        self.assertIn("API compatible", self.cli("--check", "--build-lib", "dist", "--check-api", self.base))
        self.assertFalse((self.root / "dist").exists())
        self.cli("--check-api", self.base, "--emit-js", code=2)
        self.cli("--api-json", code=2)

    @unittest.skipUnless(shutil.which("tsc"), "TypeScript required")
    def test_guard_preserves_existing_build(self):
        old = self.snapshot("int answer(int n) = n;")
        dist = self.root / "dist"
        self.cli("--build-lib", dist)
        self.assertEqual(api.load(dist), old)
        self.assertEqual(api.load(dist / "package.json"), old)
        files = {p.name: p.read_bytes() for p in dist.iterdir()}
        self.project("int answer(int n) = 12 // n;")
        self.assertIn("DivisionByZero", self.cli("--build-lib", dist, "--check-api", dist, code=1))
        self.assertEqual({p.name: p.read_bytes() for p in dist.iterdir()}, files)


if __name__ == "__main__":
    unittest.main()
