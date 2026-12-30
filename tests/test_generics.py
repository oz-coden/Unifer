"""Generic substitution, contextual callbacks, and effect propagation."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unifer import Machine, StaticError

LIB = (ROOT / "examples/generics.uf").read_text(encoding="utf-8")
DEFS = LIB.split("void main()")[0]


def execute(body):
    machine = Machine(DEFS + 'void main() {\n' + body + '\n}')
    with redirect_stdout(StringIO()) as buf:
        machine.run()
    return buf.getvalue().splitlines()


class GenericTests(unittest.TestCase):
    def test_program(self):
        m = Machine(LIB)
        with redirect_stdout(StringIO()) as buf:
            m.run()
        self.assertEqual(buf.getvalue().splitlines(), ["score=45", "9", "finish"])
        self.assertEqual(m.effects["scaled"], [])
        self.assertEqual(m.effects["twice"], ["effectOf(f)"])
        self.assertEqual(m.effects["last"], ["IndexOutOfBounds"])

    def test_named_and_concrete(self):
        self.assertEqual(execute("""
            println(apply(x: 3, f: increment));
            println(apply<int, int>(multiply(4, _), 7));
            println(apply((int n) => n + 1, 4));
            println(last<int>([8, 9]));
        """), ["4", "28", "5", "9"])

    def test_explicit_arity_and_types(self):
        for value, error in [
            ("apply<int>(increment, 3)", "expected 2 type arguments"),
            ("increment<int>(3)", "expected 0 type arguments"),
            ("apply<int, String>(x => x, 1)", "expected .*String"),
            ('apply(increment, "oops")', "expected .*String"),
            ('apply(x => x * 2, "oops")', "expected a number"),
            ('twice(x => "hello", 42)', "expected .*int"),
            ('last<int>(["s"])', "expected"),
            ('apply(multiply, 1)', "expected"),
            ('last([])', "cannot infer"),
        ]:
            with self.subTest(value=value), self.assertRaisesRegex(StaticError, error):
                execute(f"println({value});")

    def test_independent_calls(self):
        m = Machine("""
            T identity<T>(T x) = x;
            void main() {
                int a = identity(42);
                String b = identity("ok");
                println($"{a} {b}");
            }
        """)
        with redirect_stdout(StringIO()) as output:
            m.run()
        self.assertEqual(output.getvalue(), "42 ok\n")

    def test_inferred_result(self):
        for expr in ('apply(increment, 2)', 'last([1,2])', 'twice(x => x+1, 2)'):
            with self.subTest(expr=expr), self.assertRaisesRegex(StaticError, "expected String"):
                execute("String wrong = " + expr + ";")

    def test_function_values(self):
        self.assertEqual(execute("""
            (int) -> int op = increment;
            println(op(7));
        """), ["8"])
        for stmt in ('auto op = increment;\nprintln(op("bad"));',
                     'auto op = multiply(2, _);\nprintln(op(true));',
                     '(int) -> int op = x => x;\nprintln(op("bad"));',
                     '(int) -> String wrong = increment;'):
            with self.subTest(stmt=stmt), self.assertRaisesRegex(StaticError, "expected"):
                execute(stmt)

    def test_callback_context(self):
        source = "T identity<T>(T x) = x;\n" + DEFS + """
        void main() {
            auto id = identity;
            int m = id(3);
            String text = apply(identity, "ok");
            auto twiceIt = x => x * 2;
            println(apply(twiceIt, m));
            println(text);
        }
        """
        with redirect_stdout(StringIO()) as buf:
            Machine(source).run()
        self.assertEqual(buf.getvalue(), "6\nok\n")
        with self.assertRaisesRegex(StaticError, "expected a number"):
            Machine(source.replace("twiceIt, m", "twiceIt, text")).run(check_only=True)

    def test_generic_body(self):
        with self.assertRaisesRegex(StaticError, "expected T"):
            Machine("T invalid<T>(T x) = 3;").run(check_only=True)

    def test_comparable(self):
        src = 'T choose<T>(T x, T y) where T: Comparable<T> = x < y ? x : y;\n'
        with self.assertRaisesRegex(StaticError, "Comparable"):
            Machine(src + 'bool b() = choose(true, false);').run(check_only=True)

    def test_callback_effect_cannot_escape(self):
        extra = """
            int trace(int scale, int x) {
                println(x);
                return x * scale;
            }
        """
        for expr in ("twice(trace(2, _), 1)", "apply<int, int>(trace(2, _), 1)"):
            with self.subTest(expr=expr), self.assertRaisesRegex(StaticError, "Console"):
                Machine(DEFS + extra + "int leak() where {} = " + expr + ";").run(check_only=True)


if __name__ == "__main__":
    unittest.main()
