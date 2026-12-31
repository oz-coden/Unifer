"""Check effect substitution and evidence using the runtime in either distribution."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "extension/runtime" if (ROOT / "extension").exists() else ROOT
sys.path.insert(0, str(CORE))
from unifer import Machine, StaticError, Unsupported


CALLBACKS = """int noisy(int n) {
    println(n);
    return 12 // n;
}
int divide(int n) = 12 // n;
int quiet(int n) = n;
int guard((int) -> int f) where {effectOf(f)} = (try f(0)).orElse(0);
"""


def labels(paths, effect):
    return [step.label for step in dict(paths)[effect]]


class EffectPaths(unittest.TestCase):
    def test_guard_resolves_before_check(self):
        src = CALLBACKS + """int safe() where {} = guard(divide);
int logged() where {Console} = guard(noisy);
void main() = println(logged());"""
        for engine in ("ast", "ir"):
            vm = Machine(src, engine=engine)
            with redirect_stdout(StringIO()) as output:
                vm.run()
            self.assertEqual(output.getvalue(), "0\n0\n")
            self.assertEqual(vm.effects["safe"], [])
            self.assertEqual(vm.effects["logged"], ["Console"])
            report = vm.effect_reports["logged"]
            self.assertEqual(labels(report.escaping, "Console"), ["guard", "try", "f", "noisy", "println"])
            self.assertEqual(labels(report.caught, "DivisionByZero")[-1], "// divisor")
            self.assertFalse(vm.effect_reports["main"].caught)

    def test_violation_omits_caught_and_permitted(self):
        src = CALLBACKS + "int use() where {Failure} = guard(noisy);"
        with self.assertRaisesRegex(StaticError, "use exceeds effect bound: Console") as caught:
            Machine(src).prepare()
        self.assertEqual([e for e, _ in caught.exception.evidence], ["Console"])
        steps = list(dict(caught.exception.evidence)["Console"])
        self.assertEqual(steps[0].offset, src.index("guard(noisy)"))
        self.assertEqual(steps[-1].offset, src.index("println"))

    def test_protected_and_direct_invocations_of_one_formal(self):
        for expr in ("f(0) + (try f(1)).orElse(1)", "(try f(1)).orElse(1) + f(0)"):
            src = CALLBACKS + f"""int both((int) -> int f) = {expr};
int run() = both(divide);"""
            report = Machine(src).inspect_effects()["run"]
            self.assertEqual(list(dict(report.escaping)["DivisionByZero"])[1].offset, src.rindex("f(0)"))
            self.assertIn("try", labels(report.caught, "DivisionByZero"))
            self.assertNotIn("try", labels(report.escaping, "DivisionByZero"))

    def test_nested_aliases_composition_and_lambda(self):
        for expr in ("alias", "alias >> quiet", "x => alias(x)"):
            src = CALLBACKS + f"""int wrap((int) -> int g) where {{effectOf(g)}} {{
    auto alias = g;
    return guard({expr});
}}
int use() where {{Console}} = wrap(noisy);"""
            vm = Machine(src)
            vm.prepare()
            self.assertEqual(vm.effects["wrap"], ["effectOf(g)"])
            self.assertEqual(vm.effects["use"], ["Console"])
            self.assertIn("DivisionByZero", dict(vm.effect_reports["use"].caught))

    def test_default_callbacks_and_earlier_arguments(self):
        vm = Machine(CALLBACKS + """int run((int) -> int f = noisy, (int) -> int g = f) = g(0);
int eval((int) -> int f, int value = (try f(0)).orElse(1)) = value;
int a() = run();
int b() where {} = run(quiet);
int c() = eval(noisy);
int d() where {} = eval(noisy, 3);""")
        vm.prepare()
        self.assertEqual(vm.effects["a"], ["Console", "DivisionByZero"])
        self.assertEqual(vm.effects["c"], ["Console"])
        self.assertIn("default value", labels(vm.effect_reports["c"].escaping, "Console"))
        self.assertEqual(vm.effects["d"], [])

    def test_capture_is_distinct_from_shadowing_formal(self):
        vm = Machine(CALLBACKS + """int outer((int) -> int f) {
    auto alias = f;
    int inner((int) -> int f) = alias(0) + f(1);
    return inner(quiet);
}
int run() = outer(noisy);""")
        vm.prepare()
        self.assertEqual(vm.effects["run"], ["Console", "DivisionByZero"])

    def test_inner_bound_cannot_authorize_captured_callback(self):
        src = CALLBACKS + """int outer((int) -> int f) {
    auto saved = f;
    int inner((int) -> int f) where {effectOf(f)} = saved(0);
    return inner(quiet);
}"""
        with self.assertRaisesRegex(StaticError, r"exceeds effect bound: effectOf\(f@"):
            Machine(src).inspect_effects()
        vm = Machine(src.replace("= saved(0)", "= f(0)"))
        vm.prepare()
        self.assertEqual(vm.effects["outer"], [])

    def test_recursion_shortest_path_and_tie_break(self):
        src = """void entry() {
    a();
    second();
    third();
}
void a() = b();
void b() {
    a();
    third();
}
void second() = println(2);
void third() = println(3);"""
        for _ in range(2):
            reports = Machine(src).inspect_effects()
            self.assertEqual(labels(reports["entry"].escaping, "Console"), ["second", "println"])
            self.assertEqual(labels(reports["a"].escaping, "Console"), ["b", "third", "println"])

    def test_recursive_callback_with_guard(self):
        vm = Machine(CALLBACKS + """int step((int) -> int f, int n) =
    n == 0 ? guard(f) : step(f, n - 1);
int go() where {Console} = step(noisy, 2);""")
        vm.prepare()
        self.assertEqual(vm.effects["go"], ["Console"])
        self.assertEqual(labels(vm.effect_reports["go"].caught, "DivisionByZero").count("step"), 1)

    def test_default_and_contract_are_caller_obligations(self):
        src = """int read() {
    println(0);
    return 1;
}
int required(int n = read()) where {} where n != 0 = 12 // n;
int missing() = required();
int known() where {} = required(3);"""
        reports = Machine(src).inspect_effects()
        self.assertEqual(reports["required"].escaping, ())
        self.assertEqual(reports["known"].escaping, ())
        self.assertEqual(labels(reports["missing"].escaping, "PreconditionViolation"), ["required", "precondition"])
        self.assertEqual(labels(reports["missing"].escaping, "Console"), ["required", "default n", "read", "println"])

    def test_overloads_and_overrides(self):
        src = """interface Reader {
    int read(int n);
}
class Quiet implements Reader {
    int read(int n) = n;
}
class Loud implements Reader {
    int read(int n) {
        println(n);
        return n;
    }
}
int echo(int n) = n;
String echo(String s) {
    println(s);
    return s;
}
int a() where {} = echo(1);
String b() = echo("text");
Array<int> via(Reader r) = [1].map(r.read);"""
        reports = Machine(src).inspect_effects()
        self.assertEqual(reports["a"].escaping, ())
        self.assertIn("String", labels(reports["b"].escaping, "Console")[0])
        self.assertEqual(labels(reports["via"].escaping, "Console"), ["map", "Loud.read", "println"])

    def test_async_start_wait_and_reset(self):
        vm = Machine("""void main() {
    auto handle = spawn fetchText("url");
    _ = try await handle;
}""")
        previous = vm.inspect_effects()
        self.assertEqual(vm.effects["main"], ["Network"])
        self.assertEqual(labels(previous["main"].escaping, "Network"), ["spawn"])
        for failure in ("NetworkError", "PermissionDenied"):
            self.assertEqual(labels(previous["main"].caught, failure), ["try", "await"])
        with self.assertRaisesRegex(Unsupported, "Network host"):
            vm.run(check_only=True)
        vm.source = "void main() {}"
        self.assertEqual(vm.inspect_effects()["main"].escaping, ())
        self.assertTrue(previous["main"].escaping)
        vm.source = "void main() where {} = println(1);"
        with self.assertRaises(StaticError):
            vm.inspect_effects()
        self.assertEqual(vm.effect_reports, {})

    def test_restricted_callback_and_condition(self):
        for source, reason in [
            ("Array<int> f() = [0].parallelMap(noisy);", "side-effect-free"),
            ("int f(int n) where noisy(n) > 0 = n;", "effect in condition"),
        ]:
            with self.subTest(source=source), self.assertRaisesRegex(StaticError, reason) as error:
                Machine(CALLBACKS + source).inspect_effects()
            self.assertEqual(labels(error.exception.evidence, "Console"), ["noisy", "println"])

    def test_abstract_boundary_preserves_side_effects(self):
        vm = Machine("""interface External {
    int value() where {Effect};
}
int use(External e) = (try e.value()).orElse(0);""")
        report = vm.inspect_effects()["use"]
        self.assertEqual(vm.effects["use"], ["SideEffect"])
        self.assertIn("Failure", dict(report.caught))

    def test_no_fabricated_origins(self):
        vm = Machine(CALLBACKS + """int call(Option<(int) -> int> f) = f.orElse(quiet)(0);""")
        report = vm.inspect_effects()["call"]
        self.assertEqual(labels(report.escaping, "UnknownCall"), ["unresolved call"])

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_web_specialization_of_concrete_callbacks(self):
        import ir_ts
        import scalar_ir
        source = CALLBACKS + """int fallback((int) -> int f = noisy) = guard(f);
int forward((int) -> int f) = guard(f);
void main() {
    auto alias = noisy;
    println(forward(alias));
    println(guard(quiet));
    println(fallback());
    int offset = 2;
    println(guard(n => noisy(n + offset)));
}"""
        for optimize in (False, True):
            vm = Machine(source, optimize=optimize)
            vm.prepare()
            program = scalar_ir.lower(vm, "web")
            js = ir_ts.emit(program, typed=False) + "\nrun();"
            text = subprocess.check_output(["node", "--input-type=module"], input=js,
                                           encoding="utf-8", timeout=15)
            self.assertEqual(text.splitlines(), ["0", "0", "0", "0", "0", "2", "6"])

    def test_cli_lists_without_host_or_constant_evaluation(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "main.uf"
            path.write_text('void main() {\n    _ = try await fetchText("url");\n}', encoding="utf-8")
            def cli(*args):
                return subprocess.run([sys.executable, str(CORE / "unifer.py"), *args, str(path)],
                                      capture_output=True, text=True, timeout=15)
            legacy = cli("--effects")
            self.assertEqual(legacy.returncode, 0, legacy.stderr)
            self.assertEqual(legacy.stdout, "main {Network}\n")
            detail = cli("--explain-effects")
            self.assertEqual(detail.returncode, 0, detail.stderr)
            self.assertIn("caught PermissionDenied", detail.stdout)
            self.assertIn("main.uf:2:13", detail.stdout)
            self.assertIn("Network host", cli("--check").stderr)
            path.write_text("const rat bad = 1 / 0;\nvoid main() {}", encoding="utf-8")
            self.assertEqual(cli("--explain-effects").stdout, "main {}\n")
            self.assertIn("cannot evaluate const", cli("--check").stderr)

    def test_cli_violation_crosses_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib.uf").write_text("public void emit() = println(1);", encoding="utf-8")
            main = root / "main.uf"
            main.write_text('import "lib.uf";\nvoid main() where {} = emit();', encoding="utf-8")
            result = subprocess.run([sys.executable, str(CORE / "unifer.py"), str(main)],
                                    capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            self.assertIn("main exceeds effect bound: Console", result.stderr)
            self.assertIn("main.uf:2:24", result.stderr)
            self.assertIn("lib.uf:1:22", result.stderr)


if __name__ == "__main__":
    unittest.main()
