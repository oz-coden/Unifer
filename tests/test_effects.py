"""Effect boundaries and propagation through Unifer calls."""
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unifer import Machine, StaticError


def infer(src):
    machine = Machine(src)
    machine.run(check_only=True)
    return machine.effects


class EffectTests(unittest.TestCase):
    def test_reject_before_output(self):
        with redirect_stdout(StringIO()) as output, self.assertRaisesRegex(StaticError, "Console"):
            Machine("""
                void main() {
                    println(1);
                }
                void bad() where {} {
                    println(2);
                }
            """).run()
        self.assertEqual(output.getvalue(), "")

    def test_example_and_partial(self):
        actual = infer((ROOT / "examples/effects.uf").read_text(encoding="utf-8"))
        self.assertEqual(actual, dict(divide=["DivisionByZero"], checked=[], main=["Console"]))
        source = """
            rat ratio(int n, int d) = n / d;
            rat use(int x) {
                auto recip = ratio(1, _);
                return recip(x);
            }
        """
        self.assertEqual(infer(source)["use"], ["DivisionByZero"])

    def test_collapsed_recursive_graph(self):
        effects = infer("""
            rat a(int n) = b(n);
            rat b(int n) = n == 0 ? c(n) : a(n - 1);
            rat c(int n) = 1 / n;
        """)
        self.assertEqual(effects["a"], ["DivisionByZero"])
        self.assertEqual(effects["b"], effects["a"])

    def test_family_and_unknown(self):
        infer("rat f(int x) where {MathError} = 1 / x;")
        infer("void log() where {IO} = println(0);")
        with self.assertRaisesRegex(StaticError, "unknown effect"):
            infer("void f() where {Typo} {}")
        with self.assertRaisesRegex(StaticError, "Console"):
            infer("void log() where {Failure} = println(0);")

    def test_try_only_removes_failure(self):
        effects = infer("""
            rat logged(int x) {
                println(x);
                return 1 / x;
            }
            void run(int x) {
                _ = try logged(x);
            }
        """)
        self.assertEqual(effects["logged"], ["Console", "DivisionByZero"])
        self.assertEqual(effects["run"], ["Console"])

    def test_caller_obligation(self):
        code = """
            rat divide(int x, int y) where {} where y != 0 = x / y;
            rat safe(int n) where {} where n != 0 = divide(y: n, x: 1);
            rat unsafe(int n) = divide(1, n);
            rat constant() where {} = divide(1, 2);
        """
        self.assertEqual(infer(code)["unsafe"], ["PreconditionViolation"])
        with self.assertRaisesRegex(StaticError, "PreconditionViolation"):
            infer(code.replace("unsafe(int n)", "unsafe(int n) where {}"))

    def test_order_of_checks(self):
        infer("rat f(int x) where {} where x != 0 where 10 / x > 0 = 1 / x;")
        with self.assertRaisesRegex(StaticError, "effect in condition"):
            infer("rat f(int x) where 10 / x > 0 where x != 0 = 1 / x;")
        with self.assertRaisesRegex(StaticError, "DivisionByZero"):
            infer("rat f(int x) where {} where debug x != 0 = 1 / x;")
        with self.assertRaisesRegex(StaticError, "PostconditionViolation"):
            infer("int f(int x) where {} where return > 0 = x;")

    def test_default_on_omission_only(self):
        code = """
            int read() {
                println(0);
                return 1;
            }
            int f(int x = read()) where {} = x;
            int a() = f();
            int b() where {} = f(2);
        """
        self.assertEqual(infer(code), {"read": ["Console"], "f": [], "a": ["Console"], "b": []})

    def test_callback(self):
        code = """
            int apply((int) -> int f, int x) where {effectOf(f)} = f(x);
            int echo(int n) {
                println(n);
                return n;
            }
            int used() = apply(echo, 2);
            int plain() where {} = apply(x => x + 1, 3);
        """
        self.assertEqual(infer(code)["used"], ["Console"])
        with self.assertRaisesRegex(StaticError, "Console"):
            infer(code.replace("used()", "used() where {}"))

    def test_construction(self):
        code = """
            class Parent(private int x) {
                where x > 0;
            }
            class Child extends Parent(1) {}
            Child create() = new Child();
        """
        self.assertEqual(infer(code)["create"], ["InvariantViolation"])
        with self.assertRaisesRegex(StaticError, "InvariantViolation"):
            infer(code.replace("create() =", "create() where {} ="))

    def test_lambda_is_delayed(self):
        code = """
            void f() where {} {
                auto log = () => println(42);
            }
        """
        self.assertEqual(infer(code)["f"], [])
        with self.assertRaisesRegex(StaticError, "Console"):
            infer(code.replace("println(42);", "println(42);\n log();"))

    def test_inherited_bound(self):
        with self.assertRaisesRegex(StaticError, "Child.f.*Console"):
            infer("""
                class Base {
                    public void f() where {} {}
                }
                class Child extends Base {
                    public override void f() = println(1);
                }
            """)

    def test_shadowed_guard(self):
        with self.assertRaisesRegex(StaticError, "DivisionByZero"):
            infer("""
                rat f(int x) where {} where x != 0 {
                    int x = 0;
                    return 1 / x;
                }
            """)


if __name__ == "__main__":
    unittest.main()
