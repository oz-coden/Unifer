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

    def test_calls_and_partial_application(self):
        src = program("""auto fs = [abs(_)];
            println(fs[0](-3));
            println(id<int>(4));
            println(delta(y: 1, x: 7));
            println([1,2].map(x => x + 1));
            println(new Set([3, 1, 3]).toArray());""",
            "T id<T>(T x) = x;\nint delta(int x, int y) = x - y;")
        vm = self.compare(src, "3\n4\n6\n[2, 3]\n[3, 1]\n")
        self.assertTrue({"global", "hole", "call"} <= {i.op for p in vm.plans.values() for i in p.code})

    def test_polymorphic_lambda(self):
        vm = self.compare(program("""auto f = x => x;
            println(f(1));
            println(f("two"));"""), "1\ntwo\n")
        self.assertFalse(any(i.op == "load" and i.data == "x" and p.types[i.dest] == "String"
                             for p in vm.plans.values() for i in p.code))

    def test_fault_positions(self):
        for expr in ('int($"bad")', 'int($"")', 'int($"a{1}b")', 'int("bad")', 'sqrt(-1)', '1 / 0', '[1][-2]', '2 ** (1 / 2)',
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

    def test_temporary_storage_and_captured_alias(self):
        src = program("""auto p = new Point(0, 1).with(x: 2);
            auto alias = p;
            auto read = () => p.x;
            auto q = p.with(x: trace(3)).with(y: trace(4)).with(x: trace(5));
            println($"{alias.x},{p.y},{read()} / {q.x},{q.y}");""",
            """class Point(public int x, public int y) {}
            int trace(int n) {
                println(n);
                return n;
            }""")
        raw, opt = self.compare(src, "3\n4\n5\n2,1,2 / 5,4\n")
        self.assertEqual(sum(i.op == "with" for p in raw.plans.values() for i in p.code), 4)
        ops = [i.op for p in opt.plans.values() for i in p.code]
        self.assertEqual(ops.count("construct_with"), 1)
        self.assertEqual(ops.count("with_chain"), 1)
        self.assertNotIn("ast", ops)

    def test_dynamic_invariant_before_next_update(self):
        src = program("""Base original = new Bounded(5);
            println(try original.with(n: trace(-1)).with(n: trace(4)));
            println(try new Bounded(-2).with(n: trace(5)));
            println(original.n);""", """class Base(public int n) {}
            class Bounded(int start) extends Base(start) {
                where n >= 0;
            }
            int trace(int n) {
                println(n);
                return n;
            }""")
        self.compare(src, "-1\nErr(InvariantViolation)\nErr(InvariantViolation)\n5\n")

    def test_private_storage_stays_inside_branch(self):
        src = program("""auto p = new Point(1);
            foreach (bool b in [true, false]) {
                auto q = b ? p.with(x: 2).with(x: 3) : new Point(4).with(x: 5);
                println(q.x);
            }
            println(try p.with(x: 7).with(x: [8][1]));
            println(p.x);""", "class Point(public int x) {}")
        self.compare(src, "3\n5\nErr(IndexOutOfBounds)\n1\n")

    def test_calls_spread_and_failure_boundary(self):
        src = program("""auto xs = [trace(1), trace(2)];
            auto f = add(3, _);
            println($"n={add(...xs)}, {f(4)}");
            println([0, ...xs].map(twice >> inc).fold(0, add));
            println((try [3][0]).orElse(trace(9)));
            println(try add(trace(4), [1][2]));
            println(String.format("{0}", " TeST ").trim().lower());""",
            """int add(int a, int b) = a + b;
            int twice(int a) = 2 * a;
            int inc(int a) = a + 1;
            int trace(int n) {
                println(n);
                return n;
            }""")
        raw, opt = self.compare(src, "1\n2\nn=3, 7\n9\n9\n3\n4\nErr(IndexOutOfBounds)\ntest\n")
        for vm in (raw, opt):
            ops = {i.op for p in vm.plans.values() for i in p.code}
            self.assertTrue({"spread", "hole", "join", "try", "member"} <= ops)
            self.assertNotIn("ast", ops)

    def test_single_use_required_for_update_fusion(self):
        from ir_opt import optimize
        code = (Instruction("load", 0, 0, data="original"),
                Instruction("with", 1, 1, (0,), ()),
                Instruction("with", 2, 2, (1,), ()),
                Instruction("tuple", 3, 3, (1, 2)),
                Instruction("result", 4, inputs=(3,)))
        plan = Plan("alias", 0, ("Point", "Point", "Point", "pair"), code)
        plan.verify()
        self.assertEqual(optimize(plan, None), plan)

    def test_materialize_only_final_unchecked_instance(self):
        from unittest.mock import patch
        source = program("""auto p = new Point(1).with(x: 2);
            auto q = p.with(x: 3).with(x: 4).with(x: 5);
            println(p.x + q.x);""", "class Point(public int x) {}")
        for flag, count in [(False, 5), (True, 2)]:
            vm = Machine(source, optimize=flag)
            with patch.object(vm.objects, "finish", wraps=vm.objects.finish) as finish:
                with redirect_stdout(StringIO()) as out:
                    vm.run()
                self.assertEqual(out.getvalue(), "7\n")
                self.assertEqual(finish.call_count, count)


class Ownership(unittest.TestCase):
    defs = """class P(public int x, public int y) {
        public int get() = x;
    }
    P make(int n) = new P(n, 2);
    P move(P p, int d) {
        return p.with(x: p.x + d);
    }
    P swap(P p) = p.with(x: p.y, y: p.x);
    """

    def check(self, body, expected, counts, extra=""):
        from unittest.mock import patch
        src = program(body, self.defs + extra)
        ast, text = run(src, "ast")
        self.assertEqual(text, expected)
        for flag, count in zip((False, True), counts, strict=True):
            vm = Machine(src, optimize=flag)
            with patch.object(vm.objects, "finish", wraps=vm.objects.finish) as finish:
                with redirect_stdout(StringIO()) as out:
                    vm.run()
                self.assertEqual(out.getvalue(), text)
                self.assertEqual(vm.effects, ast.effects)
                self.assertEqual(finish.call_count, count)
            if not flag:
                self.assertNotIn(" reuse ", "\n".join(vm.ir_listing()))
        return "\n".join(vm.ir_listing())

    def test_factory_local_function_and_return(self):
        listing = self.check("""auto answer = compute();
            println($"{answer.x}/{answer.y}");""", "2/10\n", (4, 1), """P compute() {
                P a = make(4);
                auto b = a.with(x: a.x + 1);
                auto c = move(b, 5);
                return swap(c);
            }""")
        self.assertIn("fresh via make", listing)
        self.assertIn("reuse a", listing)
        self.assertIn("reuse b via move", listing)
        self.assertIn("reuse c via swap", listing)

    def test_alias_capture_and_later_reads(self):
        for before, read in [("auto other = p;", "other.x"), ("auto f = p.get;", "f()"),
                             ("auto f = () => p.x;", "f()"), ("int f() = p.x;", "f()"),
                             ("auto xs = [p];", "xs[0].x"), ("", "p.x")]:
            with self.subTest(read=read, before=before):
                listing = self.check(f"""auto p = make(3);
                    {before}
                    auto q = move(p, 10);
                    println({read});
                    println(q.x);""", "3\n13\n", (2, 2))
                self.assertNotIn("reuse p", listing)

    def test_transfer_fresh_result_only(self):
        listing = self.check("""auto original = make(3);
            auto p = move(original, 10);
            auto q = move(p, 20);
            println(original.x);
            println(q.x);""", "3\n33\n", (3, 2))
        self.assertNotIn("reuse original", listing)
        self.assertIn("reuse p via move", listing)

    def test_shadowed_function_does_not_receive_storage(self):
        listing = self.check("""auto move = identity;
            auto p = make(3);
            auto q = move(p, 10);
            auto r = swap(q);
            println(r.y);""", "3\n", (2, 2), "P identity(P p, int d) = p;")
        self.assertNotIn("reuse p", listing)

    def test_contract_and_later_group_require_old_value(self):
        self.check("""auto p = make(2);
            auto q = checked(p);
            auto r = q.with(x: 9).with(y: q.x);
            println(r.y);""", "3\n", (4, 3),
            "P checked(P p) where return.x == p.x + 1 = p.with(x: p.x + 1);")

    def test_runtime_subclass_must_check_before_next_statement(self):
        self.check("println(try invalid());", "Err(InvariantViolation)\n", (2, 2),
            """class Bounded(int n) extends P(n, 1) {
                where x >= 0;
            }
            P invalid() {
                P a = new Bounded(2);
                auto b = move(a, -3);
                return b.with(x: 4);
            }""")

    def test_separate_iterations_and_outer_value(self):
        self.check("""auto outer = make(3);
            foreach (int n in [1, 2]) {
                auto inner = move(outer, n);
                auto swapped = swap(inner);
                println(swapped.y);
            }
            println(outer.x);""", "4\n5\n3\n", (5, 3))

    def test_old_value_stored_inside_result(self):
        listing = self.check("""auto a = new Link(1, None);
            auto b = a.with(n: 2, prev: Some(a));
            println(b.prev.orElse(b).n);""", "1\n", (2, 2),
            "class Link(public int n, public Option<Link> prev) {}")
        self.assertNotIn("reuse a", listing)

    def test_two_independent_buffers_and_evaluation_order(self):
        self.check("""auto a = make(1);
            auto b = make(2);
            auto c = a.with(x: trace(a.y), y: trace(a.x));
            auto d = move(b, trace(4));
            println($"{c.x},{c.y}/{d.x},{d.y}");""", "2\n1\n4\n2,1/6,2\n", (4, 2),
            """int trace(int n) {
                println(n);
                return n;
            }""")
