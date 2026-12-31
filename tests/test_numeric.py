"""Numeric syntax, precision, equality, type boundaries and math failures."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension").exists() else ROOT
sys.path.insert(0, str(RUNTIME))
from unifer import Machine, StaticError
from grammar.parser import check


def program(body, defs=""):
    return defs + "\nvoid main() {\n" + body + "\n}"


def run(body, defs="", precision=34):
    with redirect_stdout(StringIO()) as out:
        Machine(program(body, defs), precision=precision).run()
    return out.getvalue().splitlines()


def evaluate(*expressions, precision=34):
    return run("\n".join(f"println({expr});" for expr in expressions), precision=precision)


class NumericTests(unittest.TestCase):
    def test_repl(self):
        values = ["1", "1r", "1.0", "1.0r", "1f", "1.0f", "1.0f32", "1f64", "1 / 3", "1 / 3f"]
        result = subprocess.run([sys.executable, "-B", str(RUNTIME/"unifer.py"), "--precision", "8"],
                                input="".join(":type " + v + "\n" for v in values) + "pi\n1 / 3f\n",
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.splitlines(), ["int","rat","real","rat","real","real",
                         "f32","f64","rat","real","3.1415927","0.33333333"])

    def test_user_examples(self):
        self.assertEqual(run("""rat x = 1;
            println(x == 1.0);
            println(x === 1);
            println(x === 1.0);
            println(x === 1r);
            println(1r === 1 / 1);
            println(1f === 1.0);
            println(1.0r === 1.0f);
            println(1.0r == 1.0f);
            println(1.0 === 1.00);"""), ["true","false","false","true","true","true","false","true","true"])

    def test_exact_and_mixed(self):
        self.assertEqual(evaluate("0.1r + 0.2r === 0.3r", "1 / 3", "0.1r + 0.2f === 0.3",
                        "0.1f64 == 0.1r", "0.5f64 == 0.5r", "1f32 === 1f64",
                        "0.1f32 == 0.1f64", "1 / 3f == 1 / 3", "rat(0.1f64) == 0.1r"),
                         ["true","1/3","true","false","true","false","false","false","false"])

    def test_precision(self):
        self.assertEqual(evaluate("1f / 3", "sqrt(2)", "pi", "1 / 3", precision=6),
                         ["0.333333", "1.41421", "3.14159", "1/3"])
        self.assertEqual(evaluate("pi", "abs(-sqrt(2))", precision=50),
                         ["3.1415926535897932384626433832795028841971693993751",
                          "1.4142135623730950488016887242096980785696718753769"])
        self.assertEqual(evaluate("1f / 3"), ["0." + "3"*34])

    def test_binary_rounding(self):
        self.assertEqual(evaluate("16777217f32 == 16777216", "16777217f64 == 16777217",
            "16777216f32 + 1f32 == 16777216", "1.000000059604644775390625f32 == 1",
            "1.0000000596046447753906250001f32 > 1", "(-1f32) === f32(-1)"), ["true"]*6)

    def test_faults(self):
        self.assertEqual(evaluate("try sqrt(-1)", "try (1f / 0r)", "try (1f32 / 0f32)",
            "try (2f32 ** 128)", "try (2f64 ** 1024)", "try approxEqual(1, 1, -1)",
            "0.0 ** 0 === 1f", "0r ** 0 === 1r"),
            ["Err(DomainError)", "Err(DivisionByZero)", "Err(DivisionByZero)", "Err(Overflow)",
             "Err(Overflow)", "Err(DomainError)", "true", "true"])

    def test_tolerance(self):
        self.assertEqual(evaluate("approxEqual(1r, 1.1, tolerance: 0.1r)",
            "approxEqual(0.1f64, 0.1r, 0)", "approxEqual(sqrt(2) * sqrt(2), 2, 0.000001r)"),
            ["true", "false", "true"])

    def test_propagation(self):
        self.assertEqual(run("""rat a = 1;
            auto xs = [1, 2r];
            auto v = new V(1);
            println(a === xs[0]);
            println(v.x === 1r);
            println(v.with(x: 2).x === 2r);
            println(toRat(1) === 1r);
            println(identity<rat>(1) === 1r);
            println((true ? 1 : 2r) === 1r);
            println(new Set<rat>([1]).toArray()[0] === 1r);
            println(new Map<int, rat>().put(1, 2).get(1).orElse(0r) === 2r);
            println([1r] !== [1f]);""",
            """class V(public rat x) {}
            rat toRat(rat v) where v === 1r = v;
            T identity<T>(T x) = x;"""), ["true"]*9)

    def test_overloads(self):
        self.assertEqual(run("\n".join(f"println(pick({s}));" for s in ["1","1r","1.0","1f","1f32","1f64"]),
            "\n".join(f'String pick({t} x) = "{t}";' for t in ["int","rat","real","f32","f64"])),
            ["int","rat","real","real","f32","f64"])

    def test_effects(self):
        source = """real root(real x) = sqrt(x);
        f32 twice(f32 n) = n + n;
        real constant() where {} = sqrt(2);
        rat third() where {} = 1 / 3r;
        real thirdF() where {} = 1 / 3f;
        """
        vm = Machine(source)
        vm.run(True)
        self.assertEqual(vm.effects["root"], ["DomainError"])
        self.assertEqual(vm.effects["twice"], ["Overflow"])
        for name in ("third", "thirdF", "constant"):
            self.assertEqual(vm.effects[name], [])

    def test_rejections(self):
        for line in ("rat q = 1.0;", "int n = 1r;", "real x = true;", "_ = 1f + false;",
                     "_ = 1.1 // 2;", "_ = 2 ** 0.5r;", "_ = sqrt(true);", "_ = real(false);",
                     "_ = approxEqual(1, 2);", "_ = 999999999999999999999999999999999999999f32;"):
            with self.subTest(line=line), self.assertRaises(StaticError):
                Machine(program(line)).run(True)
        for token in ("1ff", "2rr", "1.2fr", "3f128", "1.0rf"):
            with self.subTest(token=token), self.assertRaises(SyntaxError):
                check(program("_ = " + token + ";"))
