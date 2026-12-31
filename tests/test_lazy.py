"""Lazy evaluation, cache visibility, callback effects and parallel ordering."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, get_ident
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
sys.path.insert(0, str(RUNTIME))
import lazy_ops
from objects import Fault
from unifer import Machine, StaticError, Function


def program(body, header=""):
    return header + "\nvoid main() {\n" + body + "\n}"


def execute(body, header=""):
    results = []
    for engine, optimize in (("ir", True), ("ir", False), ("ast", False)):
        vm = Machine(program(body, header), engine=engine, optimize=optimize)
        with redirect_stdout(StringIO()) as output:
            vm.run()
        results.append((output.getvalue().splitlines(), vm.effects))
    assert results[0] == results[1] == results[2], results
    return results[0][0]


class LazyTests(unittest.TestCase):
    def test_take_and_replay(self):
        self.assertEqual(execute("""
Stream<int> ns = generate(1, n => n + 1);
auto xs = ns.filter(n => n % 2 == 0).drop(1).take(3).map(n => n * n);
println(xs.toArray());
println(xs.first());
foreach (int x in xs) {
    println(x);
}
println((1..1000000000000000).lazy().take(3).toArray());
"""), ["[16, 36, 64]", "Some(16)", "16", "36", "64", "[1, 2, 3]"])

    def test_short_circuit(self):
        self.assertEqual(execute("""
auto bad = generate(1, n => 1 // (n - 1));
println(bad.take(1).toArray());
println(bad.take(0).first());
auto xs = [2, 0, 1].lazy().map(x => 10 // x);
println(xs.first());
println(xs.take(0).toArray());
println(try xs.toArray());
println(try bad.take(2).toArray());
println(try bad.take(-1));
println(try bad.drop(-1));
"""), ["[1]", "None", "Some(5)", "[]", "Err(DivisionByZero)", "Err(DivisionByZero)",
       "Err(DomainError)", "Err(DomainError)"])

    def test_unfold(self):
        self.assertEqual(execute("""
auto xs = unfold(3, next);
println(xs.take(8).toArray());
println(unfold(0, next).first());
println([1, 2, 3].lazy().takeWhile(n => n < 3).flatMap(n => [n, -n]).toArray());
auto fib = generate((0, 1), p => (p[1], p[0] + p[1]));
println(fib.take(7).map(p => p[0]).toArray());
""", 'Option<(String, int)> next(int n) = n == 0 ? None : Some((toString(n), n - 1));'),
                         ["['3', '2', '1']", "None", "[1, -1, 2, -2]", "[0, 1, 1, 2, 3, 5, 8]"])

    def test_effect_boundary(self):
        vm = Machine("""
Sequence<int> deferred() where {} = [0].lazy().map(n => 1 // n);
Option<int> first(Sequence<int> xs) = xs.first();
void main() {}
""")
        vm.run(check_only=True)
        self.assertEqual(vm.effects["deferred"], [])
        self.assertIn("Failure", vm.effects["first"])
        header = "int log(int n) {\nprintln(n);\nreturn n;\n}\nint indirect(int n) = log(n);"
        for expr in ("generate(0, log)", "memoize(indirect)", "[1].lazy().map(n => log(n))",
                     "[1].parallelMap(indirect)", "[1].parallelFilter(n => log(n) > 0)",
                     "generate(1, n => utcNow().date().year())"):
            with self.subTest(expr=expr), self.assertRaisesRegex(StaticError, "side-effect-free"):
                Machine(program("_ = " + expr + ";", header)).run(check_only=True)

    def test_bad_types(self):
        for expr in ("generate(0, n => n + 1).toArray()", "generate(1, n => true)",
                     "unfold(1, n => Some(n))", "unfold(1, n => Some((n, false)))",
                     "[1].lazy().take(true)", "[1].lazy().filter(n => n)",
                     "[1].lazy().flatMap(n => n)", "memoize(2)", "memoize((int n) => n, true)",
                     "[1].parallelFilter(x => x)", "[1].parallelMap(x => println(x))"):
            with self.subTest(expr=expr), self.assertRaises(StaticError):
                Machine(program("_ = " + expr + ";")).run(check_only=True)

    def test_memoized_callback(self):
        self.assertEqual(execute("""
auto add = memoize((int a, int b) => a + b, 8);
println(add(3, 5));
auto fn = memoize(square);
println([3, 4, 3].map(fn));
println(fn(4));
println(try memoize(square, 0));
""", "int square(int n) = n * n;"), ["8", "[9, 16, 9]", "16", "Err(DomainError)"])

    def test_hits_eviction_and_failed_calls(self):
        vm = Machine('int divide(int n) = 10 // n;')
        vm.run(check_only=True)
        cached = lazy_ops.Memo(Function("divide"), 2)
        with patch.object(vm, "invoke", wraps=vm.invoke) as calls:
            for x in (1, 2, 1, 5, 2):
                self.assertEqual(vm.call(cached, [(None, x)]), 10 // x)
            self.assertEqual(calls.call_count, 4)
            for _ in range(2):
                with self.assertRaises(Fault):
                    vm.call(cached, [(None, 0)])
            self.assertEqual(calls.call_count, 6)
            self.assertEqual(len(cached.cache), 2)

    def test_map_order_is_visible_to_cache(self):
        self.assertEqual(execute("""
auto f = memoize(keys);
auto m = new Map<int, int>();
println(f(m.put(1, 0).put(2, 0)));
println(f(m.put(2, 0).put(1, 0)));
""", "Array<int> keys(Map<int, int> m) = m.keys();"), ["[1, 2]", "[2, 1]"])

    def test_parallel_values(self):
        self.assertEqual(execute("""
int delta = 3;
auto xs = [4, 1, 4, 2, 3];
println(xs.parallelMap(n => n + delta));
println(xs.parallelFilter(n => n % 2 == 0));
println([1, 2].parallelMap(x => [x, x].parallelMap(i => i * 2)));
Array<int> empty = [];
println(empty.parallelMap(n => n + 1));
println(xs);
println(try [0, 1].parallelMap(n => n == 0 ? 1 // n : [1][n]));
"""), ["[7, 4, 7, 5, 6]", "[4, 4, 2]", "[[2, 2], [4, 4]]", "[]",
       "[4, 1, 4, 2, 3]", "Err(DivisionByZero)"])

    def test_parallel_workers_overlap(self):
        gate = Barrier(2, timeout=5)
        vm = Machine("")
        def call(fn, args):
            gate.wait()
            return get_ident()
        vm.call = call
        result = lazy_ops.parallel(vm, "parallelMap", [1, 2], None)
        self.assertNotEqual(*result)

    def test_process_mode(self):
        source = program("""
println([3, 2, 1].parallelMap(square));
println([4, 5, 3].parallelFilter(odd));
println(try [3, 0, 4].parallelMap(divide));
""", """int square(int n) = n * n;
bool odd(int n) = n % 2 == 1;
int divide(int n) = 1 // n;""")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "parallel.uf"
            path.write_text(source, encoding="utf-8")
            result = subprocess.run([sys.executable, "-B", RUNTIME / "unifer.py", "--parallel-processes", path],
                                    capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["[9, 4, 1]", "[5, 3]", "Err(DivisionByZero)"])
