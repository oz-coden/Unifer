"""Mainless npm libraries: reachability, public contracts, packaging and consumers."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
sys.path.insert(0, str(CORE))
from diagnostics import StaticError, Unsupported
from package_manifest import PackageError, save
from unifer import Machine
import ir_ts
import npm_library
import scalar_ir


class Libraries(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.output = self.root / "dist"

    def project(self, source, exports=("answer",), **fields):
        package = dict(name="Sample", version="0.1.0", entry="lib.uf", dependencies={},
                       library={"name": "@example/sample", "exports": list(exports)}, **fields)
        save(self.root / "unifer.json", package)
        (self.root / "lib.uf").write_text(source, encoding="utf-8")
        return self.root

    def checked(self, source, *args, **options):
        vm = Machine.from_file(self.project(source, *args, **options))
        vm.prepare()
        return vm

    def cli(self, *args, ok=True):
        p = subprocess.run([sys.executable, "-B", str(CORE / "unifer.py"), *args],
                           cwd=self.root, text=True, capture_output=True, timeout=90)
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        return p.stdout if ok else p.stderr

    def test_existing_program_contract(self):
        vm = self.checked("int answer() = 42;")
        for target in ("web", "native", "scalar"):
            with self.assertRaisesRegex(Unsupported, "main"):
                scalar_ir.lower(vm, target)
        program = scalar_ir.lower(vm, "library", exports=["answer"])
        self.assertNotIn("entry", program)
        with self.assertRaisesRegex(ValueError, "entry"):
            ir_ts.emit(program)
        with self.assertRaisesRegex(ValueError, "library roots"):
            ir_ts.emit(dict(program, entry=0), library=[("answer", ())])

    def test_library_template(self):
        self.cli("pkg", "init", "Demo", "--lib")
        self.cli("--check", "--build-lib", "dist", ".")
        self.assertFalse(self.output.exists())
        self.cli("pkg", "lock")
        self.cli("--locked", "--check", "--build-lib", "dist", ".")
        m = self.root / "unifer.json"
        m.write_text(m.read_text().replace('"demo"', '"variant"'))
        self.assertIn("lock mismatch", self.cli("--locked", "--build-lib", "dist", ".", ok=False))

    def test_cli_preview(self):
        self.project("namespace Demo;\npublic int answer(int value) = value;")
        ts = self.cli("--emit-ts", ".")
        js = self.cli("--emit-js", ".")
        for source in (ts, js):
            self.assertIn("as answer }", source)
            self.assertNotIn("export function run", source)
            self.assertNotIn("export function createProgram", source)
        self.assertIn("(value: bigint) => bigint", ts)
        self.assertNotIn("(value: bigint) => bigint", js)
        self.assertFalse(self.output.exists())

    def test_packaged_example_can_be_checked_before_install(self):
        examples = ROOT / "extension" if (ROOT / "extension").exists() else ROOT / "examples"
        shutil.copytree(examples / "npm/heading-ids", self.root, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".unifer", "node_modules", "dist"))
        self.cli("--check", "--build-lib", "dist", ".")
        ts = self.cli("--emit-ts", ".")
        self.assertIn('from "change-case"', ts)
        self.assertIn("headings: readonly string[]", ts)
        self.assertNotIn("as insert }", ts)
        self.assertIn("pkg install", self.cli("--build-lib", "dist", ".", ok=False))
        self.assertFalse(self.output.exists())

    def test_callback_effects_in_export_metadata(self):
        vm = self.checked("""int noisy(int n) {
    println(n);
    return 1 // n;
}
int guard((int) -> int f, int n) = (try f(n)).orElse(0);
int answer(int n) where {Console} = guard(noisy, n);""")
        manifest, module = npm_library.prepare(vm)
        self.assertEqual(manifest["unifer"]["effects"], {"answer": ["Console"]})
        self.assertIn("(n: bigint) => bigint", module)
        self.assertNotIn("as guard }", module)
        self.assertNotIn("as noisy }", module)
        self.assertNotIn("caught DivisionByZero", module)

    def test_library_names(self):
        for exports in ([], ["answer", "answer"], ["main"], ["then"], ["default"], ["x.y"], [None]):
            with self.subTest(exports=exports), self.assertRaises(PackageError):
                self.checked("int answer() = 1;", exports)
        with self.assertRaisesRegex(PackageError, "library.exports.*absent"):
            self.checked("int answer() = 42;", ["absent"])

    def test_entry_declarations(self):
        for source, message in [
            ("private int answer() = 1;", "must be public"),
            ("T answer<T>(T x) = x;", "concrete signature"),
            ("int answer(int n) = 1;\nint answer(String s) = 2;", "concrete signature"),
        ]:
            with self.subTest(source=source), self.assertRaisesRegex(StaticError, message):
                self.checked(source)
        self.project("namespace Demo;\nprivate int answer() = 3;")
        self.assertRegex(self.cli("--check", ".", ok=False), r"lib.uf:2:\d+:.*must be public")

    def test_reject_opaque_and_host_signatures(self):
        for text, reason in [
            ("class Box(public int n) {}\nBox answer() = new Box(1);", "cannot expose"),
            ('String answer() = await fetchText("https://example.org");', "host for Network"),
            ('String answer() = readText("a").orElse("");', "host for FileRead"),
        ]:
            with self.subTest(text=text), self.assertRaisesRegex(Unsupported, reason):
                npm_library.prepare(self.checked(text))

    def test_unrelated_main_and_unused_dependencies(self):
        vm = self.checked("""import npm::lodash;
Array<String> unused(Array<String> xs) = lodash.uniq(xs);
void main() {
    println(await fetchText("https://example.org"));
}
int answer() = 42;
""", npm={"lodash": {"version": "4.18.1"}})
        manifest, text = npm_library.prepare(vm)
        self.assertEqual(manifest["dependencies"], {})
        self.assertEqual(manifest["unifer"]["effects"], {"answer": []})
        for word in ("lodash", "example.org", "unused", "export function run"):
            self.assertNotIn(word, text)

    def test_async_signature_and_pinned_dependency(self):
        npm = {"example": {"version": "1.2.3", "bindings": {
            "format": "unifer.npm/1", "package": "example", "style": "namespace",
            "methods": {"contains": {"params": ["String"], "result": "bool", "promise": True}}
        }}}
        vm = self.checked("""import "npm:example" as ext;
private bool inner(String key) = await ext.contains(key);
bool answer(String label) = inner(label);""", npm=npm)
        manifest, source = npm_library.prepare(vm)
        self.assertEqual(manifest["dependencies"], {"example": "1.2.3"})
        self.assertEqual(["Npm"], manifest["unifer"]["effects"]["answer"])
        steps = dict(vm.effect_reports["answer"].escaping)["Npm"]
        self.assertEqual([step.label for step in steps], ["inner", "await", "npm::example::contains"])
        self.assertIn("(label: string) => Promise<boolean>", source)

    def test_no_unpinned_dependency(self):
        vm = self.checked("""import npm::lodash;
Array<String> answer(Array<String> xs) = lodash.uniq(xs);""")
        with self.assertRaisesRegex(PackageError, "register npm:lodash"):
            npm_library.prepare(vm)

    def test_rebuild_protects_other_files(self):
        vm = self.checked("int answer() = 42;")
        def compile_fixture(source, base, path):
            for name in ("index.mjs", "index.d.mts"):
                (path / name).write_text("fixture")
        with patch.object(npm_library, "compile_module", compile_fixture), patch("builtins.print"):
            npm_library.build(vm, self.output)
            npm_library.build(vm, self.output)
            unrelated = self.output / "notes.txt"
            unrelated.write_text("retain")
            with self.assertRaisesRegex(PackageError, "refusing to overwrite"):
                npm_library.build(vm, self.output)
            self.assertEqual(unrelated.read_text(), "retain")
            unrelated.unlink()
            module = self.output / "index.mjs"
            module.write_text("edited")
            with self.assertRaisesRegex(PackageError, "refusing to overwrite"):
                npm_library.build(vm, self.output)
            self.assertEqual(module.read_text(), "edited")
        with patch.object(npm_library, "compile_module", side_effect=PackageError("tsc error")):
            with self.assertRaisesRegex(PackageError, "tsc error"):
                npm_library.build(vm, self.output)
            self.assertEqual(module.read_text(), "edited")

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_reachable_callbacks_and_private_recursion(self):
        (self.root / "math.uf").write_text("""namespace numbers;
private int down(int x) = x <= 0 ? 0 : 1 + down(x - 1);
public int plus(int x) = down(x) + 1;
""")
        vm = self.checked("""import "math.uf" as num;
private bool one(rat x) = x === 1r;
Array<bool> answer(Array<int> xs) = xs.map(num::plus).map(one);
""")
        p = scalar_ir.lower(vm, "library", exports=["answer"])
        js = ir_ts.emit(p, typed=False, library=[("answer", ("xs",))])
        (self.root / "demo.mjs").write_text(js)
        node = subprocess.run(["node", "--input-type=module", "-e",
            "import {answer} from './demo.mjs'; console.log(JSON.stringify(answer([0n, 1n, 3n])))"],
            text=True, cwd=self.root, capture_output=True, timeout=20)
        self.assertEqual(node.returncode, 0, node.stderr)
        self.assertEqual(node.stdout.strip(), "[true,false,false]")

    @unittest.skipUnless(shutil.which("tsc") and shutil.which("node"), "requires TypeScript and Node.js")
    def test_separate_strict_consumer(self):
        self.project("""namespace Demo;
private int twice(int x) = x * 2;
Array<int> scores(Array<int> points) = points.map(twice);
rat half(rat value) = value / 2;
bool createProgram(bool enabled) = !enabled;
int positive(nat n) = n;
""", ["scores", "half", "createProgram", "positive"])
        app = self.root / "app"
        dest = app / "node_modules/@example/sample"
        self.cli("--build-lib", str(dest), ".")
        declaration = (dest / "index.d.mts").read_text()
        self.assertIn("points: readonly bigint[]", declaration)
        self.assertNotIn("twice", declaration)
        self.assertNotIn("run(", declaration)
        (app / "consumer.mts").write_text("""import * as api from "@example/sample";
const values: readonly bigint[] = api.scores([1n, 2n]);
if (values.join() !== "2,4" || !Object.isFrozen(values)) throw Error("scores");
const h = api.half({kind: "rat", n: 2n, d: 6n});
if (h.n !== 1n || h.d !== 6n) throw Error("number normalization");
if (!api.createProgram(false)) throw Error("shadowed runtime name");
if (Object.keys(api).sort().join() !== "createProgram,half,positive,scores") throw Error("exports");
function invalid(action: () => unknown) {
    try { action(); } catch (e) { if (e instanceof TypeError) return; }
    throw Error("missing runtime type check");
}
invalid(() => api.positive(-1n));
// @ts-expect-error Only bigint[] is accepted.
invalid(() => api.scores([2]));
// @ts-expect-error Output arrays are read-only.
invalid(() => values.push(3n));
""")
        subprocess.run(["tsc", "--strict", "--target", "ES2022", "--module", "NodeNext", "consumer.mts"],
                       check=True, cwd=app, timeout=90)
        subprocess.run(["node", "consumer.mjs"], check=True, cwd=app, timeout=20)

    @unittest.skipUnless(shutil.which("tsc") and shutil.which("node"), "requires TypeScript and Node.js")
    def test_failure_union_consumer(self):
        self.project("""private int readAt(int i) = 12 // [3, 0][i];
Result<int, DivisionByZero | IndexOutOfBounds> compute(int i) = try readAt(i);
int recover(Result<int, DivisionByZero | IndexOutOfBounds> r) = match (r) {
    Ok(x) => x, Err(DivisionByZero) => -1, Err(IndexOutOfBounds) => -2
};
Result<int, Never> safe() = try (1 + 2);
""", ["compute", "recover", "safe"])
        self.cli("--build-lib", "dist", ".")
        (self.root / "consumer.mts").write_text("""import {compute, recover, safe} from "./dist/index.mjs";
const issue = compute(1n);
if (issue.tag === "Ok") throw Error("expected Err");
const value: "DivisionByZero" | "IndexOutOfBounds" = issue.value;
if (value !== "DivisionByZero" || recover(issue) !== -1n) throw Error("wrong failure");
const sure = safe();
if (sure.tag === "Err") {
    const impossible: never = sure.value;
    throw Error(impossible);
}
let rejected = false;
try {
    // @ts-expect-error The public contract excludes other members of MathError.
    recover({tag:"Err", value:"Overflow"});
} catch (e) { rejected = e instanceof TypeError; }
if (!rejected) throw Error("missing boundary check");
""", encoding="utf-8")
        subprocess.run(["tsc", "--strict", "--target", "ES2022", "--module", "NodeNext", "consumer.mts"],
                       check=True, cwd=self.root, timeout=90)
        subprocess.run(["node", "consumer.mjs"], check=True, cwd=self.root, timeout=20)
