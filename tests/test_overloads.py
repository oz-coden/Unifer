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
            println(pick(0.5r));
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
            println(f(1.5r, 2));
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
            run(src, "println(new C(1, 0.5r).f(1));")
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


class ConstructorDelegation(unittest.TestCase):
    def test_sample(self):
        self.assertEqual(run((ROOT / "examples/construction.uf").read_text(encoding="utf-8")),
                         ["Guest 100", "Knight 100", "Dragon 500"])

    def test_once_and_in_order(self):
        src = """
            int log(int n) {
                println(n);
                return n;
            }
            class Base(public int x) {
                int y = log(3);
            }
            class Child(int n, int m = log(2)) extends Base(n) {
                int z = log(4);
                Child() {
                    this(n: log(1));
                }
            }
        """
        self.assertEqual(run(src, "Child v = new();\nprintln(v.x);"), ["1", "2", "3", "4", "1"])
        with self.assertRaisesRegex(StaticError, "Console"):
            run(src + "Child bad() where {} = new();", "")

    def test_generic(self):
        src = """
            class Pair<T>(public T a, public T b) {
                Pair(T x) {
                    this(x, x);
                }
            }
            Pair<int> pair() {
                return new(5);
            }
        """
        self.assertEqual(run(src, """
            Pair<String> p = new("s");
            println(p.b);
            println(pair().a);
            println(new Pair(9).b);
        """), ["s", "5", "9"])

    def test_regular_constructors(self):
        src = """
            class Box {
                int x;
                Box() {
                    this(5);
                }
                Box(int n) where n > 0 {
                    this.x = n;
                }
            }
        """
        self.assertEqual(run(src, "Box b = new();\nprintln(b.x);"), ["5"])
        with self.assertRaisesRegex(Fault, "PreconditionViolation"):
            run(src.replace("this(5)", "this(0)"), "Box b = new();")

    def test_cycles(self):
        for body in ("C() {\nthis();\n}", "C() {\nthis(1);\n}\nC(int n) {\nthis();\n}"):
            with self.assertRaisesRegex(StaticError, "cyclic constructor"):
                run("class C {\n" + body + "\n}", "")

    def test_invalid_delegation(self):
        for body, error in (("this.x = 1;", "must delegate"), ("this(this);", "unavailable"),
                            ("this(false);", "no matching"), ("this(_);", "complete arguments"),
                            ("this(1);\nthis.x = 2;", "must delegate")):
            with self.assertRaisesRegex(StaticError, error):
                run("class C(public int x) {\nC() {\n" + body + "\n}\n}", "")
        with self.assertRaisesRegex(Unsupported, "duplicate constructor"):
            run("class C(int x) { C(int y) {\nthis(y);\n}\n}", "")

    def test_expected_type(self):
        src = "class V(public int n) {}\nclass Holder { V v = new(3);\n}"
        self.assertEqual(run(src, "Holder h = new();\nprintln(h.v.n);"), ["3"])
        for code, error in (("auto x = new(1);", "known class"), ("V x = new(_);", "complete"),
                            ("V x = new(false);", "expected int"), ("int x = new(1);", "known class")):
            with self.assertRaisesRegex(StaticError, error):
                run(src, code)


class TargetTypedArguments(unittest.TestCase):
    def test_sample(self):
        src = (ROOT / "examples/arguments.uf").read_text(encoding="utf-8")
        self.assertEqual(run(src), ["Knight", "42 pts", "Mage: 75 pts", "100"])

    def test_ambiguous_before_output(self):
        src = """
            class A(public int x) {}
            class B(public int x) {}
            int f(A a) = 1;
            int f(B b) = 2;
            void main() {
                println(42);
                println(f(new(1)));
            }
        """
        with redirect_stdout(StringIO()) as out, self.assertRaisesRegex(StaticError, "ambiguous overload"):
            Machine(src).run()
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(run(src.replace('f(new(1))', 'f(new B(1))')), ["42", "2"])

    def test_later_argument_selects_target(self):
        src = """
            class A(public int x) {}
            class B(public int x) {}
            int f(A a, String s) = 1;
            int f(B b, int n) = b.x;
            T pick<T>(T x, T y) = x;
        """
        self.assertEqual(run(src, """
            println(f(new(2), 0));
            println(pick(new(3), new B(4)).x);
            println(pick<A>(new(5), new(6)).x);
        """), ["2", "3", "5"])

    def test_method_delegation_defaults_and_update(self):
        src = """
            class V(public int x) {}
            class Holder(public V v) {
                Holder() {
                    this(new(2));
                }
                int read(V item = new(3)) = item.x;
                int read(String s) = 0;
            }
            class Child() extends Holder(new(6)) {}
        """
        self.assertEqual(run(src, """
            Holder h = new();
            println(h.v.x);
            println(h.read());
            println(h.read(item: new(4)));
            println(h.with(v: new(5)).v.x);
            println(new Child().v.x);
        """), ["2", "3", "4", "5", "6"])

    def test_calls_by_value_and_partial(self):
        src = """
            class V(public int x) {}
            int read(V v) = v.x;
            int add(int n, V v) = v.x + n;
            int via((V) -> int f) = f(new(4));
        """
        self.assertEqual(run(src, """
            auto f = add(1, _);
            println(f(new(2)));
            println(via(read));
        """), ["3", "4"])

    def test_effects_and_order(self):
        src = """
            int log(int n) {
                println(n);
                return n;
            }
            class Quiet(public int x) {}
            class Loud(public int x) {
                int y = log(3);
            }
            int read(Loud a, int n) = a.x;
            int read(Quiet b, bool flag) = b.x;
            int quiet() where {} = read(new(1), true);
        """
        self.assertEqual(run(src, "println(read(new(log(1)), log(2)));"), ["1", "3", "2", "1"])
        with self.assertRaisesRegex(StaticError, "Console"):
            run(src + "int bad() where {} = read(new(1), 2);", "")

    def test_unknown_or_unconstructible(self):
        src = """
            interface I {}
            int f(I i) = 0;
            T identity<T>(T x) = x;
        """
        for expr, reason in (("println(new(1))", "known class"), ("f(new())", "abstract"),
                             ("identity(new(1))", "known class")):
            with self.assertRaisesRegex(StaticError, reason):
                run(src, "_ = " + expr + ";")

    def test_context_precedes_inner_generic_inference(self):
        src = """
            class Box<T>(public T x) {}
            T first<T>(Box<T> b, T v) = b.x;
            T last<T>(T v, Box<T> b) = b.x;
        """
        self.assertEqual(run(src, """
            println(first(new(1), 0.5));
            println(last(0.5, new(1)));
        """), ["1", "1"])
