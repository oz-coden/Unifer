"""Two-version diagnostics must depend on the library, not a second copy of the app."""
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
from package_manifest import save, read_json
from unifer import Machine


STALE = """import "pkg:Calc" as q;
int read(int i) where {} {
    auto r = q::compute(i);
    return match (r) { Ok(n) => n };
}
int already() where {} {
    println(1);
    return 2;
}
void main() = println(read(0));
"""


class ConsumerDelta(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "consumer"
        shutil.copytree(EXAMPLES / "upgrade", self.root)
        self.previous = self.root.parent / "previous"
        (self.root / "previous").rename(self.previous)
        self.app = self.root / "main.uf"
        self.lib = self.root / "calc"
        self.new = self.lib / "lib.uf"
        self.old = self.previous / "lib.uf"

    def cli(self, *args, code=1):
        p = subprocess.run([sys.executable, "-B", "-X", "utf8", str(CORE / "unifer.py"),
                            "--consumer", ".", "--previous-lib", self.previous, *args, "calc"],
                           cwd=self.root, capture_output=True, encoding="utf-8", timeout=90)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(p.returncode, code, p.stderr + p.stdout)
        return p.stderr if code == 2 else p.stdout

    def report(self, *args, **kwargs):
        return json.loads(self.cli("--api-json", *args, **kwargs))["consumer"]

    def test_split_match_and_frozen_source(self):
        self.app.write_text(STALE)
        base = self.root.parent
        def snapshot():
            return {f: f.read_bytes() for f in base.rglob("*") if f.is_file()}
        before = snapshot()
        report = self.report("--check-api", "api.json")
        self.assertEqual(report["comparison"]["counts"], dict(new=2, existing=2, resolved=0, unknown=0))
        issues = report["diagnostics"]
        self.assertEqual([(d["line"], d["items"][0], d["status"]) for d in issues], [
            (2, "Console", "new"), (4, "Err(DivisionByZero)", "existing"),
            (4, "Err(IndexOutOfBounds)", "new"), (6, "Console", "existing")])
        self.assertEqual(snapshot(), before)

    def test_filter_keeps_only_new_items(self):
        self.app.write_text(STALE)
        only = self.report("--new-only")
        self.assertEqual([d["items"] for d in only["diagnostics"]], [["Console"], ["Err(IndexOutOfBounds)"]])
        text = self.cli("--new-only")
        self.assertIn("NEW ", text)
        self.assertNotIn("EXISTING ", text)
        self.assertNotIn("missing Err(DivisionByZero)", text)

    def test_same_effect_bound_two_causes(self):
        self.app.write_text('import "pkg:Calc";\nint read(int i) where {} = Calc::compute(i).orElse(1) // i;')
        report = self.report("--new-only")
        issue, = report["diagnostics"]
        self.assertEqual(issue["items"], ["Console"])
        self.assertEqual([e["name"] for e in issue["evidence"]], ["Console"])
        self.assertEqual(report["comparison"]["counts"]["existing"], 1)

    def test_migrated_app_and_removed_diagnostic(self):
        report = self.report()
        self.assertTrue(report["ok"])
        removed, = report["comparison"]["previousOnly"]
        self.assertEqual(removed["status"], "resolved")
        self.assertEqual(removed["items"], ["Err(IndexOutOfBounds)"])
        self.assertEqual(removed["evidence"][0]["steps"][-1]["file"], str(self.old))
        self.assertEqual(self.report("--new-only")["comparison"]["previousOnly"], [])

    def test_existing_errors_still_stop_build(self):
        self.app.write_text(STALE)
        self.old.write_text("\n\n" + self.new.read_text())
        report = self.report("--new-only")
        self.assertFalse(report["ok"])
        self.assertEqual(report["diagnostics"], [])
        self.assertEqual(report["comparison"]["counts"]["existing"], 4)
        self.cli("--new-only", "--build-lib", "dist")
        self.assertFalse((self.root / "dist").exists())

    def test_unchanged_contract_success(self):
        self.old.write_text("\n" + self.new.read_text())
        self.assertTrue(self.report(code=0)["ok"])

    def test_unfinished_previous_pass_is_not_a_regression(self):
        self.old.write_text("namespace Calc;\npublic int compute(int i) = i;")
        self.app.write_text(STALE)
        result = self.report()
        self.assertFalse(result["comparison"]["previousComplete"])
        self.assertEqual(result["comparison"]["counts"]["new"], 0)
        self.assertEqual({d["status"] for d in result["diagnostics"]}, {"unknown"})

    def test_removed_use_does_not_claim_resolution(self):
        self.new.write_text("namespace Calc;\npublic int changed(int i) = i;")
        manifest = read_json(self.lib / "unifer.json")
        manifest["library"]["exports"] = ["changed"]
        save(self.lib / "unifer.json", manifest)
        result = self.report()
        self.assertFalse(result["complete"])
        self.assertEqual(result["comparison"]["counts"]["resolved"], 0)
        self.assertEqual(result["diagnostics"][0]["kind"], "module-error")
        self.assertEqual(result["diagnostics"][0]["status"], "new")

    def test_capture_identity_is_local_to_the_consumer(self):
        self.app.write_text("""import "pkg:Calc";
int quiet(int x) = x;
int outer((int) -> int f) {
    auto saved = f;
    int inner((int) -> int f) where {effectOf(f)} = saved(0);
    return inner(quiet);
}
""")
        current = self.report()
        issue, = current["diagnostics"]
        self.assertEqual(issue["status"], "existing")
        self.assertIn("main.uf:3:", issue["items"][0])

    def test_mismatch_and_lock_checks(self):
        self.old.write_text("\n" + self.new.read_text())
        self.assertIn("does not match", self.cli("--check-api", "api.json", code=2))
        for path in (self.lib, self.root, self.previous):
            p = Machine.from_file(path).project
            save(path / "unifer.lock.json", p.packages.lock(p))
        self.assertTrue(self.report("--locked", code=0)["ok"])
        save(self.previous / "unifer.lock.json", {})
        self.assertIn("lock mismatch", self.cli("--locked", code=2))

    def test_transitive_package_and_previous_helper(self):
        middle = self.root / "middle"
        middle.mkdir()
        m = read_json(self.root / "unifer.json")
        m["dependencies"] = {"Bridge": dict(path="middle", version="0.1.0")}
        save(self.root / "unifer.json", m)
        save(middle / "unifer.json", dict(name="Bridge", version="0.1.0", entry="bridge.uf",
              dependencies={"Calc": dict(path="../calc", version="0.2.0")}))
        (middle / "bridge.uf").write_text('namespace Bridge;\nimport "pkg:Calc";\n'
                                          'public int run(int i) = Calc::compute(i).orElse(0);')
        self.app.write_text('import "pkg:Bridge";\nint start() where {} = Bridge::run(2);')
        (self.previous / "helper.uf").write_text("namespace Calc;\ninternal int twice(int i) = i * 2;")
        self.old.write_text('namespace Calc;\nimport "helper.uf";\n'
                            'public Result<int, DivisionByZero> compute(int i) = try (twice(i) // i);')
        report = self.report()
        issue, = report["diagnostics"]
        self.assertTrue(report["comparison"]["previousOk"])
        self.assertEqual(issue["status"], "new")
        self.assertEqual([s["label"] for s in issue["evidence"][0]["steps"]],
                         ["Bridge::run", "Calc::compute", "println"])


if __name__ == "__main__":
    unittest.main()
