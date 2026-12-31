"""Local declarations and compile-time checks across lexical scopes."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unifer import Machine, StaticError


def main(body):
    return "void main() {\n" + body + "\n}"


def output(source):
    with redirect_stdout(StringIO()) as out:
        Machine(source).run()
    return out.getvalue().splitlines()


class LocalTests(unittest.TestCase):
    def reject(self, source, error):
        for check in (True, False):
            with redirect_stdout(StringIO()) as out, self.assertRaisesRegex(StaticError, error):
                Machine(source).run(check)
            self.assertEqual(out.getvalue(), "")

    def test_program(self):
        src = (ROOT / "examples/locals.uf").read_text(encoding="utf-8")
        self.assertEqual(output(src), ["[19, 25]"])

    def test_aliases(self):
        src = """type Id = int;
            type Items = Array<Id>;
            Id first(Items xs) = xs[0];
        """
        self.assertEqual(output(src + main("println(first([3, 4]));")), ["3"])
        self.reject(src + main('Id x = true;'), "expected int")
        self.reject("type A = B;\ntype B = A;", "cyclic")
        self.reject("type A = Missing;", "unknown alias")
        self.reject("type int = String;", "conflicting")

    def test_named_tuple(self):
        src = """type Pair = (int x, int y);
            int get(Pair p) = p.x;
        """
        self.assertEqual(output(src + main("""auto t = (1, 2);
            Pair b = t;
            println(b.x);
            println(get((b.y, b.x)));
        """)), ["1", "2"])
        self.reject(src + main("Pair a = (1, 2);\n(int y, int x) b = a;"), "expected")
        self.reject(main("(int x, int x) t = (1, 2);"), "duplicate tuple")

    def test_typeof(self):
        src = """int noisy() {
            println(0);
            return 5;
        }
        int pure() where {} {
            typeOf(noisy()) y = 1;
            return y;
        }
        """
        self.assertEqual(output(src + main("println(pure());")), ["1"])
        self.reject(main('int x = 2;\ntypeOf(x) y = "oops";'), "expected int")

    def test_const(self):
        src = """int square(int n) = n * n;
            const int n = square(3);
        """
        self.assertEqual(output(src + main("const int m = n + 1;\nprintln(m);")), ["10"])
        self.reject('const rat x = 1 / 0;\n' + main("println(1);"), "DivisionByZero")
        self.reject(main("println(1);\nconst rat x = 1 / 0;"), "DivisionByZero")
        self.reject('int f(int n) {\nconst int x = n;\nreturn x;\n}', "cannot evaluate const")

    def test_float(self):
        self.assertEqual(output(main("println(0.5f64 == 0.5r);\nprintln(1f32 === 1f64);")),
                         ["true", "false"])
        self.reject(main("rat x = 0.5f64;"), "expected rat")

    def test_recursive_closure(self):
        self.assertEqual(output(main("""int offset = 7;
            int rec(int n) = n == 0 ? offset : rec(n - 1);
            println(rec(3));
            println([1, 2].map(rec));
        """)), ["7", "[7, 7]"])
        self.reject(main("int local(int n) = n;\nprintln(local(true));"), "expected int")
        self.reject(main("int f() = 1;\nint f() = 2;"), "duplicate")

    def test_partial_local(self):
        self.assertEqual(output(main("""int bias = 1;
            int scale(int a, int b) = a * b + bias;
            auto twice = scale(2, _);
            println(twice(4));
            println([1, 2].map(twice));
        """)), ["9", "[3, 5]"])

    def test_block_lambda(self):
        self.assertEqual(output(main("""auto add = (int x, int y) => {
            int sum = x + y;
            return sum;
        };
        println(add(1, 2));
        println([1, 2].fold(0, add));""")), ["3", "3"])
        self.reject(main("""auto xs = [1].map(x => {
            println(x);
        });"""), "void")

    def test_delayed_effects(self):
        src = """void pure() where {} {
            int log(int x) {
                println(x);
                return x;
            }
            auto f = x => {
                return log(x);
            };
        }"""
        Machine(src).run(True)
        self.reject(src.replace("};", "};\n _ = f(2);"), "Console")
        self.reject(src.replace("};", "};\n _ = [1].map(f);"), "Console")


if __name__ == "__main__":
    unittest.main()
