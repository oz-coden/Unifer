"""Differential checks for delayed evaluation, Web exports and worker dispatch."""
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
sys.path.insert(0, str(RUNTIME))
import ir_ts
import scalar_ir
from unifer import Machine

EXAMPLES = ROOT / "examples" if (ROOT / "examples").exists() else ROOT / "extension"


def lower(source):
    vm = Machine(source)
    vm.run(check_only=True)
    return scalar_ir.export(vm, web=True)


def javascript(source, suffix="await run();"):
    if not shutil.which("node"):
        raise unittest.SkipTest("Node.js unavailable")
    code = ir_ts.emit(lower(source), typed=False)
    proc = subprocess.run(["node", "--input-type=module"], input=code + "\n" + suffix,
                          text=True, capture_output=True, timeout=15)
    if proc.returncode:
        raise AssertionError(proc.stderr[-1500:])
    return proc.stdout.splitlines()


class WebSequences(unittest.TestCase):
    def compare(self, source, expected):
        for engine in ("ast", "ir"):
            with redirect_stdout(StringIO()) as output:
                Machine(source, engine=engine).run()
            self.assertEqual(output.getvalue().splitlines(), expected)
        self.assertEqual(javascript(source), expected)

    def test_identity_and_promotion(self):
        self.compare("""
Sequence<int> identity(Sequence<int> xs) = xs;
void main() {
    auto seq = [1, 2].lazy();
    println(seq === identity(seq));
    println(seq == identity(seq));
    println(seq === [1, 2].lazy());
}""", ["true", "true", "false"])
        for engine in ("ir", "ast"):
            with redirect_stdout(StringIO()) as output:
                Machine("""
Sequence<rat> promote(Sequence<int> xs) = xs;
void main() {
    println(promote([1].lazy()).first().orElse(0r) === 1r);
}""", engine=engine).run()
            self.assertEqual(output.getvalue(), "true\n")

    def test_counts_and_capacity(self):
        vm = Machine("""
int square(int n) = n * n;
Sequence<int> bounded() where {} = [1].lazy().take(0).drop(5);
int fast() where {} {
    auto f = memoize(square, 2);
    return f(1);
}
Sequence<int> limit(int n) = [1].lazy().take(n);
void main() {}
""")
        vm.run(check_only=True)
        self.assertEqual(vm.effects["bounded"], [])
        self.assertEqual(vm.effects["fast"], [])
        self.assertIn("DomainError", vm.effects["limit"])

    def test_public_collections_are_detached(self):
        source = """
class Bag(public Array<Array<int>> rows, public Map<int, int> labels) {}
Bag make() = new Bag([[1, 2]], new Map<int, int>().put(1, 2));
Array<Array<int>> read(Bag bag) = bag.rows;
Map<int, int> labels(Bag bag) = bag.labels;
void main() {}
"""
        self.assertEqual(javascript(source, """
const u = createProgram(), b = u.make(), rows = u.read(b);
console.log(Object.isFrozen(rows), Object.isFrozen(rows[0]));
u.labels(b).set(1n, 666n);
console.log(String(u.labels(b).get(1n)));"""), ["true true", "2"])

    def test_finite_and_short_circuit(self):
        self.compare("""
Option<(int, int)> next(int n) = n == 0 ? None : Some((n, n - 1));
void main() {
    auto xs = generate(1, n => 1 // (n - 1));
    println(xs.take(0).first());
    println(xs.take(1).toArray());
    println((1..1000000000000000).lazy().take(3).toArray());
    auto ys = unfold(5, next).drop(1).take(10);
    println(ys.filter(x => x < 4).takeWhile(x => x > 1).flatMap(x => [x, x]).toArray());
    foreach (auto y in ys.take(2)) {
        println(y);
    }
}""", ["None", "[1]", "[1, 2, 3]", "[3, 3, 2, 2]", "4", "3"])

    def test_stream_tuple_option(self):
        self.compare("""void main() {
    auto pair = generate((0, 1), p => (p[1], p[0] + p[1])).drop(5).first();
    println(pair.map(p => p[0]).orElse(-1));
}
""", ["5"])

    def test_lazy_brand(self):
        source = """
Sequence<int> make() = [1, 2].lazy();
Option<int> head(Sequence<int> xs) = xs.first();
void main() {}
"""
        self.assertEqual(javascript(source, """
const u = createProgram();
console.log(formatValue(u.head(u.make())));
try { u.head({}); } catch (e) { console.log(e.message); }"""), ["Some(1)", "InvalidArguments"])

    def test_pipeline(self):
        source = (EXAMPLES / "web_pipeline.uf").read_text()
        self.compare(source, ["[0, 1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89]", "[9, 25, 9, 25, 49]",
                              "[49, 9, 25, 1]"])
        self.assertEqual(javascript(source, """
const u = createProgram();
globalThis.Worker = class {constructor() {throw Error("denied");}};
console.log(formatValue(await u.oddSquares([3n, 2n, 1n])));"""), ["[9, 1]"])

    def test_worker_order_and_errors(self):
        source = """
class Bias(public int n) {}
Array<int> plus(Array<int> xs) {
    auto b = new Bias(3);
    return xs.parallelMap(x => x + b.n);
}
Array<int> fail(Array<int> xs) = xs.parallelMap(n => n == 0 ? 1 // n : [1][n]);
void main() {}
"""
        self.assertEqual(javascript(source, """
import {runInNewContext} from "node:vm";
let completed = 0, terminated = 0;
globalThis.Worker = class {
  postMessage(data) {
    const self = {postMessage: result => {completed++; this.onmessage({data: result});}};
    runInNewContext(workerSource, {self});
    setTimeout(() => self.onmessage({data: structuredClone(data)}), data.xs[0] === 0n ? 20 : 0);
  }
  terminate() { terminated++; }
};
const u = createProgram();
console.log(formatValue(await u.plus([0n, 8n, 1n, 5n, 0n])));
try { await u.fail([0n, 1n]); } catch(e) { console.log(e.message); }
console.log(completed, terminated);
"""), ["[3, 11, 4, 8, 3]", "DivisionByZero", "6 6"])

    def test_memo_hits_lru_and_retry(self):
        self.assertEqual(javascript("void main() {}", """
let calls = 0;
const cached = memoizeValue(x => {calls++; if (!x) throw Error(); return x;}, 2n);
for (const x of [1, 2, 1, 3, 2, 0, 0]) { try { cached([x]); } catch {} }
console.log(calls);"""), ["6"])

    def test_reject_malformed_ir(self):
        for op, field, replacement in (("memo.new", 3, 99), ("parallelMap", 2, 999),
                                       ("lazy.take", 0, "lazy.toArray")):
            program = lower((EXAMPLES / "web_pipeline.uf").read_text())
            ins = next(ins for fn in program["functions"] for ins in fn["code"] if ins[0] == op)
            ins[field] = replacement
            with self.subTest(op=op), self.assertRaises(ValueError):
                ir_ts.emit(program)

    @unittest.skipUnless(shutil.which("tsc"), "TypeScript unavailable")
    def test_typescript(self):
        with TemporaryDirectory() as tmp:
            paths = []
            for name in ("web_pipeline", "lazy", "parallel"):
                path = Path(tmp) / (name + ".ts")
                path.write_text(ir_ts.emit(lower((EXAMPLES / (name + ".uf")).read_text())))
                paths.append(path)
            proc = subprocess.run(["tsc", "--strict", "--target", "es2020", "--noEmit", *paths],
                                  text=True, capture_output=True, timeout=90)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
