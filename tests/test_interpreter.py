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
            "player": ["100", "70"],
            "battle": "8 14 0 2 17 14 6 0 8 14 17 14".split(),
            "delivery": ["pending", "UF-42"],
            "numbers": ["true", "true", "true", "-3", "2"],
            "effects": ["0.5", "0", "0.25", "3", "-1"],
            "tuples": ["4", "3", "2", "-4", "3"],
            "constraints": ["10", "0.25", "-1"],
        }
        for name, lines in expected.items():
            with self.subTest(name=name):
                program = (ROOT / "examples" / (name + ".uf")).read_text(encoding="utf-8")
                self.assertEqual(run(program, debug=True), lines)

    def test_missing_case_before_main(self):
        src = (ROOT / "examples/delivery.uf").read_text(encoding="utf-8")
        src = src.replace(",\n    Failed(reason) => reason", "")
        with self.assertRaisesRegex(Unsupported, "missing Failed"):
            run(src.replace("println(first.describe());", "println(badName);"))

    def test_guards_and_named_fields(self):
        src = """
            enum Reply { Waiting, Data(int id, String text) }
            String show(Reply r) = match (r) {
                Data(i, t) if i > 0 => $"{i}: {t}",
                Data(_, _) => "invalid",
                _ => "waiting"
            };
            void main() {
                println(Data(text: "hello", id: 4).show());
                println(show(Data(0, "unused")));
                println(Waiting.show());
            }
        """
        self.assertEqual(run(src), ["4: hello", "invalid", "waiting"])

    def test_guard_does_not_cover_case(self):
        with self.assertRaisesRegex(Unsupported, "missing B"):
            run("""
                enum E { A, B(int n) }
                int get(E x) = match (x) { A => 0, B(i) if i > 0 => i };
                void main() {}
            """)

    def test_enum_diagnostics(self):
        for arm, message in [("B => 2", "arity"), ("C => 2", "unknown"),
                             ("B(i, i) => 2", "distinct")]:
            with self.subTest(arm=arm), self.assertRaisesRegex(Unsupported, message):
                run("enum E { A, B(int x, int y) }\n"
                    "int f(E x) = match (x) { A => 1, " + arm + " };\nvoid main() {}")
        with self.assertRaisesRegex(Unsupported, "missing argument"):
            run("enum E { B(int x) }\nvoid main() {\n _ = B();\n}")

    def test_match_branch_scope_and_laziness(self):
        self.assertEqual(run("""
            enum E { A, B(int x) }
            void main() {
                int n = 42;
                auto value = B(7);
                println(match (value) { A => 1 / 0, B(n) => n });
                println(n);
                println(B(7) == B(7));
                println(B(7) == B(8));
            }
        """), ["7", "42", "true", "false"])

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

    def test_construction_and_atomic_updates(self):
        src = """
            class Gauge(private int limit) {
                private int hp = limit where 0 <= hp <= limit;
                public Self set(int n) = this.with(hp: n, limit: n);
                public Self shrink() = this.with(limit: 0);
                public int read() = hp;
            }
            void main() {
                auto old = new Gauge(5);
                println(old.set(10).read());
                auto rejected = try old.shrink();
                println(rejected.orElse(old).read());
                println(old.read());
            }
        """
        self.assertEqual(run(src), ["10", "5", "5"])
        with self.assertRaisesRegex(Fault, "InvariantViolation"):
            run(src.replace("new Gauge(5)", "new Gauge(-1)"))

    def test_child_invariant_on_inherited_update(self):
        with self.assertRaisesRegex(Fault, "InvariantViolation"):
            run("""
                class Base(protected int n) {
                    public Self next() = this.with(n: n + 1);
                }
                class Even extends Base(2) {
                    where n % 2 == 0;
                }
                void main() {
                    _ = new Even().next();
                }
            """)

    def test_inherited_contract_and_self(self):
        src = """
            class Base(private int n) {
                public int get() where return == n = n;
                public Self copy() = new Base(1);
            }
            class Child extends Base(7) {
                public override int get() = 0;
            }
            void main() {
                _ = new Child().get();
            }
        """
        with self.assertRaisesRegex(Fault, "PostconditionViolation"):
            run(src)
        with self.assertRaisesRegex(Unsupported, "Self"):
            run(src.replace("Child().get()", "Child().copy()"))

    def test_hidden_members(self):
        for suffix, reason in [("n", "private"), ("with(n: 3)", "private"), ("read()", "protected")]:
            with self.subTest(suffix=suffix), self.assertRaisesRegex(Unsupported, reason):
                run("class A(private int n) {\n protected int read() = n;\n}\n"
                    "void main() {\n _ = new A(1)." + suffix + ";\n}")

    def test_invalid_classes(self):
        for source, reason in [
            ("class A extends B {} class B extends A {}", "cyclic"),
            ("class A {\n public override int f() = 1;\n}", "override"),
            ("class A {\n private int n;\n}\nvoid main() {\n _ = new A();\n}", "uninitialized"),
        ]:
            with self.subTest(source=source), self.assertRaisesRegex(Unsupported, reason):
                run(source)

    def test_battle_boundaries(self):
        src = (ROOT / "examples/battle.uf").read_text(encoding="utf-8").split("void main()")[0]
        def battle(body):
            return run(src + "void main() {\n" + body + "\n}")
        self.assertEqual(battle("show(new Duel().turn(Potion));"), ["19", "38"])
        with self.assertRaisesRegex(Fault, "PreconditionViolation"):
            battle("_ = new Duel().turn(Potion).turn(Potion);")
        with self.assertRaisesRegex(Fault, "PreconditionViolation"):
            battle("_ = new Duel().turn(Strike).turn(Strike).turn(Strike).turn(Potion);")
        self.assertEqual(battle("println(new Knight(strength: 20).health());"), ["30"])



if __name__ == "__main__":
    unittest.main()
