"""Eager array operations, callback effects, composition and positional spread."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unifer import Machine, Unsupported

PROGRAM = (ROOT / "examples/arrays.uf").read_text(encoding="utf-8")
LIB = PROGRAM.split("void main()")[0] + """
int log(int x) {
    println(x);
    return x;
}
T identity<T>(T x) = x;
"""


def execute(body, defs=""):
    vm = Machine(LIB + defs + "\nvoid main() {\n" + body + "\n}")
    with redirect_stdout(StringIO()) as out:
        vm.run()
    return out.getvalue().splitlines()


class ArrayTests(unittest.TestCase):
    def test_program(self):
        with redirect_stdout(StringIO()) as out:
            Machine(PROGRAM).run()
        self.assertEqual(out.getvalue().splitlines(), ["21", "5", "12"])

    def test_functions_and_lambdas(self):
        self.assertEqual(execute("""
            auto a = [1, 2, 3];
            auto b = map(a, x => x * 3);
            println(fold(filter(b, x => x > 3), 1, (acc, x) => acc * x));
            println(a);
            println(a.map(x => x > 1));
            println(a.fold("", (s, x) => $"{s}{x}"));
        """), ["54", "[1, 2, 3]", "[false, true, true]", "123"])

    def test_empty(self):
        self.assertEqual(execute("""
            Array<int> a = [];
            println(a.map(log));
            println(a.filter(n => n > 0).fold(17, add));
        """), ["[]", "17"])

    def test_compose_order_and_delay(self):
        self.assertEqual(execute("""
            auto f = log >> double >> log;
            println("ready");
            println(f(4));
            println([1, 2].map(identity >> increment));
            println([3].map((x => x + 1) >> double));
            println([3].map(add(4, _) >> double));
        """), ["ready", "4", "8", "8", "[2, 3]", "[8]", "[14]"])

    def test_effects(self):
        src = LIB + """
            Array<int> transform(Array<int> xs, (int) -> int f)
                where {effectOf(f)} = xs.map(f >> increment);
            void deferred() where {} {
                auto unused = log >> increment;
            }
            Array<int> run() = transform([1], log);
        """
        vm = Machine(src)
        vm.run(check_only=True)
        self.assertEqual(vm.effects["transform"], ["effectOf(f)"])
        self.assertEqual(vm.effects["run"], ["Console"])
        self.assertEqual(vm.effects["deferred"], [])
        for expr in ("[1].map(log >> double)", "[1].filter(x => log(x) > 0)",
                     "[1].fold(0, (n, x) => log(n + x))", "(double >> log)(1)"):
            with self.subTest(expr=expr), self.assertRaisesRegex(Unsupported, "Console"):
                Machine(LIB + "void bad() where {} {\n _ = " + expr + ";\n}").run(True)

    def test_stop_on_failure(self):
        self.assertEqual(execute("""
            auto r = try [2, 0, 3].map(x => 1 / log(x));
            println(r.orElse([]));
        """), ["2", "0", "[]"])

    def test_spread_once(self):
        self.assertEqual(execute("""
            println(add(...pair()));
            println([log(1), ...pair(), log(4)]);
            println([0, ...(1, 2), ...[3, ...[4]]]);
            println(add(...(3, 4)));
        """, """
            Array<int, 2> pair() {
                println("pair");
                return [2, 3];
            }
        """), ["pair", "5", "1", "pair", "4", "[1, 2, 3, 4]", "[0, 1, 2, 3, 4]", "7"])

    def test_dynamic_length(self):
        self.assertEqual(execute("""
            auto a = [0, 1, 2].filter(x => x > 0);
            println([0, ...a]);
        """), ["[0, 1, 2]"])
        with self.assertRaisesRegex(Unsupported, "statically known"):
            execute("println(add(...[1, 2].filter(x => true)));")
        with self.assertRaisesRegex(Unsupported, "Array<int, 2>"):
            execute("Array<int, 2> a = [1, 2, 3];")

    def test_diagnostics(self):
        for expr in ("[1].filter(x => x)", "[1].map(add)", "[true].map(double)",
                     "[1].fold(0, (a, x) => true)", "add >> double", "double >> 1",
                     "[1].map(x => println(x))", "[...1]", "add(...[1])",
                     "double >> ((String x) => x)", "true >> 1"):
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                Machine(LIB + "void main() {\n _ = " + expr + ";\n}").run(True)

    def test_integer_shifts(self):
        self.assertEqual(execute("""
            println(8 >> 2);
            println(1 << 3);
            println((try (3 >> -1)).orElse(0));
        """), ["2", "8", "0"])


if __name__ == "__main__":
    unittest.main()
