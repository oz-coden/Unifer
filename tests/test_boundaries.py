"""Cross-check the boundaries between static checking, effects and execution."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unifer import Machine, Unsupported


def program(body):
    return 'void main() {\n' + body + '\n}'


CALLBACKS = '''
int quiet(int x) = x;
int noisy(int x) {
    println(x);
    return x;
}
int apply((int) -> int f, int x) where {effectOf(f)} = f(x);
'''


class Boundaries(unittest.TestCase):
    def reject(self, source, reason):
        with redirect_stdout(StringIO()) as output, self.assertRaisesRegex(Unsupported, reason):
            Machine(source).run(check_only=True)
        self.assertEqual(output.getvalue(), "")

    def test_branch_effect_union(self):
        for expr in ("f(5)", "apply(f, 5)"):
            for choice in ("quiet : noisy", "noisy : quiet", "quiet : (b ? quiet : noisy)"):
                with self.subTest(expr=expr, choice=choice):
                    src = CALLBACKS + ("int choose(bool b) {\n"
                                       f"    auto f = b ? {choice};\n"
                                       f"    return {expr};\n}}")
                    vm = Machine(src)
                    vm.run(check_only=True)
                    self.assertEqual(vm.effects["choose"], ["Console"])
                    self.reject(src.replace("choose(bool b)", "choose(bool b) where {}"), "Console")

    def test_array_of_callbacks(self):
        src = CALLBACKS + """int choose(int i) {
            auto fs = [quiet, noisy];
            return fs[i](3);
        }"""
        vm = Machine(src)
        vm.run(check_only=True)
        self.assertEqual(set(vm.effects["choose"]), {"Console", "IndexOutOfBounds"})

    def test_pure_branches(self):
        src = CALLBACKS + """int choose(bool b) where {} {
            (int) -> int f = b ? quiet : (x => x + 1);
            return f(3);
        }"""
        Machine(src).run(check_only=True)

    def test_method_precedes_free_function(self):
        self.reject("""int read() = 1;
            class Counter {
                public int read() {
                    println(1);
                    return 1;
                }
                public int value() where {} = read();
            }""", "Console")

    def test_sequence_extrema(self):
        with redirect_stdout(StringIO()) as out:
            vm = Machine(program("println(min([3, 2]));\nprintln((try max([])).orElse(0));"))
            vm.run()
        self.assertEqual(out.getvalue().splitlines(), ["2", "0"])
        self.assertIn("IndexOutOfBounds", vm.effects["main"])

    def test_override_type(self):
        self.reject('''class A {
            public int read() = 1;
        }
        class B extends A {
            public override String read() = "oops";
        }''', "override return")

    def test_method_visibility(self):
        for access in ("protected", "private"):
            src = "class A {\n" + access + " int read() = 1;\n}\n"
            self.reject(src + program("println(1);\nprintln(new A().read());"), access)

    def test_numeric_boundary(self):
        for expr in ("abs(true)", "int(false)", "min(true, 0)", "max(0, false)"):
            self.reject(program("println(" + expr + ");"), "bool")
        self.reject(program('String x = max(1, 2);'), 'expected String')

    def test_collection_types(self):
        self.reject(program('int x = "abc"[-1];'), 'expected int')
        self.reject(program('println(1 in 2);'), 'iterable')
        for seq in ('1', 'fetchText("x")', '(try 1)'):
            self.reject(program('foreach (auto x in ' + seq + ') {\nprintln(x);\n}'), 'iterable')

    def test_call_targets(self):
        self.reject(program("auto x = 1;\nprintln(x());"), "not callable")
        self.reject(program('println("a".missing());'), "unknown method")

    def test_nested_equality(self):
        with redirect_stdout(StringIO()) as output:
            Machine(program('''println([true] == [1]);
                println(true in [true]);
                println([1] == [1.0]);
                println([1] === [1.0]);
                println((1, [2]) !== (1, [2.0]));
                println(2 in 1..3);
                println("abc"[-1]);''')).run()
        self.assertEqual(output.getvalue().splitlines(),
                         ["false", "true", "true", "false", "true", "true", "c"])


if __name__ == "__main__":
    unittest.main()
