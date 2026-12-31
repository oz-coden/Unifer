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
            "true\n10\ntrue\n0.33333333\ntrue\n", precision=8, optimize=False)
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
            self.assertIn("int = const 42", listing.stdout)
            self.assertIn("int = binary *", cli("--emit-ir", "--no-opt").stdout)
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


class LoweringAndOptimization(unittest.TestCase):
    def compare(self, src, expected):
        ast, output = run(src, "ast")
        self.assertEqual(output, expected)
        machines = []
        for flag in (False, True):
            vm, text = run(src, "ir", optimize=flag)
            self.assertEqual(text, expected)
            self.assertEqual(vm.effects, ast.effects)
            machines.append(vm)
        return machines

    def test_nested_loop_and_capture(self):
        src = program("""foreach (int x in 1..3) {
            auto f = (int n) => n + x;
            println(f(10));
        }
        println(first(3));""", """int first(int x) {
            foreach (int i in 1..2) {
                foreach (int j in 2..3) {
                    return i + j + x;
                }
            }
            return 0;
        }""")
        _, vm = self.compare(src, "11\n12\n13\n6\n")
        self.assertEqual(sum(s.op == "foreach" for b in vm.blocks.values() for s in b.statements), 3)
        self.assertIn("closure", " ".join(vm.ir_listing()))

    def test_guarded_match_and_subject_once(self):
        src = program("""println(classify(3));
        println(classify(0));""", """Option<int> trace(int x) {
            println(x);
            return Some(x);
        }
        int classify(int x) = match (trace(x)) {
            Some(n) if n > 0 => n + 2,
            Some(n) => n,
            None => 0
        };""")
        _, vm = self.compare(src, "3\n5\n0\n0\n")
        self.assertTrue(any(i.op == "match" for p in vm.plans.values() for i in p.code))

    def test_object_value_semantics(self):
        src = program("""auto a = new Counter(2);
        auto b = a.plus(4);
        println(a.n);
        println(b.n);""", """class Counter(public int n) {
            public Self plus(int d) = this.with(n: n + d);
        }""")
        _, vm = self.compare(src, "2\n6\n")
        ops = {i.op for p in vm.plans.values() for i in p.code}
        self.assertTrue({"constructor", "member", "with"} <= ops)
        self.assertNotIn("ast", ops)

    def test_fold_and_dead_arm(self):
        src = program("""println(2 + 3 * 5);
        println(1 < 2 ? 42 : trace());
        println(false && trace() == 0);
        println(true || trace() == 1);""", """int trace() {
            println(999);
            return 3;
        }""")
        raw, opt = self.compare(src, "17\n42\nfalse\ntrue\n")
        def main(vm):
            return [i for p in vm.plans.values() if p.scope == "main" for i in p.code]
        self.assertLess(len(main(opt)), len(main(raw)))
        self.assertTrue(any(i.op == "const" and i.data == 17 for i in main(opt)))
        self.assertFalse(any(i.op == "load" and i.data == "trace" for i in main(opt)))

    def test_preserve_failures_and_runtime_calls(self):
        self.compare(program("""println(try (1 // 0));
            println(try (4 % 0));
            println(1 < value(2) < value(3));
            println(value(4) == 4 ? value(5) : value(6));
            println(-5 % 3);
            println(1 / 3);""", """int value(int x) {
                println(x);
                return x;
            }"""), "Err(DivisionByZero)\nErr(DivisionByZero)\n2\n3\ntrue\n4\n5\n5\n1\n1/3\n")

    def test_distinct_paths_at_join(self):
        self.compare(program("""foreach (bool ok in [true, false]) {
            println((ok ? 1 + 2 : 3 + 4) * 2);
            println((ok && true) || false);
        }"""), "6\ntrue\n14\nfalse\n")

    def test_do_not_fold_large_or_approximate_work(self):
        src = program("println(2 ** 500000);\nprintln(0.1 + 0.2);")
        vm = Machine(src)
        vm.run(check_only=True)
        self.assertEqual([i.data for p in vm.plans.values() for i in p.code if i.op == "binary"],
                         ["**", "+"])
