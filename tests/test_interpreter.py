"""Black-box checks for the Unifer prototype's supported subset."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unifer import Fault, Machine, Unsupported


def run(source, debug=False):
    output = StringIO()
    with redirect_stdout(output):
        Machine(source, debug).run()
    return output.getvalue().splitlines()


class InterpreterTests(unittest.TestCase):
    def test_examples(self):
        expected = {
            "status": ["HP 10/10; OK", "HP 5/10; LOW", "HP 0/10; KO",
                       "Knight: LOW", "値を埋め込む例は {hp}"],
            "numbers": ["true", "true", "true", "-3", "2"],
            "effects": ["0.5", "0", "0.25", "3", "-1"],
            "tuples": ["4", "3", "2", "-4", "3"],
            "constraints": ["10", "0.25", "-1"],
        }
        for name, lines in expected.items():
            with self.subTest(name=name):
                program = (ROOT / "examples" / (name + ".uf")).read_text(encoding="utf-8")
                self.assertEqual(run(program, debug=True), lines)

    def test_changed_input(self):
        program = (ROOT / "examples/status.uf").read_text(encoding="utf-8")
        self.assertEqual(run(program.replace("5 * 2", "12"))[:3],
                         ["HP 12/12; OK", "HP 6/12; LOW", "HP 0/12; KO"])

    def test_recursion(self):
        self.assertEqual(run("""
            int factorial(int n) where n >= 0 = n == 0 ? 1 : n * factorial(n - 1);
            void main() {
                println(factorial(6));
            }
        """), ["720"])

    def test_short_circuit(self):
        self.assertEqual(run("""
            void main() {
                println(3 < 2 < (1 / 0));
                println(false && 1 / 0 == 1);
                println(true ? 1 / 3 : 1 / 0);
            }
        """), ["false", "false", "1/3"])

    def test_failures(self):
        for condition, reason in [("where x > 0", "PreconditionViolation"),
                                  ("where return > 0", "PostconditionViolation")]:
            with self.assertRaisesRegex(Fault, reason):
                run("int f(int x) " + condition + " = x;\nvoid main() {\n println(f(0));\n}")

    def test_debug(self):
        source = "int f() where debug return == 1 = 0;\nvoid main() {\n println(f());\n}"
        self.assertEqual(run(source), ["0"])
        with self.assertRaisesRegex(Unsupported, "debug assertion"):
            run(source, debug=True)

    def test_const_has_no_output(self):
        with self.assertRaisesRegex(Unsupported, "output in const"):
            run("const auto x = println(1);\nvoid main() {}")

    def test_bad_call(self):
        with self.assertRaisesRegex(Unsupported, "invalid argument"):
            run("int f(int a) = a;\nvoid main() {\n println(f(1, a: 2));\n}")

    def test_unsupported_class(self):
        with self.assertRaisesRegex(Unsupported, "classDecl"):
            run("class C {}\nvoid main() {}")


if __name__ == "__main__":
    unittest.main()
