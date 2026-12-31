"""Check the IR against the independent tree-walking path and malformed control flow."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension").exists() else ROOT
sys.path.insert(0, str(RUNTIME))
from ir import Instruction, Plan
from unifer import Machine, StaticError, Fault


def program(body, defs=""):
    return defs + "\nvoid main() {\n" + body + "\n}"


def run(source, engine, **kwargs):
    vm = Machine(source, engine=engine, **kwargs)
    with redirect_stdout(StringIO()) as out:
        vm.run()
    return vm, out.getvalue()


class CheckedExpressions(unittest.TestCase):
    def compare(self, source, expected, **kwargs):
        ast, reference = run(source, "ast", **kwargs)
        ir, actual = run(source, "ir", **kwargs)
        self.assertEqual(reference, expected)
        self.assertEqual(actual, reference)
        self.assertEqual(ir.effects, ast.effects)
        self.assertTrue(ir.plans)
        self.assertFalse(ast.plans)
        return ir

    def test_arithmetic_without_tree_walker(self):
        vm = Machine(program("println(square(2 + 3) - 4 * 5);", "int square(int n) = n * n;"))
        vm.eval_node = lambda *_: self.fail("unexpected tree-walker dispatch")
        with redirect_stdout(StringIO()) as out:
            vm.run()
        self.assertEqual(out.getvalue(), "5\n")
        self.assertTrue(any(i.op == "call" for p in vm.plans.values() for i in p.code))

    def test_evaluate_once_and_in_order(self):
        src = program("""println(0 < trace(2) < trace(1) < trace(5));
            println(5 > trace(4) >= trace(4));
            println(true || trace(6) == 0);
            println(false && trace(7) == 0);
            println(trace(8) > 0 ? trace(9) : trace(10));
            println(trace(11) + trace(12) * trace(13));""",
            """int trace(int n) {
                println(n);
                return n;
            }""")
        self.compare(src, "2\n1\nfalse\n4\n4\ntrue\ntrue\nfalse\n8\n9\n9\n11\n12\n13\n167\n")

    def test_register_types_and_conversions(self):
        vm = self.compare(program("""rat one = 1;
            println(one === 1r);
            println(1 + 2 + 3r + 4f);
            println((true ? 1 : 1.5r) === 1r);
            println(1 / 3f);
            println(0.1r + 0.2r === 0.3r);"""),
            "true\n10\ntrue\n0.33333333\ntrue\n", precision=8)
        steps = [p.types[i.dest] for p in vm.plans.values() for i in p.code
                 if i.op == "binary" and i.data == "+"]
        self.assertEqual(steps[:3], ["int", "rat", "real"])
        self.assertTrue(any(i.op == "coerce" for p in vm.plans.values() for i in p.code))

    def test_array_tuple_and_try(self):
        self.compare(program("""println([10, 20, 30][-1]);
            println((2, "hello")[1]);
            println(try [1][2]);
            println(try (2 / 0));
            println(1 in 0..3);
            println(0 == 0 ? (true ? 10 : 2) : 3);"""),
            "30\nhello\nErr(IndexOutOfBounds)\nErr(DivisionByZero)\ntrue\n10\n")

    def test_calls_and_fallback(self):
        src = program("""auto fs = [abs(_)];
            println(fs[0](-3));
            println(id<int>(4));
            println(delta(y: 1, x: 7));
            println([1,2].map(x => x + 1));
            println(new Set([3, 1, 3]).toArray());""",
            "T id<T>(T x) = x;\nint delta(int x, int y) = x - y;")
        vm = self.compare(src, "3\n4\n6\n[2, 3]\n[3, 1]\n")
        self.assertTrue({"global", "ast", "call"} <= {i.op for p in vm.plans.values() for i in p.code})

    def test_polymorphic_lambda(self):
        vm = self.compare(program("""auto f = x => x;
            println(f(1));
            println(f("two"));"""), "1\ntwo\n")
        self.assertFalse(any(i.op == "load" and i.data == "x" and p.types[i.dest] == "String"
                             for p in vm.plans.values() for i in p.code))

    def test_fault_positions(self):
        for expr in ('int("bad")', 'sqrt(-1)', '1 / 0', '[1][-2]', '2 ** (1 / 2)',
                     'true ? 1 / 0 : 2', 'false || 1 / 0 == 1'):
            with self.subTest(expr=expr):
                results = []
                for engine in ("ast", "ir"):
                    vm = Machine(program(f"println({expr});"), engine=engine)
                    with self.assertRaises(Fault) as err:
                        vm.run()
                    results.append((str(err.exception), vm.offset))
                self.assertEqual(*results)

    def test_type_error_precedes_lowering(self):
        vm = Machine(program('println(123);\nbool x = 3;'))
        with redirect_stdout(StringIO()) as out, self.assertRaises(StaticError):
            vm.run()
        self.assertFalse(vm.plans)
        self.assertEqual(out.getvalue(), "")

    def test_emit_does_not_run(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "demo.uf"
            path.write_text(program("println(7 * 6);"), encoding="utf-8")
            def cli(*args):
                return subprocess.run([sys.executable, "-B", str(RUNTIME/"unifer.py"), *args, str(path)],
                                      capture_output=True, text=True, timeout=15)
            listing = cli("--emit-ir")
            self.assertEqual(listing.returncode, 0, listing.stderr)
            self.assertIn("expr main @", listing.stdout)
            self.assertIn("int = binary *", listing.stdout)
            self.assertNotIn("42", listing.stdout.splitlines())
            self.assertEqual(cli("--engine", "ast").stdout, "42\n")
            self.assertNotEqual(cli("--emit-ir", "--engine", "ast").returncode, 0)

    def test_verifier(self):
        first = Instruction("literal", 0, 0, data="true")
        finish = Instruction("result", 0, inputs=(1,))
        for code, reason in [
            ((first, Instruction("jump", 0, data=0), finish), "branch target"),
            ((first, Instruction("if_true", 0, inputs=(0,), data=3),
              Instruction("literal", 0, 1, data="1"), finish), "undefined register"),
            ((first, Instruction("literal", 0, 1, data="2"),
              Instruction("if_false", 0, inputs=(1,), data=3), finish), "requires bool"),
            ((Instruction("unrecognized", 0), finish), "invalid instruction"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                Plan("bad", 0, ("bool", "int"), code).verify()
