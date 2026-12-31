"""Call-site conversions and partially applied functions through local aliases."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension").exists() else ROOT
sys.path.insert(0, str(RUNTIME))
from unifer import Machine, StaticError


def program(body):
    return Machine("void main() {\n" + body + "\n}")


class CallbackPaths(unittest.TestCase):
    def test_map_respects_declared_numeric_input(self):
        with redirect_stdout(StringIO()) as output:
            program("""auto f = (rat x) => x === 1r;
            println(f(1));
            println([1].map(f));
            println([1].map((real x) => x === 1f));
            println([1].map(x => x === 1));""").run()
        self.assertEqual(output.getvalue().splitlines(), ["true", "[true]", "[true]", "[true]"])

    def test_multiple_inputs(self):
        with redirect_stdout(StringIO()) as output:
            program("""println([1].mapIndexed((int i, rat x) => i === 0 && x === 1r));""").run()
        self.assertEqual(output.getvalue(), "[true]\n")

    def test_alias_preserves_builtin_inference(self):
        body = "auto f = abs(_);\nauto g = (f);\nauto h = g;\n"
        with self.assertRaisesRegex(StaticError, "expected bool"):
            program(body + "bool x = h(2);").run(check_only=True)
        with self.assertRaisesRegex(StaticError, "expected a number"):
            program(body + 'auto x = h("bad");').run(check_only=True)
        with redirect_stdout(StringIO()) as output:
            program(body + "println(h(-2));").run()
        self.assertEqual(output.getvalue(), "2\n")

    def test_alias_preserves_effect(self):
        machine = Machine("""int parse(String x) where {} {
            auto f = int(_);
            auto g = f;
            return g(x);
        }""")
        with self.assertRaisesRegex(StaticError, "DomainError"):
            machine.run(check_only=True)


HIGHER = """U apply<T, U>((T) -> U f, T x) where {effectOf(f)} = f(x);
T pick<T>(T a, T b) = a;
int noisy(int x) {
    println(x);
    return x;
}
"""


class StoredCallbacks(unittest.TestCase):
    def test_open_builtin_type(self):
        for body, reason in [
            ("auto fs = [abs(_)];\nbool x = fs[0](3);", "expected bool"),
            ('auto p = (abs(_), 1);\nauto y = p[0]("x");', "expected a number"),
            ('auto xs = ["x"].map(abs(_));', "expected a number"),
            ("bool y = [1].map(abs(_))[0];", "expected bool"),
            ("Array<(String) -> int> fs = [abs(_)];", "expected a number"),
            ("(int) -> bool f = abs(_);", "expected .*bool"),
            ("(int) -> int f = abs(_);\nauto x = f(2.5r);", "expected int"),
            ('auto pair = (int(_), 2);\nauto x = pair[0](true);', "cannot be used"),
        ]:
            with self.subTest(body=body), self.assertRaisesRegex(StaticError, reason):
                program(body).run(check_only=True)

    def test_mixed_targets(self):
        for elements in ("abs(_), echo", "echo, abs(_)"):
            with self.subTest(elements=elements), self.assertRaisesRegex(StaticError, "expected a number"):
                Machine("String echo(String x) = x;\nvoid main() {\n auto fs = [" +
                        elements + "];\n}").run(check_only=True)
        for elements in ("abs(_), noisy", "noisy, abs(_)"):
            with self.subTest(elements=elements), self.assertRaisesRegex(StaticError, "Console"):
                Machine(HIGHER + "int f() where {IndexOutOfBounds} {\n auto fs = [" +
                        elements + "];\n return fs[0](1);\n}").run(check_only=True)

    def test_builtin_context(self):
        machine = Machine(HIGHER + """int f() where {} = apply(abs(_), -1);
        Array<int> g() where {} = [-1, 2].map(abs(_));
        Array<int> h() where {} = [1, 2].map(int(_));
        void main() {
            println(f());
            println(g());
            println(h());
        }""")
        with redirect_stdout(StringIO()) as out:
            machine.run()
        self.assertEqual(out.getvalue(), "1\n[1, 2]\n[1, 2]\n")

    def test_builtin_effects(self):
        for decl, effect in [
            ('int f() where {} = apply(int(_), "a");', "DomainError"),
            ('Array<int> f() where {} = ["x"].map(int(_));', "DomainError"),
            ('int f() where {} = (int(_), 0)[0]("x");', "DomainError"),
            ('void f() where {} {\n (println(_), 0)[0](2);\n}', "Console"),
            ('int f() where {} = apply(apply(noisy, _), 1);', "Console"),
            ('Array<int> f() where {} = [1].map(apply(noisy, _));', "Console")
        ]:
            with self.subTest(decl=decl), self.assertRaisesRegex(StaticError, effect):
                Machine(HIGHER + decl).run(check_only=True)

    def test_generic_partial(self):
        src = HIGHER + """void main() {
            auto a = [pick(1, _)];
            println(a[0](2));
            println([2, 3].map(pick(1, _)));
            println(apply(pick(3, _), 1));
        }"""
        with redirect_stdout(StringIO()) as out:
            Machine(src).run()
        self.assertEqual(out.getvalue(), "1\n[1, 1]\n3\n")
        with self.assertRaisesRegex(StaticError, "expected int"):
            Machine(src.replace('a[0](2)', 'a[0](true)')).run(check_only=True)
