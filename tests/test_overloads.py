"""Static overload selection across calls, function values and arithmetic."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unifer import Machine, StaticError, Unsupported, Fault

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


class MemberOverloads(unittest.TestCase):
    def test_sample(self):
        src = (ROOT / "examples/overloads.uf").read_text(encoding="utf-8")
        self.assertEqual(run(src), ["3", "16", "16"])
        with self.assertRaisesRegex(Fault, "PreconditionViolation"):
            run(src.replace("new DoubleCounter(10)", "new DoubleCounter(-1)"))

    def test_static_choice_virtual_dispatch(self):
        src = """
            class Base {
                int f(rat x) = 1;
            }
            class Sub extends Base {
                override int f(rat x) = 2;
                int f(int x) = 3;
            }
        """
        self.assertEqual(run(src, """
            Base b = new Sub();
            println(b.f(1));
            println(new Sub().f(1));
            println(f(b, 1));
        """), ["2", "3", "2"])

    def test_generic_interface(self):
        src = """
            interface Read<T> {
                int read(T x);
                int read() = 0;
            }
            class Parser implements Read<String> {
                int read(String x) = 1;
                int read(int x) = 2;
            }
        """
        self.assertEqual(run(src, """
            Read<String> r = new Parser();
            println(r.read());
            println(r.read("a"));
            println(new Parser().read(3));
        """), ["0", "1", "2"])

    def test_duplicate_signatures(self):
        for decl in ('int f(int x) = 0;\nString f(int y) = "";',
                     'C(int x) {}\nC(int n = 1) {}'):
            with self.assertRaisesRegex(Unsupported, "duplicate"):
                run("class C {\n" + decl + "\n}", "")

    def test_ctor_initialization(self):
        for code, reason in (("", "uninitialized"), ("this.x = 2;\nthis.x = 3;", "invalid initialization")):
            with self.assertRaisesRegex(StaticError, reason):
                run("class C {\nint x;\nC() {\nthis.x = 1;\n}\nC(int a) {\n" + code + "\n}\n}", "")

    def test_effect_isolation(self):
        src = """
            int log(int x) {
                println(x);
                return x;
            }
            class C {
                int n;
                C() {
                    this.n = 0;
                }
                C(int x) {
                    this.n = log(x);
                }
                int f(int x) = x;
                int f(String x) = log(1);
            }
        """
        run(src + "int quiet() where {} = new C().f(0);", "")
        for expr in ('new C(1).f(0)', 'new C().f("s")'):
            with self.assertRaisesRegex(StaticError, "Console"):
                run(src + "int loud() where {} = " + expr + ";", "")

    def test_access_and_ambiguity(self):
        src = """
            class C {
                private int f(int x) = 1;
                public int f(rat x) = 2;
                C(int x, rat y) {}
                C(rat x, int y) {}
            }
        """
        with self.assertRaisesRegex(Unsupported, "private"):
            run(src, "println(new C(1, 0.5).f(1));")
        with self.assertRaisesRegex(StaticError, "ambiguous"):
            run(src, "_ = new C(1, 2);")

    def test_member_operators(self):
        self.assertEqual(run("""
            class V(public int x) {
                int operator +(V b) = x + b.x;
                int operator +(int n) = x + n;
            }
        """, "println(new V(1) + new V(2));\nprintln(new V(1) + 3);"), ["3", "4"])

    def test_inferred_and_explicit_constructor_types(self):
        self.assertEqual(run("""
            class Pair<T> {
                T a;
                T b;
                Pair(T x) {
                    this.a = x;
                    this.b = x;
                }
                Pair(T x, T y) {
                    this.a = x;
                    this.b = y;
                }
            }
        """, 'println(new Pair("a").b);\nprintln(new Pair<int>(y: 4, x: 3).b);'), ["a", "4"])
