"""Cross-check static diagnostics, effect inference and runtime behavior."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime"
sys.path.insert(0, str(RUNTIME if RUNTIME.exists() else ROOT))
from unifer import Machine, StaticError, binary


def main(body):
    return "void main() {\n" + body + "\n}"


CALLBACKS = """int quiet(int n) = n;
int noisy(int n) {
    println(n);
    return n;
}
"""


class ReviewTests(unittest.TestCase):
    def reject(self, src, reason):
        with self.assertRaisesRegex(StaticError, reason):
            Machine(src).run(check_only=True)

    def output(self, src):
        with redirect_stdout(StringIO()) as out:
            Machine(src).run()
        return out.getvalue().splitlines()

    def test_fallback_effects(self):
        for choice in ("b ? Some(quiet) : None", 'b ? Ok(quiet) : Err("missing")'):
            src = CALLBACKS + """int invoke(bool b) where {} {
                auto f = CHOICE;
                return f.orElse(noisy)(2);
            }
            """.replace("CHOICE", choice) + main("println(invoke(false));")
            with self.subTest(choice=choice):
                with redirect_stdout(StringIO()) as out, self.assertRaisesRegex(StaticError, "Console"):
                    Machine(src).run()
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(self.output(src.replace("where {}", "where {Console}")), ["2", "2"])
                self.assertEqual(self.output(src.replace("orElse(noisy)", "orElse(quiet)")), ["2"])

    def test_nested_fallback(self):
        self.reject(CALLBACKS + """int invoke(bool b) where {} {
            auto f = b ? Some((quiet, 1)) : None;
            return f.orElse((noisy, 0))[0](2);
        }""", "Console")

    def test_bound_method(self):
        box = """class Box<T>(public T item) {
            public T get() = item;
        }
        """
        self.assertEqual(self.output(box + main("auto f = new Box(42).get;\nprintln(f());")), ["42"])
        self.reject(box + main("auto f = new Box(42).get;\nbool b = f();"), "expected bool")

    def test_virtual_callback(self):
        self.reject("""interface Reader {
            int read(int n);
        }
        class Quiet implements Reader {
            int read(int n) = n;
        }
        class Loud implements Reader {
            int read(int n) {
                println(n);
                return n;
            }
        }
        Array<int> via(Reader r) where {} = [1].map(r.read);""", "Console")

    def test_distinct_fraction(self):
        src = """distinct type NonZero = rat where value != 0;
        rat inv(NonZero x) where {} = 1 / int(x);"""
        self.reject(src, "DivisionByZero")
        self.assertEqual(self.output(src.replace("where {}", "") + "\n" +
                                     main("println(try inv(NonZero(0.5r)));")), ["Err(DivisionByZero)"])

    def test_numeric_errors(self):
        src = """int parse(String s) = int(s);
        rat power(rat e) = 2 ** e;
        """
        for fn in ("parse(String s)", "power(rat e)"):
            self.reject(src.replace(fn, fn + " where {}"), "DomainError")
        self.reject("rat f() = 2 ** 0.5;", "integral exponent")
        self.assertEqual(self.output(src + main('''println(try parse("x"));
            println(try power(0.5r));
            println(try power(3.0r));''')), ["Err(DomainError)", "Err(DomainError)", "Ok(8)"])

    def test_partial_builtin(self):
        self.reject('int f() where {} {\n auto parse = int(_);\n return parse("x");\n}', "DomainError")
        self.reject(main("int x = abs(_);"), "expected int")
        self.assertEqual(self.output(main("auto f = abs(_);\nprintln(f(-2));")), ["2"])

    def test_euclidean_division(self):
        for a in range(-100, 101):
            for b in range(-50, 51):
                if b:
                    q, r = binary("//", a, b), binary("%", a, b)
                    self.assertEqual(a, b*q+r)
                    self.assertTrue(0 <= r < abs(b))

    def test_declarations(self):
        for source, error in [
            ("void bad(Missing x) {}", "unknown type"),
            ("int main(int n) = n;", "main must"),
            ("class C {\n int x;\n}", "uninitialized field"),
            ("class C {\n int x = y;\n int y = 1;\n}", "unknown identifier y"),
            ("class A(private int n) {}\nclass B extends A(1) {\n int leak() = n;\n}", "unknown identifier n"),
            ("class C(public int n) {\n void edit() {\n this.n = 1;\n }\n}", "during construction")
        ]:
            with self.subTest(source=source):
                self.reject(source, error)

    def test_operations(self):
        for expr, error in [
            ("1.with(n: 1)", "requires an instance"),
            ("new C(1).with(n: 1, n: 2)", "duplicate update"),
            ('"x".missing', "unknown member"),
            ("true < false", "not ordered"),
            ("[1] < [2]", "not ordered"),
            ("String.format(2)", "expected String"),
            ("String.format()", "template"),
            ("println", "requires a call"),
            ("println(println(1))", "void result")
        ]:
            with self.subTest(expr=expr):
                self.reject("class C(public int n) {}\n" + main("_ = " + expr + ";"), error)

    def test_generic_ordering(self):
        self.reject("bool f<T>(T x) = x < x;", "Comparable")
        self.reject("bool f<T>(T x) where T: Comparable<int> = x < x;", "Comparable")
        less = "bool less<T>(T a, T b) where T: Comparable<T> = a < b;\n"
        self.reject(less + "bool f<U>(U x) = less(x, x);", "Comparable")
        valid = less + "bool f<U>(U x) where U: Comparable<U> = less(x, x);\n"
        self.assertEqual(self.output(valid + main("println(f(1));")), ["false"])
