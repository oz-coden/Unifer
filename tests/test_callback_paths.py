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
