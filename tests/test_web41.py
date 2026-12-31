"""Exercise checked Web modules from the language and from their public ES API."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
EXAMPLES = ROOT / "examples" if (ROOT / "examples").exists() else ROOT / "extension"
sys.path.insert(0, str(RUNTIME))
import ir_ts
import scalar_ir
from unifer import Machine

SAMPLES = ("arguments", "arrays", "battle", "constraints", "containers", "delivery",
           "effects", "locals", "numbers", "player", "precision", "status", "structures",
           "vectors", "web/scoreboard")
SCORE = (EXAMPLES / "web/scoreboard.uf").read_text(encoding="utf-8")


def lower(source, **kwargs):
    vm = Machine(source, **kwargs)
    vm.run(check_only=True)
    return scalar_ir.export(vm, web=True)


def node(program, action="await run();"):
    if not shutil.which("node"):
        raise unittest.SkipTest("requires Node.js")
    code = ir_ts.emit(program, typed=False) + "\n" + action
    p = subprocess.run(["node", "--input-type=module"], input=code, capture_output=True,
                       encoding="utf-8", timeout=30)
    if p.returncode:
        raise AssertionError(p.stderr[-1600:])
    return p.stdout


class WebIntegration(unittest.TestCase):
    def test_checked_examples(self):
        for name in SAMPLES:
            with self.subTest(name=name):
                path = EXAMPLES / (name + ".uf")
                m = Machine.from_file(path, engine="ast")
                with redirect_stdout(StringIO()) as expected:
                    m.run()
                vm = Machine.from_file(path)
                vm.run(check_only=True)
                self.assertEqual(node(scalar_ir.export(vm, web=True)), expected.getvalue())

    def test_public_boundary(self):
        node(lower(SCORE), """
import assert from "node:assert/strict";
const u = createProgram();
assert.equal(u.report(32n,32n), "Draw");
assert.equal(u.describe, undefined);
assert.equal(u.report(40n,25n), "Invalid board");
assert.equal(formatValue(u.outcome(22n,39n)), "Win(White, 17)");
assert.equal(formatValue(u.blackShare(1n,2n)), "1/3");
assert.equal(formatValue(u.blackShare(0n,0n)), "0");
assert.equal(formatValue(u.percent(makeNumber("rat",1n,8n))), "12.5");
assert.throws(()=>u.percent({kind:"rat",n:1n,d:2n}), TypeError);
assert.throws(()=>u.percent(makeNumber("real",1n,2n)), TypeError);
assert.throws(()=>u.outcome(-1n,20n), /PreconditionViolation/);
""")

    def test_enum_match_and_result(self):
        source = """enum Shape { Point, Rect(int w, int h) }
class Box<T>(public T value) {}
Shape rect(int w, int h) = Rect(h: h, w: w);
int area(Shape s) = match (s) { Point => 0, Rect(w, h) => w * h };
Result<Box<int>, String> score(String s) = parseJson(s).map(doc => new Box<int>(doc.asInt().orElse(0)));
int read(Result<Box<int>, String> v) = match (v) { Ok(b) => b.value, Err(_) => -1 };
void main() {}"""
        node(lower(source), """
import assert from "node:assert/strict";
const u = createProgram();
assert.equal(u.area(u.rect(4n,7n)),28n);
assert.equal(formatValue(u.rect(4n,7n)), "Rect(4, 7)");
assert.equal(u.read(u.score("42")),42n);
assert.equal(u.read(u.score("bad")),-1n);
assert.throws(()=>u.read({tag:"Ok", value:{value:42n}}), TypeError);
assert.throws(()=>u.area({tag:"Point"}), TypeError);
""")

    def test_numerics(self):
        source = """T id<T>(T x) = x;
void main() {
    println(id(0.5));
    println(1 / 3);
    println(1 / 3f);
    println(sqrt(2));
    println(1.0f32 + 0.000000059604644775390625f32);
    println(0.1f64 + 0.2f64);
    println(9007199254740993 / 3);
    println(try (1 // 0));
    println(try (1 / 0));
    println(try sqrt(-1));
    println(0.1f64 == 0.1r);
    println(0.5f32 == 1 / 2);
    println(1r === 1);
}"""
        for precision in [8, 34, 55]:
            with self.subTest(precision=precision):
                with redirect_stdout(StringIO()) as out:
                    Machine(source, precision=precision).run()
                self.assertEqual(node(lower(source, precision=precision)), out.getvalue())

    def test_default_and_order(self):
        source = """int next(int x) {
    println(x);
    return x + 1;
}
int pair(int a, int b = a + 3) = a * 10 + b;
void main() {
    println(pair(2));
    println(pair(b: next(4), a: next(2)));
}"""
        self.assertEqual(node(lower(source)), "25\n4\n2\n35\n")

    def test_try_in_an_expression(self):
        source = """int safe(int n) = (try (100 // n)).orElse(0);
void main() {
    println([2, 0, 5].map(n => (try (100 // n)).orElse(0)));
    println(safe(0));
}"""
        self.assertEqual(node(lower(source)), "[50, 0, 20]\n0\n")

    def test_bad_ir(self):
        for opcode, pos, invalid in [("attempt", 2, 999999), ("variantField", 4, 999999),
                                     ("variantIs", 3, "@Outcome$Bogus"), ("num", 4, "0"),
                                     ("numberOp", 2, "invalid")]:
            with self.subTest(opcode=opcode):
                p = lower(SCORE)
                ins = next(i for f in p["functions"] for i in f["code"] if i[0] == opcode)
                ins[pos] = invalid
                with self.assertRaises(ValueError):
                    ir_ts.emit(p)

    @unittest.skipUnless(shutil.which("tsc"), "requires tsc")
    def test_strict(self):
        with TemporaryDirectory() as d:
            paths = []
            for name in SAMPLES:
                vm = Machine.from_file(EXAMPLES / (name + ".uf"))
                vm.run(check_only=True)
                module = ir_ts.emit(scalar_ir.export(vm, web=True))
                if name == "web/scoreboard":
                    module += """
const api = createProgram();
api.percent(makeNumber("rat",1n,3n));
// @ts-expect-error A real is a different numeric domain.
api.percent(makeNumber("real",1n,3n));
"""
                path = Path(d) / (Path(name).stem + ".ts")
                path.write_text(module, encoding="utf-8")
                paths.append(str(path))
            proc = subprocess.run(["tsc", "--strict", "--target", "es2020", "--noEmit", *paths],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
