"""Parity and host boundaries for generated ES modules."""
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
from unifer import Machine, fixture_host

NAMES = ("tasks", "library", "toolkit", "wordcount", "linear_stats", "web/draw")


def sample(name, engine="ir"):
    return Machine.from_file(EXAMPLES / (name + ".uf"), engine=engine,
                             fetch_text=fixture_host(EXAMPLES / "responses.json"))


def program(vm):
    vm.run(check_only=True)
    return scalar_ir.export(vm, web=True)


def execute(vm, js="await run();"):
    if not shutil.which("node"):
        raise unittest.SkipTest("requires Node")
    source = ir_ts.emit(program(vm), typed=False)
    result = subprocess.run(["node", "--input-type=module"], input=source + "\n" + js,
                            capture_output=True, encoding="utf-8", timeout=20)
    if result.returncode:
        raise AssertionError(result.stderr[-1200:])
    return result.stdout


class WebStandard(unittest.TestCase):
    def test_examples(self):
        for name in NAMES:
            with self.subTest(name=name):
                with redirect_stdout(StringIO()) as output:
                    sample(name, "ast").run()
                self.assertEqual(execute(sample(name), 'await run(undefined,{fetchText: async () => "Hello from Unifer!"});'),
                                 output.getvalue())

    def test_files(self):
        self.assertEqual(execute(sample("wordcount"), """
const files = new Map([["words.txt","A a\\n猫"]]);
await run(undefined, {readText: k => files.get(k), writeText: (k,v) => files.set(k,v)});
console.log(files.get("counts.txt"));"""), "a: 2\n猫: 1\nWrote 11 bytes\na: 2\n猫: 1\n")

    def test_task_errors(self):
        self.assertEqual(execute(sample("tasks")), "started\nunavailable\n")
        self.assertEqual(execute(sample("tasks"), """
let calls = 0;
await run(undefined, {fetchText: async () => { calls++; throw new Error("offline"); }});
console.log(calls);"""), "started\nunavailable\n1\n")

    def test_standard_assertions(self):
        self.assertEqual(execute(sample("toolkit"), """
const u = createProgram();
u.test_calendar();
u.test_labels();
u.bench_label();"""), "")

    def test_values(self):
        source = '''void main() {
    println(try new Date(1900, 2, 29));
    println(new Date(4, 2, 28).plusDays(1));
    println(new Path("/a/b").parent().join("c.txt"));
    println("ab-12".replaceRegex("[0-9]+", "$1"));
    println(try "aa".matches("["));
    println("1/0".toRatOrNone());
    println("-1.25".toRatOrNone());
    println(round(-2.5r));
    println(ceil(-1.25r));
    println(floor(-1.25r));
    println([1.25r, -2r, 2.5r].sorted());
    println([2r, 0.5r].product());
    auto (x, r) = new Random(-1).nextInt(0, 9999999999999999999999);
    println(x);
}'''
        with redirect_stdout(StringIO()) as output:
            Machine(source, engine="ast").run()
        self.assertEqual(execute(Machine(source)), output.getvalue())

    def test_nested_capture(self):
        source = """rat measure(Array<rat> xs) {
    return xs.average().map(m => xs.fold(0r, (s, x) => s + x * m)).orElse(0r);
}
void main() {
    println(measure([1, 2]));
}"""
        self.assertEqual(execute(Machine(source)), "4.5\n")

    def test_verify(self):
        data = program(sample("tasks"))
        code = data["functions"][data["entry"]]["code"]
        next(ins for ins in code if ins[0] == "spawn")[0] = "readText"
        with self.assertRaises(ValueError):
            ir_ts.emit(data)

    @unittest.skipUnless(shutil.which("tsc"), "requires TypeScript")
    def test_strict(self):
        with TemporaryDirectory() as path:
            files = []
            for name in NAMES:
                file = Path(path, Path(name).name + ".ts")
                file.write_text(ir_ts.emit(program(sample(name))), encoding="utf-8")
                files.append(file)
            out = subprocess.run(["tsc", "--strict", "--target", "es2020", "--noEmit", *files],
                                 capture_output=True, text=True, timeout=120)
            self.assertEqual(out.returncode, 0, out.stdout[:1200])
