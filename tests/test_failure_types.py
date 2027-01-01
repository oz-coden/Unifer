"""Failure sets, guarded patterns and the serialized Result boundary."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "extension/runtime" if (ROOT / "extension").exists() else ROOT
EXAMPLES = ROOT / "extension" if CORE != ROOT else ROOT / "examples"
sys.path.insert(0, str(CORE))
from unifer import Machine, StaticError
import ir_ts
import scalar_ir


SOURCE = """int readAt(int i) = 12 // [3, 0][i];
Result<int, DivisionByZero | IndexOutOfBounds> compute(int i) = try readAt(i);
int inspect(Result<int, IndexOutOfBounds | DivisionByZero> r, bool recover) = match (r) {
    Err(MathError) if recover => 100,
    Err(IndexOutOfBounds) => 42,
    Ok(n) if n == 4 => n,
    Ok(_) => 0,
    Err(DivisionByZero) => -1
};
int classify(int i) {
    auto r = (try [3, 0][i]).flatMap(x => try (12 // x));
    return inspect(r, false);
}
int safe() = match (try 1) { Ok(n) => n };
int nested(int d) = match (try (try (12 // d))) {
    Ok(inner) => match (inner) { Ok(n) => n, Err(DivisionByZero) => -1 }
};
void main() {
    println(classify(0));
    println(classify(1));
    println(classify(2));
    println(inspect(compute(1), true));
    println(safe());
    println(nested(0));
}"""


def lower():
    vm = Machine(SOURCE)
    vm.prepare()
    return scalar_ir.lower(vm, "web")


class FailureTypes(unittest.TestCase):
    def outputs(self, source, expected):
        for engine, optimize in (("ast", False), ("ir", False), ("ir", True)):
            with self.subTest(engine=engine, optimize=optimize), redirect_stdout(StringIO()) as out:
                Machine(source, engine=engine, optimize=optimize).run()
                self.assertEqual(out.getvalue().splitlines(), expected)

    def test_sample(self):
        self.outputs((EXAMPLES / "effects/failures.uf").read_text(encoding="utf-8"),
                     ["value = 4", "zero divisor", "invalid index"])

    def test_guards_families_and_flat_map(self):
        self.outputs(SOURCE, ["4", "-1", "42", "100", "1", "-1"])

    def test_missing_cases_precede_evaluation(self):
        for tail, missing in [("", "DivisionByZero.*IndexOutOfBounds"),
                              (", Err(DivisionByZero) => 0", "IndexOutOfBounds"),
                              (", Err(MathError) => 0", "IndexOutOfBounds"),
                              (", Err(_) if true => 0, Err(IndexOutOfBounds) => 0", "DivisionByZero")]:
            source = """void main() {
    println(1);
    auto r = try (12 // [3,0][0]);
    println(match (r) { Ok(n) => n""" + tail + """ });
}"""
            with self.subTest(tail=tail), redirect_stdout(StringIO()) as out:
                with self.assertRaisesRegex(StaticError, "missing Err.*" + missing):
                    Machine(source).run()
                self.assertEqual(out.getvalue(), "")

    def test_incorrect_patterns(self):
        for tag, reason in [("DivisonByZero", "unknown failure"), ("Overflow", "impossible")]:
            with self.subTest(tag=tag), self.assertRaisesRegex(StaticError, reason):
                Machine("int f(int d) = match (try (1 // d)) { Err(" + tag + ") => 0, _ => 1 };").prepare()
        with self.assertRaisesRegex(StaticError, "requires a failure type"):
            Machine("int f(Result<int, String> r) = match (r) { Err(DivisionByZero) => 0, _ => 1 };").prepare()
        with self.assertRaisesRegex(StaticError, "unknown identifier DivisionByZero"):
            Machine("int f(int d) = match (try (1 // d)) { Err(DivisionByZero) => DivisionByZero, _ => 1 };").prepare()

    def test_aliases_joins_and_widening(self):
        prefix = """type Issues = IndexOutOfBounds | DivisionByZero | DivisionByZero;
T id<T>(T x) = x;
Result<int, Issues> read(int i) = i == 0 ? try (12 // i) : id(try [1][i]);
Result<int, MathError | Issues> wide(int i) = read(i);
Result<int, Failure> general(int i) = wide(i);
"""
        self.outputs(prefix + """void main() {
    println(general(0));
    println(general(1));
}""", ["Err(DivisionByZero)", "Err(IndexOutOfBounds)"])
        with self.assertRaisesRegex(StaticError, "expected Result.*got Result<int, Failure>"):
            Machine(prefix + "Result<int, Issues> bad() = general(0);").prepare()
        with self.assertRaisesRegex(StaticError, "DivisionByZero .* IndexOutOfBounds"):
            Machine(prefix.replace("Issues> read", "DivisionByZero> read")).prepare()
        with self.assertRaisesRegex(StaticError, "union types"):
            Machine("Result<int, String | Overflow> bad() = try 1;").prepare()

    def test_declared_bound_and_guarded_catchall(self):
        body = """int inspect(Result<int, Failure> r) = match (r) {
    Ok(x) => x, Err(MathError) => 5, Err(e) if false => 1
};"""
        with self.assertRaisesRegex(StaticError, r"missing Err\(Failure\)"):
            Machine(body).prepare()
        self.outputs(body.replace(" if false", "") + """
void main() {
    println(inspect(try (1 // 0)));
    println(inspect(try [1][4]));
}""", ["5", "1"])

    def test_nested_and_independent_sites(self):
        self.outputs("""void main() {
    auto two = try (try (1 // 0));
    println(match (two) { Ok(inner) => match (inner) { Ok(n) => n, Err(MathError) => 8 } });
    println(match (try [1][4]) { Ok(n) => n, Err(IndexOutOfBounds) => 9 });
}""", ["8", "9"])

    def test_call_resolution_defaults_and_recursion(self):
        Machine("""int first(int n) = n == 0 ? 3 // n : second(n - 1);
int second(int n) = first(n);
int get(int x = [1][4]) = x;
Result<int, DivisionByZero> recursive() = try second(1);
Result<int, Never> supplied() = try get(2);
Result<int, IndexOutOfBounds> omitted() = try get();
""").prepare()

    def test_overload_waits_for_resolved_argument(self):
        cases = ["int pick(Result<int, DivisionByZero> r) = 1;",
                 "int pick(Result<int, IndexOutOfBounds> r) = 2 // 0;",
                 "int pick(Result<int, Failure> r) = 3;"]
        for order in (cases, reversed(cases)):
            source = "\n".join(order) + """
Result<int, Never> first() = try pick(try (12 // 0));
Result<int, DivisionByZero> second() = try pick(try [0][1]);
void main() {
    println(first());
    println(second());
}"""
            self.outputs(source, ["Ok(1)", "Err(DivisionByZero)"])
        with self.assertRaisesRegex(StaticError, "ambiguous overload"):
            Machine("\n".join(cases) + "\nint f() = pick(try 1);").prepare()

    def test_contract_proof_and_call_site(self):
        source = """int div(int x) where x != 0 = 1 // x;
Result<int, Never> safe(int x) where x != 0 = try div(x);
Result<int, PreconditionViolation> maybe(int x) = try div(x);
int local(int d) where d != 0 = match (try (12 // d)) { Ok(n) => n };
"""
        Machine(source).prepare()
        with self.assertRaisesRegex(StaticError, "PreconditionViolation"):
            Machine(source.replace("safe(int x) where x != 0", "safe(int x)")).prepare()

    def test_formal_stays_open_until_substitution(self):
        prefix = """int apply((int) -> int f, int n) where {effectOf(f)} = f(n);
int div(int n) = 1 // n;
Result<int, DivisionByZero> use(int n) = try apply(div, n);
"""
        Machine(prefix).prepare()
        with self.assertRaisesRegex(StaticError, r"missing Err\(Failure\)"):
            Machine(prefix + """int unknown((int) -> int f) = match (try f(0)) {
    Ok(n) => n, Err(DivisionByZero) => 0
};""").prepare()

    def test_effects_and_captured_errors_are_separate(self):
        vm = Machine("""int logged(int n) {
    println(n);
    return 12 // n;
}
Result<int, DivisionByZero> attempt(int n) where {Console} = try logged(n);
Result<int, Never> outer(int n) = try (attempt(n).orElse(0));""")
        report = vm.inspect_effects()
        self.assertEqual(vm.effects["outer"], ["Console"])
        self.assertFalse(report["outer"].caught)
        self.assertEqual(list(dict(report["attempt"].caught)), ["DivisionByZero"])

    def test_float_network_and_task_failures(self):
        vm = Machine("""Result<f32, Overflow | DivisionByZero> ratio(f32 n) = try (1f32 / n);
Result<String, NetworkError | PermissionDenied> fetch(String url) = try await fetchText(url);
""")
        vm.inspect_effects()
        self.assertEqual(vm.effects, {"ratio": [], "fetch": ["Network"]})
        self.assertEqual(set(dict(vm.effect_reports["ratio"].caught)), {"Overflow", "DivisionByZero"})
        self.assertEqual(set(dict(vm.effect_reports["fetch"].caught)), {"NetworkError", "PermissionDenied"})

    def test_repl_display(self):
        code = ":type try (12 // [3,0][1])\n:type try (try (1 // 0))\n:type try int(\"x\")\n"
        proc = subprocess.run([sys.executable, "-B", str(CORE / "unifer.py")], input=code,
                              text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), [
            "Result<int, DivisionByZero | IndexOutOfBounds>",
            "Result<Result<int, DivisionByZero>, Never>", "Result<int, DomainError>"])

    def test_ir_validation(self):
        original = lower()
        for opcode in ("result.failureIs", "attempt"):
            program = deepcopy(original)
            ins = next(ins for fn in program["functions"] for ins in fn["code"] if ins[0] == opcode)
            ins[3] = "Console"
            with self.subTest(opcode=opcode), self.assertRaisesRegex(ValueError, "failure"):
                ir_ts.emit(program)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_javascript_argument_boundary(self):
        program = lower()
        self.assertIn('Result<bigint, "DivisionByZero" | "IndexOutOfBounds">', ir_ts.emit(program))
        js = ir_ts.emit(program, typed=False) + """
const u = createProgram();
if (u.inspect({tag:"Err", value:"DivisionByZero"}, true) !== 100n) throw Error("family");
for (const value of ["DomainError", "Overflow", "Failure", "DivisionByZero "]) {
    let rejected = false;
    try { u.inspect({tag:"Err", value}, false); } catch(e) { rejected = e instanceof TypeError; }
    if (!rejected) throw Error("accepted " + value);
}
await run();
"""
        result = subprocess.run(["node", "--input-type=module"], input=js,
                                text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr[-700:])
        self.assertEqual(result.stdout.splitlines(), ["4", "-1", "42", "100", "1", "-1"])
