"""Cross-engine regression tests for loops, generic evidence, classes and JSON."""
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
import ir_c
from typecheck import StaticError
from unifer import Fault, Machine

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

STATE = r'''void main() {
    loop (Option<int> v = None) while (v.isNone()) {
        continue(Some(3));
    }
    println(v.orElse(0));
}
'''

SWAP = r'''int swap(int n) {
    loop (int a = 1, int b = 2, auto i = 0) while (i < n) {
        auto next = i + 1;
        continue(b, a, next);
    }
    return 10 * a + b;
}
void main() {
    println(swap(1));
    println(swap(0));
}
'''

EACH = r'''void main() {
    foreach (auto i in [1, 2]) {
        println(i);
    }
    foreach (int k in 3..5) {
        println(k);
    }
}
'''

JSON = r'''Result<String, String> roundTrip(String text) =
    parseJson(text).flatMap(j => toJson(j)).mapError(e => e + "!");
void main() {
    println(roundTrip("{\"score\":9007199254740993, \"xs\": [1.0,0.000000001, -2, true,null,\"a\"]}"));
    println(roundTrip("{\"x\":1,\"x\":2}"));
    println(parseJson("[1]") == parseJson("[1.0]"));
    println(parseJson("[true]") == parseJson("[1]"));
    println(parseJson("[1,2]").map(j => j.at(-1).flatMap(k => k.asInt()).orElse(0)));
    println(parseJson("false").map(j => j.asBool().orElse(true)));
    println(parseJson("null").map(j => j.isNull()));
}
'''

CLASSES = r'''class Player(public String name, public int score) {}
class Box<T>(public T data) {}
Array<Player> team() = [new Player("A", 10), new Player("B", 30)];
T first<T>(Array<T> xs) = xs[0];
String leader(Array<Player> xs) = first(xs.sortedByDescending(p => p.score)).name;
Option<Player> high(Array<Player> xs) = xs.find(p => p.score > 15);
void main() {
    println(leader(team()));
    println(team().concat(team()).unique().length());
    println(new Player("A", 10) in team());
    println(high(team()).map(p => p.name).orElse("-"));
    println([new Box<int>(2), new Box<int>(3)].map(b => b.data));
}
'''

PICK = r'''T pick<T>(T a, T b) = b;
void main() {
    println(pick([1], [2,3]));
    println(pick(None, Some(1)).orElse(0));
}
'''

LOOPS = (EXAMPLES / "loops.uf").read_text(encoding="utf-8")
SCORES = (EXAMPLES / "web_scores.uf").read_text(encoding="utf-8")


class Integration(unittest.TestCase):
    def compare(self, source, expected):
        for engine, opt in (("ast", False), ("ir", False), ("ir", True)):
            with redirect_stdout(StringIO()) as out:
                Machine(source, engine=engine, optimize=opt).run()
            self.assertEqual(out.getvalue().splitlines(), expected)
        self.assertEqual(javascript(source), expected)

    def test_deep_and_simultaneous(self):
        self.compare(LOOPS, ["50005000"] * 2)
        self.compare(STATE, ["3"])
        self.compare(SWAP, ["21", "12"])
        self.compare(EACH, list("12345"))
        self.assertEqual(javascript(LOOPS.replace("tailrec ", "")), ["50005000"] * 2)

    def test_contract_rechecked(self):
        source = """tailrec int down(int n) where n >= 0 = n == -2 ? n : down(n - 1);
void main() {
    println(down(2));
}"""
        for engine in ("ast", "ir"):
            with self.assertRaisesRegex(Fault, "PreconditionViolation"):
                Machine(source, engine=engine).run()

    def test_invalid_calls(self):
        for source in (LOOPS.replace("acc : sumTo", "acc : 1 + sumTo"),
                       LOOPS.replace("int acc) =", "int acc) where return >= 0 ="),
                       SWAP.replace("b, a, next", "b, a"),
                       SWAP.replace("b, a, next", "b, a, false"),
                       SWAP.replace("i < n", "n"),
                       PICK.replace("pick([1], [2,3])", "pick<Array<int, 1>>([1], [2,3])"),
                       PICK.replace("pick([1], [2,3])", 'pick([1], ["x"])'),
                       PICK.replace("println(pick(None, Some(1)).orElse(0))",
                                    "Array<Option<String>> wrong = pick([None], [Some(1)])"),
                       PICK.replace("println(pick(None, Some(1)).orElse(0))",
                                    "Option<String> wrong = pick(None, Some(1))")):
            with self.subTest(source=source), self.assertRaises(StaticError):
                Machine(source).run(check_only=True)

    def test_inference(self):
        self.compare(PICK, ["[2, 3]", "1"])
        self.compare(CLASSES, ["B", "2", "true", "B", "[2, 3]"])

    def test_json(self):
        self.compare(SCORES, ["['B', 'A']", "40", "50005000", "true", "[10,30]"])
        self.compare(JSON, ['Ok({"score":9007199254740993,"xs":[1.0,1E-9,-2,true,null,"a"]})',
                            "Err(InvalidJson!)", "true", "false", "Ok(2)", "Ok(false)", "Ok(true)"])
        self.assertEqual(javascript(JSON, r'''
const u = createProgram();
for (const s of ['{"a":1,"\u0061":2}', '[1,]', '1x', '"\\ud800"', '01', '{}{}', 'NaN'])
  console.log(formatValue(u.roundTrip(s)));
'''), ["Err(InvalidJson!)"] * 7)

    def test_contracts_without_classes(self):
        source = """tailrec int down(int n) where n >= 0 = n == -2 ? n : down(n - 1);
int post(int n) where return > 0 = abs(n);
void main() {}"""
        self.assertEqual(javascript(source, """
const u = createProgram();
console.log(String(u.post(-3n)));
for (const f of [()=>u.down(1200n), ()=>u.post(0n)]) {
  try { f(); } catch (e) { console.log(e.message); }
}"""), ["3", "PreconditionViolation", "PostconditionViolation"])

    def test_public_values(self):
        self.assertEqual(javascript(SCORES, '''
const u = createProgram();
console.log(u.report('{"score":5}'), u.report("bad"));
console.log(u.ranking(u.team(1n)).join());
for (const f of [()=>u.points({}), ()=>u.ranking([{}]), ()=>u.ranking([u.team(1n)])]) {
  try { f(); } catch(e) { console.log(e.message); }
}'''), ["Score: 5 InvalidJson", "A,B", *(["InvalidArguments"] * 3)])

    def test_bad_ir(self):
        program = lower(SCORES)
        fn = next(f for f in program["functions"] if f["name"] == "ranking")
        fn["types"][0] = "Array<@Ghost>"
        with self.assertRaises(ValueError):
            ir_ts.emit(program)
        program = lower(SWAP)
        code = program["functions"][0]["code"]
        jump = next(i for i in code if i[0] == "loop_back")
        jump[1] = len(code)
        with self.assertRaises(ValueError):
            ir_ts.emit(program)

    @unittest.skipUnless(shutil.which("tsc"), "requires tsc")
    def test_strict(self):
        with TemporaryDirectory() as d:
            paths = []
            for i, source in enumerate((LOOPS, JSON, SCORES, CLASSES, SWAP, EACH, PICK, STATE)):
                path = Path(d) / f"check{i}.ts"
                path.write_text(ir_ts.emit(lower(source)), encoding="utf-8")
                paths.append(str(path))
            proc = subprocess.run(["tsc", "--strict", "--target", "es2020", "--noEmit", *paths],
                                  capture_output=True, text=True, timeout=90)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    @unittest.skipUnless(shutil.which("cc"), "requires cc")
    def test_native(self):
        with TemporaryDirectory() as d:
            path = str(Path(d) / "a.out")
            cmd = ["cc", "-std=c99", "-Wall", "-Werror", "-x", "c", "-", "-lgmp", "-o", path]
            if subprocess.run(cmd, input="#include <gmp.h>\nint main(void){return 0;}", text=True,
                              capture_output=True).returncode:
                self.skipTest("requires C99 with GMP")
            for source, expected in [(LOOPS, ["50005000"] * 2), (SWAP, ["21", "12"])]:
                machine = Machine(source)
                machine.run(check_only=True)
                subprocess.run(cmd, input=ir_c.emit(scalar_ir.export(machine)), text=True, check=True)
                self.assertEqual(subprocess.check_output([path], text=True, timeout=10).splitlines(), expected)
