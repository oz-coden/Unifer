"""Cross-engine contracts for the built-in values, source modules and CLI runners."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
sys.path.insert(0, str(RUNTIME))
from unifer import Machine, Fault, StaticError
from valueops import TextFiles


class Toolkit(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name) / "tool.uf"

    def execute(self, body, header="", files=None):
        self.src.write_text(header + "\nvoid main() {\n" + body + "\n}", encoding="utf-8")
        results = []
        for engine in ("ir", "ast"):
            vm = Machine.from_file(self.src, engine=engine)
            if files:
                vm.text_files = files
            with redirect_stdout(StringIO()) as out:
                vm.run()
            results.append((out.getvalue().splitlines(), vm.effects))
        self.assertEqual(*results)
        return results[0][0]

    def cli(self, *args):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", RUNTIME / "unifer.py", *args, self.src],
                              capture_output=True, encoding="utf-8", timeout=30)

    def test_strings(self):
        lines = self.execute('''
println("猫".padStart(4, "😀x"));
println("猫".padEnd(4, "😀x"));
println("😀".repeat(2));
println("aba".replaceFirst("a", "$&"));
println("a😀b".replaceRange(1, 2, "!"));
''')
        self.assertEqual(lines, ["😀x😀猫", "猫😀x😀", "😀😀", "$&ba", "a!b"])
        if shutil.which("node"):
            result = self.cli("--run-js")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), lines)

    def test_patterns(self):
        self.assertEqual(self.execute('''
println("x123".matches("[0-9]+"));
println("x123".findAll("([0-9])+"));
println("a12b3".replaceRegex("[0-9]+", "$1"));
'''), ["false", "['123']", "a$1b$1"])

    def test_errors(self):
        for expr, error in [
                ('"".padEnd(4, "")', "DomainError"), ('"".repeat(-1)', "DomainError"),
                ('"x".repeat(4194305)', "DomainError"), ('"x".matches("[")', "FormatError"),
                ('"x".replaceRange(1, 2, "")', "IndexOutOfBounds"),
                ("new Date(2023, 2, 29)", "DomainError"), ("new Time(24, 0, 0)", "DomainError")]:
            with self.subTest(expr=expr), self.assertRaisesRegex(Fault, error):
                self.execute(f"println({expr});")

    def test_calendar(self):
        self.assertEqual(self.execute('''
Date d = new(2024, 2, 28);
auto a = new DateTime(d, new Time(23, 59, 59));
auto b = a.plus(new Duration(1));
println(b.date());
println(b.time());
println(b.until(a).seconds());
println(d.daysUntil(d.plusDays(2)));
println(d == b.date());
'''), ["2024-02-29", "00:00:00", "-1", "2", "false"])

    def test_effects(self):
        for expr, effect in [('utcNow()', "Clock"), ('new Path("dir").list()', "FileRead"),
                             ('assert(true)', "AssertionError"), ('"a".matches(".")', "FormatError")]:
            with self.subTest(expr=expr), self.assertRaisesRegex(StaticError, effect):
                Machine('void main() where {} {\n' + ('' if expr.startswith('assert') else '_ = ')
                        + expr + ';\n}').run(check_only=True)

    def test_grants(self):
        root = self.src.parent
        folder = root / "data"
        folder.mkdir()
        (folder / "z").touch()
        (folder / "a").touch()
        files = TextFiles([root / "absent"], [], [folder])
        self.assertEqual(self.execute('''
Path p = new("data");
println(p.exists());
println(p.list());
println(p.join("a").exists());
println(new Path("absent").exists());
println(readText("a"));
println(p.join("test.uf").extension());
''', files=files), ["Ok(true)", "Ok(['a', 'z'])", "Err(PermissionDenied)", "Ok(false)",
                     "Err(PermissionDenied)", ".uf"])
        self.assertEqual(self.cli("--allow-list", folder).stdout.splitlines()[1], "Ok(['a', 'z'])")

    def test_structures(self):
        self.assertEqual(self.execute('''
auto q = new Queue<int>().enqueue(1).enqueue(2);
auto (x, rest) = q.dequeue();
println(x);
println(rest.toArray());
println(q.toArray());
println(new Stack<int>().push(1).push(2).pop()[0]);
println(new Deque<int>().popBack()[0]);
println(new Deque<int>().pushFront(1).pushBack(2).popBack()[1].toArray());
auto pq = new PriorityQueue<int>().enqueue(9, 2).enqueue(5, 1).enqueue(6, 1);
println(pq.peek());
println(pq.dequeue()[1].toArray());
''', '''import "std:structures";
use structures.{Queue, Stack, Deque, PriorityQueue};'''),
                         ["Some(1)", "[2]", "[1, 2]", "Some(2)", "None", "[1]", "Some(5)", "[6, 9]"])

    def test_linear(self):
        self.assertEqual(self.execute('''
auto a = new Matrix([[1, 2, 3], [4, 5, 6]]);
println((a * a.transpose()).rows);
auto z = new Complex(2, 3);
println(z * z.conjugate() == new Complex(13, 0));
println((new Vector([1, 2]) + new Vector([2, 4])).scale(1 / 3).values);
''', '''import "std:linear";
use linear.{Matrix, Complex, Vector};'''), ["[[14, 32], [32, 77]]", "true", "[1, 2]"])

    def test_dimensions(self):
        for expr, error in [("new Matrix([[1], [2, 3]])", "InvariantViolation"),
                            ("new Matrix([])", "InvariantViolation"),
                            ("new Vector([1]).dot(new Vector([1, 2]))", "PreconditionViolation")]:
            with self.subTest(expr=expr), self.assertRaisesRegex(Fault, error):
                self.execute(f"println({expr});", 'import "std:linear";\nuse linear.{Matrix, Vector};')

    def test_stats(self):
        self.assertEqual(self.execute('''
println(stats.median([]));
println(stats.median([4, 1, 3, 2]));
println(stats.median([1, 7, 5]));
println(stats.variance([1, 1, 2]));
println(stats.stddev([1, 3]));
println(stats.stddev([]));
''', 'import "std:stats";'), ["None", "Some(2.5)", "Some(5)", "Some(2/9)", "Some(1)", "None"])

    def test_runner(self):
        self.src.write_text('''
void main() {
    println("unexpected");
}
void test_bad() {
    assertEqual(true, 1);
}
void test_good() {
    assert(true);
}
void bench_small() {
    _ = "x".repeat(4);
}
''', encoding="utf-8")
        suite = self.cli("--test")
        self.assertEqual(suite.returncode, 1)
        self.assertIn("FAIL test_bad", suite.stdout)
        self.assertIn("PASS test_good", suite.stdout)
        self.assertNotIn("unexpected", suite.stdout)
        bench = self.cli("--bench", "3")
        self.assertEqual(bench.returncode, 0, bench.stderr)
        self.assertIn("3 iterations", bench.stdout)
        self.assertNotIn("test_bad", bench.stdout)
        self.assertNotEqual(self.cli("--bench", "0").returncode, 0)

    def test_missing_cases(self):
        self.src.write_text('void main() {}', encoding="utf-8")
        result = self.cli("--test")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no test_", result.stderr)
