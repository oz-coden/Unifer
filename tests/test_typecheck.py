"""Regression cases for diagnostics before any program output."""
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unifer import Machine, Fault, Unsupported
from typecheck import StaticError


def program(body):
    return 'void main() {\n println("start");\n' + body + '\n}'


class TypeChecks(unittest.TestCase):
    def reject(self, source, message):
        output = StringIO()
        with redirect_stdout(output), self.assertRaisesRegex(StaticError, message):
            Machine(source).run()
        self.assertEqual(output.getvalue(), "")

    def test_no_execution(self):
        with redirect_stdout(StringIO()) as output:
            Machine(program('println(1 / 0);')).run(check_only=True)
        self.assertEqual(output.getvalue(), "")

    def test_before_main_and_dead_branches(self):
        for body, error in [
            ('int n = "bad";', "expected int"),
            ('auto x = true;\nprintln(x + 1);', "bool"),
            ('println(true == 1);', "bool"),
            ('println(true ? 1 : false + 1);', "bool"),
            ('println(1 ? 3 : 4);', "expected bool"),
            ('println(missing);', "unknown identifier"),
            ('int x = 1;\nint x = 2;', "duplicate binding"),
            ('int n = 1 where n;', "expected bool"),
            ('println((try (1 / 0)).orElse(1,2));', "orElse"),
            ('auto (a, b) = (1, 2, 3);', "arity"),
        ]:
            with self.subTest(body=body):
                self.reject(program(body), error)

    def test_unused_definitions(self):
        for declaration, reason in [
            ('int bad() = "x";', 'expected int'),
            ('int bad() {\n return true;\n}', 'expected int'),
            ('int bad() {}', 'missing return'),
            ('int bad(int n = false) = n;', 'expected int'),
            ('int bad(int n, int n) = n;', 'duplicate parameter'),
            ('void bad() where return == 1 {}', 'void'),
            ('class A {\n private int n = false;\n}', 'expected int'),
            ('class A {\n private int n;\n public A() {\n this.n = "bad";\n }\n}', 'expected int'),
        ]:
            with self.subTest(declaration=declaration):
                self.reject(declaration + '\n' + program(''), reason)

    def test_calls_and_fields(self):
        for decl, stmt in [
            ('int f(int x) = x;', 'println(f(x: "abc"));'),
            ('class A(private int n) {}', 'auto x = new A(true);'),
            ('class A(public int n) {}', 'auto x = new A(2).with(n: false);'),
            ('enum Data { Item(int n) }', 'auto x = Item(false);'),
            ('class A {\n public int f(int n) = n;\n}', 'println(new A().f("bad"));'),
        ]:
            with self.subTest(decl=decl):
                self.reject(decl + '\n' + program(stmt), 'expected int')

    def test_signed_indices(self):
        with redirect_stdout(StringIO()) as output:
            Machine(program("""
                auto a = [10, 20, 30];
                int i = -2;
                println(a[-1]);
                println(a[i]);
                println(a[-3]);
                println(a[0]);
                auto pair = (4, "last");
                String s = pair[-1];
                println(s);
                println(pair[-2]);
                println((try [][-1]).orElse(7));
                println((try a[-4]).orElse(8));
                println((try a[3]).orElse(9));
            """)).run()
        self.assertEqual(output.getvalue().splitlines(),
                         ['start', '30', '20', '10', '10', 'last', '4', '7', '8', '9'])

    def test_index_errors(self):
        for index in ('-3', '2'):
            self.reject(program(f'println((1, 2)[{index}]);'), 'out of bounds')
        self.reject(program('int n = (1, "s")[-1];'), 'expected int')
        self.reject(program('println([1][true]);'), 'expected int')
        self.reject(program('Array<int> a = [1, 2];\nString s = a[-1];'), 'expected String')
        self.reject(program('println(2[0]);'), 'cannot index')
        self.reject(program('int i = -1;\nprintln((1, 2)[i]);'), 'integer literal')
        with self.assertRaisesRegex(Fault, 'IndexOutOfBounds'):
            Machine('void main() {\n _ = [1][-2];\n}').run()

    def test_const_indirect_output(self):
        with self.assertRaisesRegex(Unsupported, "output in const"):
            Machine('int f() {\n println(1);\n return 2;\n}\nconst int x = f();\nvoid main() {}').run()

    def test_exact_powers(self):
        with redirect_stdout(StringIO()) as output:
            Machine(program('println(2 ** 3 ** 2);')).run()
        self.assertEqual(output.getvalue(), "start\n512\n")
        with self.assertRaisesRegex(Unsupported, "integral exponent"):
            Machine('void main() {\n _ = 2 ** 0.5;\n}').run()


if __name__ == "__main__":
    unittest.main()
