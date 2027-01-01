"""Check library upgrades against a resolved consumer without executing it."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "extension" if (ROOT / "extension").exists() else ROOT / "examples"
CORE = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
sys.path.insert(0, str(CORE))
from contract_review import Review
from grammar.parser import check
from frontend import check_effects
from package_manifest import save, PackageError
from unifer import Machine, StaticError
import consumer_api

OLD = """namespace Calc;
public Result<int, DivisionByZero> compute(int i) = try (12 // i);
"""
APP = """import "pkg:Calc" as math;
use math::compute as find;
int read(int i) where {} {
    auto result = find(i);
    return match (result) { Ok(n) => n, Err(DivisionByZero) => 0 };
}
int quiet(int i) where {} = read(i);
void main() = println(quiet(0));
"""


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        shutil.copytree(EXAMPLES / "upgrade", self.root, dirs_exist_ok=True)
        self.lib = self.root / "calc"
        self.app = self.root / "main.uf"
        self.source = self.lib / "lib.uf"

    def inspect(self, src):
        self.app.write_text(src, encoding="utf-8")
        return consumer_api.inspect(Machine.from_file(self.root), Machine.from_file(self.lib).project)

    def cli(self, *args, code=1):
        p = subprocess.run([sys.executable, "-B", "-X", "utf8", str(CORE / "unifer.py"),
                            "--check-api", "api.json", "--consumer", ".", *args, "calc"],
                           cwd=self.root, capture_output=True, encoding="utf-8", timeout=90)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(p.returncode, code, p.stderr + p.stdout)
        return p.stderr if code == 2 else p.stdout

    def test_multiple_sites_with_alias_and_local(self):
        self.app.write_text(APP, encoding="utf-8")
        report = json.loads(self.cli("--api-json"))
        self.assertFalse(report["compatible"])
        result = report["consumer"]
        self.assertTrue(result["complete"])
        self.assertFalse(result["ok"])
        first, branch, outer = result["diagnostics"]
        self.assertEqual([(i["kind"], i["line"], i["column"]) for i in (first, branch, outer)],
                         [("effect-bound", 3, 17), ("missing-case", 5, 12), ("effect-bound", 7, 18)])
        self.assertEqual(branch["items"], ["Err(IndexOutOfBounds)"])
        steps = branch["evidence"][0]["steps"]
        self.assertEqual((steps[0]["label"], steps[0]["column"]), ("Calc::compute", 19))
        self.assertEqual(steps[1]["file"], str(self.source))
        self.assertIn("where {Console}", first["hint"])
        self.assertEqual([s["label"] for s in outer["evidence"][0]["steps"]],
                         ["read", "Calc::compute", "println"])

    def test_migrated_application_is_not_a_compatible_release(self):
        report = json.loads(self.cli("--api-json"))
        self.assertFalse(report["compatible"])
        self.assertTrue(report["consumer"]["ok"])
        self.assertEqual(report["consumer"]["diagnostics"], [])
        self.assertIn("main.uf (OK)", self.cli())

    def test_original_version_and_baseline(self):
        self.source.write_text(OLD, encoding="utf-8")
        self.app.write_text(APP, encoding="utf-8")
        report = json.loads(self.cli("--api-json", code=0))
        self.assertEqual(report["changes"], [])
        self.assertTrue(report["consumer"]["ok"])

    def test_narrower_error_can_make_an_arm_impossible(self):
        self.source.write_text(OLD, encoding="utf-8")
        report = json.loads(self.cli("--api-json"))
        self.assertTrue(report["compatible"])
        problem, = report["consumer"]["diagnostics"]
        self.assertEqual(problem["kind"], "impossible-case")
        self.assertEqual(problem["items"], ["Err(IndexOutOfBounds)"])
        self.assertIn("unreachable", problem["hint"])
        self.assertIn("impossible pattern", self.cli("--build-lib", "dist"))
        self.assertFalse((self.root / "dist").exists())

    def test_guards_and_coverage(self):
        partial = APP.replace("where {}", "where {IO}").replace("Err(DivisionByZero)", "Err(_) if true")
        issue, = self.inspect(partial)["diagnostics"]
        self.assertEqual(issue["items"], ["Err(DivisionByZero)", "Err(IndexOutOfBounds)"])
        for case in ("Err(_)", "Err(Failure)", "_"):
            self.assertTrue(self.inspect(partial.replace("Err(_) if true", case))["ok"])

    def test_transitive_files_and_restored_lock(self):
        (self.root / "other.uf").write_text(APP.split("void main")[0].replace("int quiet", "public int quiet"))
        src = 'import "other.uf";\nvoid main() = println(quiet(0));'
        issues = self.inspect(src)["diagnostics"]
        self.assertEqual(len(issues), 3)
        self.assertEqual({Path(i["file"]).name for i in issues}, {"other.uf"})
        for folder in (self.root, self.lib):
            p = Machine.from_file(folder).project
            save(folder / "unifer.lock.json", p.packages.lock(p))
        self.assertIn("other.uf:5:12", self.cli("--locked"))
        self.source.write_text(OLD)
        self.assertIn("lock mismatch", self.cli("--locked", code=2))

    def test_wrong_or_unused_dependency(self):
        self.app.write_text("void main() {}")
        self.assertIn("must import", self.cli(code=2))
        self.app.write_text(APP)
        copy = self.root / "copy"
        shutil.copytree(self.lib, copy)
        with self.assertRaisesRegex(PackageError, "must import"):
            consumer_api.inspect(Machine.from_file(self.root), Machine.from_file(copy).project)

    def test_unrelated_error_stops_checking_without_running_main(self):
        result = self.inspect(APP + "int extra() = unknownName;\n")
        self.assertFalse(result["complete"])
        self.assertFalse(result["ok"])
        self.assertIn("check-error", [p["kind"] for p in result["diagnostics"]])
        broken = self.inspect(APP + "int oops() = ;")
        self.assertFalse(broken["complete"])
        self.assertEqual(broken["diagnostics"][0]["kind"], "syntax-error")

    def test_try_recheck_and_execution_barrier(self):
        source = """int f(int d) = match (try (1 // d)) { Ok(x) => x };
void main() = println(f(0));"""
        vm = Machine(source)
        tree, review = check(source, tree=True), Review(source)
        checker = vm.resolve(tree, review=review)
        check_effects(checker)
        issue, = review.ordered()
        self.assertEqual(issue.items, ("Err(DivisionByZero)",))
        with self.assertRaisesRegex(StaticError, "cannot be used"):
            vm.analyze(tree, checker)
        with self.assertRaisesRegex(StaticError, "missing Err"):
            vm.run()

    def test_only_the_unhandled_try_site_is_traced(self):
        self.source.write_text("namespace Calc;\npublic int compute(int i) = 12 // i;")
        result = self.inspect("""import "pkg:Calc" as calc;
int read(int i) where {} {
    auto fallback = (try (2 // i)).orElse(0);
    auto attempt = try calc::compute(i);
    return match (attempt) { Ok(x) => x };
}""")
        issue, = result["diagnostics"]
        self.assertEqual(issue["kind"], "missing-case")
        path = issue["evidence"][0]["steps"]
        self.assertEqual([s["label"] for s in path], ["try", "Calc::compute", "// divisor"])
        self.assertEqual(path[0]["line"], 4)
        self.assertEqual(path[-1]["file"], str(self.source))

    def test_effect_clause_after_generic_bound(self):
        source = """int f<T>(T x) where T: Comparable<T>
    where {Failure} {
    println(1);
    return 1;
}"""
        vm, review = Machine(source), Review(source)
        check_effects(vm.resolve(check(source, tree=True), review=review))
        issue, = review.ordered()
        self.assertEqual(issue.offset, source.index("where {"))
        self.assertIn("where {Console, Failure}", issue.hint)


if __name__ == "__main__":
    unittest.main()
