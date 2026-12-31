"""Cross-target checks for conversions, structural equality and host boundaries."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
sys.path.insert(0, str(CORE))
import ir_ts
import native_c
import numeric
import scalar_ir
from diagnostics import StaticError, Unsupported
from library_ops import encode, parse_number
from unifer import Machine


SOURCE = """class Box<T>(public T field) {}
bool test(rat n) = n === 1r;
rat total(rat n) {
    return n;
}
(int x, int y) named() = (1,2);
void main() {
    (int x, int y) a = (1,2);
    (int y, int x) b = (1,2);
    (int, int) pos = (1,2);
    println(pos == (1,2));
    println(a == b);
    println(a === named());
    println([a] === [b]);
    println(new Box<int>(1) === new Box<rat>(1r));
    println(new Box<int>(1) == new Box<rat>(1r));
    Array<(int x, int y)> c = [(1,2)];
    println([a] === c);
    println(c == [(1,2)]);
    println(Some(a) == Some(b));
    println([1].map(test));
    println([1,2].sumOf(total) === 3r);
    println([1,2].map((rat q) => q === 1r));
    println([1,2r][0] === 1r);
    println(min(2,3r) === 2r);
    println((true ? 1 : 2r) === 1r);
    foreach (rat n in [1,2]) {
        println(n === 1r);
    }
    println(try (-1 << -1));
    println(try (3 >> 1));
    println(["a\u3000b","c\u200dd"]);
    println(toString(factorial(1600)).length());
    println(toIntOrNone("9".repeat(4301)).isSome());
}
"""
EXPECTED = """true
false
true
false
false
true
true
false
false
[true]
true
[true, false]
true
true
true
true
false
Err(DomainError)
Ok(1)
['a\\u3000b', 'c\\u200dd']
4434
true
"""


BOUNDARIES = """Set<rat> copySet(Set<rat> a) = a;
bool isLabeled((int x, int y) p) = p === (1,2);
bool isPositional((int, int) p) = p === (1,2);
int requireNumber(int x) {
    assert(x > 0);
    assertEqual(x, 2);
    return x;
}
void main() {
    (int x,int y) point = (1,2);
    println((false ? point : (1,2)) === point);
    println((false ? (1,2) : point) === point);
    println([(1,2),point][0] === point);
    println((true ? (1r,2) : (1,2r)) === (1r,2r));
    println([(1,2)].map(isLabeled));
    println([point].map(isPositional));
    println(try int("\u3000-０_７\u00a0"));
    println(try int("𝟏𝟐"));
    println(try int("1__2"));
    println(try int("1_"));
    println(try int("_1"));
    println(try int("+"));
    println(try int("a"));
    println(try int("9e100"));
    println(toString(int("9".repeat(5000))).length());
    println(toIntOrNone("\u3000+003\u3000"));
    println(toIntOrNone("１"));
    println(toIntOrNone("1_2"));
    println("\u3000\u00a0 test\u3000".trim());
    println(int(-5 / 2));
    println(int(1 / 2));
    auto a = new Set([1r, 1 / 2, 2 / 4, -1r]);
    auto b = new Set<rat>([1, -1]);
    println(a);
    println(1 in a);
    println(1 in [1r]);
    println(1r in a);
    println(a.contains(-1));
    println(a.remove(3 / 6));
    println(a.intersection(b));
    println(a.union(b.add(1r)));
    println(a.difference(b));
    println(a == b.add(2 / 4));
    println(b === new Set([1,-1]));
    println(new Set([1,-1]) == b);
    println(b == new Set([1,-1]));
    println(new Set<int>() === new Set<rat>());
    println(new Set(["1"]) == new Set([1r]));
    println(a.size());
    println(try requireNumber(0));
    println(try requireNumber(1));
    println(try requireNumber(2));
    println(true === false);
    println("x" != "y");
    println((point, 3) == ((1, 2), 3));
    println((point, 3) === (point, 3));
}
"""
BOUNDARY_OUTPUT = (
    "true\ntrue\ntrue\ntrue\n[false]\n[true]\n"
    "Ok(-7)\nOk(12)\n" + "Err(DomainError)\n" * 6 +
    "5000\nSome(3)\nNone\nNone\ntest\n-2\n0\n"
    "Set{1, 0.5, -1}\ntrue\ntrue\ntrue\ntrue\n"
    "Set{1, -1}\nSet{1, -1}\nSet{1, 0.5, -1}\nSet{0.5}\n"
    "true\nfalse\ntrue\ntrue\ntrue\nfalse\n3\n"
    "Err(AssertionError)\nErr(AssertionError)\nOk(2)\n"
    "false\ntrue\nfalse\ntrue\n"
)

EXACT_JSON = """void main() {
    println(toJson([1r,1 / 8, -1 / 4]));
    println(toJson(10 ** 4500).orElse("").length());
    println(toJson(1 / 3));
    println(toRatOrNone("\u00a01/3\u3000"));
    println(int(-2.99f64));
}
"""
JSON_OUTPUT = "Ok([1,0.125,-0.25])\n4501\nErr(NonTerminatingDecimal)\nSome(1/3)\n-2\n"


def compile_source(source=SOURCE, target="typed"):
    machine = Machine(source)
    machine.run(check_only=True)
    return scalar_ir.lower(machine, target)


class Consistency(unittest.TestCase):
    def test_evaluators(self):
        for engine, optimize in (("ast", False), ("ir", False), ("ir", True)):
            with self.subTest(engine=engine, optimize=optimize), redirect_stdout(StringIO()) as out:
                Machine(SOURCE, engine=engine, optimize=optimize).run()
                self.assertEqual(out.getvalue(), EXPECTED)

    def test_conversions_and_joins(self):
        for source, expected in ((BOUNDARIES, BOUNDARY_OUTPUT), (EXACT_JSON, JSON_OUTPUT)):
            for engine, optimize in (("ast", False), ("ir", False), ("ir", True)):
                with self.subTest(engine=engine, optimize=optimize), redirect_stdout(StringIO()) as out:
                    Machine(source, engine=engine, optimize=optimize).run()
                    self.assertEqual(out.getvalue(), expected)

    def test_conflicting_labels(self):
        for left, right in (("a", "b"), ("b", "a")):
            with self.assertRaisesRegex(StaticError, "incompatible branches"):
                compile_source(f"""void main() {{
    (int x, int y) a = (1, 2);
    (int y, int x) b = (1, 2);
    println(true ? {left} : {right});
}}""")

    def test_type_metadata(self):
        p = compile_source()
        self.assertEqual(p, compile_source(target="web"))
        self.assertEqual(p, compile_source(target="native"))
        labels = next(ins[2] for fn in p["functions"] for ins in fn["code"] if ins[0] == "namedTuple")
        labels[0] = labels[1]
        for emit in (ir_ts.emit, native_c.emit):
            with self.assertRaisesRegex(ValueError, "tuple labels"):
                emit(p)

    def test_integer_io_is_local(self):
        limit = getattr(sys, "get_int_max_str_digits", lambda: None)
        original = limit()
        for n in (639, 640, 4300, 4301, 6000):
            digits = "9" * n
            integer = parse_number(digits).fields[0]
            self.assertEqual(numeric.integer_text(integer), digits)
            self.assertEqual(encode(integer), digits)
            self.assertEqual(parse_number(digits + "/3", True).fields[0] * 3, integer)
        self.assertEqual(limit(), original)
        with self.assertRaises(ValueError):
            numeric.read_integer("1" * 650 + "e90000")

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_web(self):
        js = ir_ts.emit(compile_source(), typed=False) + "\nawait run();"
        result = subprocess.run(["node", "--input-type=module"], input=js, capture_output=True,
                                encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, EXPECTED)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_web_boundaries(self):
        checks = """
const u = createProgram();
const a = makeNumber("rat", 1n, 2n), b = makeNumber("rat", 2n, 4n);
const original = new Set([a, b]);
const result = u.copySet(original);
if (result.size !== 1 || !result.has(b) || [...result][0] !== a) throw Error("key identity");
result.delete(b);
if (result.size || original.size !== 2) throw Error("snapshot isolation");
result.add(b);
result.clear();
if (result.has(a)) throw Error("stale index");
if (u.isLabeled([1n, 2n]) || !u.isPositional([1n, 2n])) throw Error("label conversion");
"""
        for source, expected, extra in ((BOUNDARIES, BOUNDARY_OUTPUT, checks), (EXACT_JSON, JSON_OUTPUT, "")):
            js = ir_ts.emit(compile_source(source, "web"), typed=False)
            result = subprocess.run(["node", "--input-type=module"], capture_output=True, text=True,
                                    input=js + "\nawait run();\n" + extra, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, expected)

    @unittest.skipUnless(shutil.which("node") and shutil.which("tsc"), "requires Node.js and tsc")
    def test_typescript_boundaries(self):
        ts = ir_ts.emit(compile_source(BOUNDARIES, "web"))
        with TemporaryDirectory() as tmp:
            source = Path(tmp, "boundary.mts")
            source.write_text(ts + """
const half = makeNumber("rat", 1n, 2n);
const u = createProgram();
const values: ReadonlySet<rat> = u.copySet(new Set([half]));
if (!values.has(makeNumber("rat", 2n, 4n))) throw Error("fraction lookup");
// @ts-expect-error JS callers must construct rational elements explicitly.
if (false) u.copySet(new Set([1n]));
run();
""", encoding="utf-8")
            proc = subprocess.run(["tsc", "--strict", "--target", "ES2020", "--module", "ES2020",
                                   source.name], cwd=tmp, capture_output=True, text=True, timeout=45)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            result = subprocess.run(["node", "boundary.mjs"], cwd=tmp, capture_output=True,
                                    encoding="utf-8", timeout=20, check=True)
            self.assertEqual(result.stdout, BOUNDARY_OUTPUT)

    def test_approximate(self):
        source = """void main() {
    println(-0f32);
    println(-0f64);
    println(-0.0);
    println(abs(-1f32) === 1f32);
}"""
        program = compile_source(source)
        with redirect_stdout(StringIO()) as out:
            Machine(source).run()
        self.assertEqual(out.getvalue(), "0.0\n0.0\n0\ntrue\n")
        with self.assertRaisesRegex(Unsupported, "f32"):
            native_c.emit(program)
        if shutil.which("node"):
            result = subprocess.run(["node", "--input-type=module"], capture_output=True,
                                    text=True, input=ir_ts.emit(program, typed=False) + "\nawait run();",
                                    timeout=20, check=True)
            self.assertEqual(result.stdout, out.getvalue())


class Native(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cc = next((shutil.which(n) for n in ("cc", "gcc", "clang") if shutil.which(n)), None)
        if not cls.cc:
            raise unittest.SkipTest("requires a C compiler")
        with TemporaryDirectory() as tmp:
            probe = subprocess.run([cls.cc, "-x", "c", "-", "-lgmp", "-o", "check.exe"], cwd=tmp,
                                   input="#include <gmp.h>\nint main(void){return 0;}", text=True,
                                   capture_output=True, timeout=30)
            if probe.returncode:
                raise unittest.SkipTest("requires GMP")

    def test_native(self):
        self.assert_native(SOURCE, EXPECTED)

    def test_native_boundaries(self):
        self.assert_native(BOUNDARIES, BOUNDARY_OUTPUT)

    def assert_native(self, source, expected):
        with TemporaryDirectory() as tmp:
            exe = Path(tmp, "test.exe")
            build = subprocess.run([self.cc, "-std=c99", "-DUNIFER_CHECK_VALUES", "-x", "c", "-",
                                    "-lgmp", "-o", exe], input=native_c.emit(compile_source(source, "native")),
                                   text=True, capture_output=True, timeout=60)
            self.assertEqual(build.returncode, 0, build.stderr)
            result = subprocess.run([exe], capture_output=True, encoding="utf-8", timeout=15, check=True)
            self.assertEqual(result.stdout, expected)
            self.assertEqual(result.stderr, "")

    @unittest.skipUnless(os.name == "posix", "requires POSIX signals")
    def test_cancellation_reaps_child_before_cleanup(self):
        import selectors
        # The readiness marker makes the test independent of compiler speed.
        code = "#include <stdio.h>\n#include <unistd.h>\nint main(void) {puts(\"ready\"); fflush(stdout); sleep(8); puts(\"late\");}"
        runner = "from native_runner import run; raise SystemExit(run(" + repr(code) + "))"
        with TemporaryDirectory() as scratch, selectors.DefaultSelector() as ready:
            with subprocess.Popen([sys.executable, "-B", "-c", runner], cwd=CORE,
                                  env={**os.environ, "TMPDIR": scratch}, stdout=subprocess.PIPE) as child:
                try:
                    ready.register(child.stdout, selectors.EVENT_READ)
                    self.assertTrue(ready.select(20))
                    self.assertEqual(child.stdout.readline().strip(), b"ready")
                    child.terminate()
                    self.assertEqual(child.wait(timeout=5), 130)
                    self.assertTrue(ready.select(2))
                    self.assertEqual(child.stdout.read(), b"")
                    self.assertEqual(list(Path(scratch).iterdir()), [])
                finally:
                    if child.poll() is None:
                        child.kill()
