"""Static overload selection across calls, function values and arithmetic."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unifer import Machine, StaticError

ADD = """
int add(int x, int y) = x + y;
rat add(rat x, rat y) = x + y;
"""
LOG = """
int echo(int x) = x;
String echo(String x) {
    println(x);
    return x;
}
"""


def run(src, body=None):
    if body is not None:
        src += "\nvoid main() {\n" + body + "\n}"
    with redirect_stdout(StringIO()) as out:
        Machine(src).run()
    return out.getvalue().splitlines()


class OverloadTests(unittest.TestCase):
    def test_vectors(self):
        self.assertEqual(run((ROOT / "examples/vectors.uf").read_text(encoding="utf-8")),
                         ["(4, 6)", "(11, 16)", "int 4"])

    def test_exact_defaults_and_named(self):
        self.assertEqual(run("""
            int pick(rat x) = 1;
            int pick(int x, int y = 5) = y;
            int pick(int x) = 2;
        """, """
            println(pick(1));
            println(pick(0.5));
            println(pick(y: 7, x: 0));
        """), ["2", "1", "7"])

    def test_duplicate(self):
        for src in ("int f(int x) = 0;\nString f(int y) = \"\";",
                    "T f<T>(T x) = x;\nU f<U>(U y) = y;",
                    "type I = int;\nint f(I x) = x;\nint f(int y) = y;"):
            with self.assertRaisesRegex(StaticError, "duplicate signature"):
                run(src, "")

    def test_crossed_conversions(self):
        with self.assertRaisesRegex(StaticError, "ambiguous overload"):
            run("int f(int x, rat y) = 1;\nint f(rat x, int y) = 2;", "println(f(1, 2));")

    def test_partial(self):
        self.assertEqual(run(ADD, """
            auto f = add(_, _);
            println(f(1, 2));
            println(f(1.5, 2));
        """), ["3", "3.5"])
        with self.assertRaisesRegex(StaticError, "ambiguous fixed"):
            run(ADD, "auto f = add(1, _);")

    def test_fixed_evaluated_once(self):
        self.assertEqual(run("""
            int f(int x, int y) = x + y;
            int f(int x, String y) = x;
            int once() {
                println(0);
                return 2;
            }
        """, 'auto g = f(once(), _);\nprintln(g(1));\nprintln(g(""));'), ["0", "3", "2"])

    def test_callbacks(self):
        self.assertEqual(run(LOG + 'String use((String) -> String f) = f("a");', """
            (String) -> String f = echo;
            println(f("b"));
            println(use(echo));
            println(["c"].map(echo)[0]);
            println([1].map(x => echo(x))[0]);
        """), ["b", "b", "a", "a", "c", "c", "1"])

    def test_selected_effect(self):
        run(LOG + "int safe() where {} = echo(1);", "")
        for expr in ('echo("a")', '["a"].map(echo)'):
            with self.assertRaisesRegex(StaticError, "Console"):
                run(LOG + 'void bad() where {} {\nauto x = ' + expr + ';\n}', "")

    def test_operator_effect_and_evaluation_order(self):
        src = """
            class V(public int x) {}
            V make(int x) {
                println(x);
                return new V(x);
            }
            int operator +(V a, V b) {
                println(3);
                return a.x + b.x;
            }
        """
        self.assertEqual(run(src, "println(make(1) + make(2));"), ["1", "2", "3", "3"])
        with self.assertRaisesRegex(StaticError, "Console"):
            run(src + "int bad(V a) where {} = a + a;", "")

    def test_bad_operator(self):
        with self.assertRaisesRegex(StaticError, "class operand"):
            run("int operator +(int a, int b) = 4;", "")
        with self.assertRaisesRegex(StaticError, "binary operator"):
            run("class V {}\nV operator +(V a) = a;", "")
        with self.assertRaisesRegex(StaticError, "ambiguous member"):
            run("class V { public V operator +(V b) = b;\n}\nV operator +(V a, V b) = a;",
                "auto c = new V() + new V();")
