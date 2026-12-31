"""Collection storage isolation and standalone scalar code generation."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension").exists() else ROOT
sys.path.insert(0, str(RUNTIME))
import ir_c
import ir_ts
import scalar_ir
from objects import Fault, Unsupported
from ownership import Transfer
from unifer import Machine, equal
from valueops import Collection


def run(source, engine="ir", optimize=True):
    vm = Machine(source, engine=engine, optimize=optimize)
    with redirect_stdout(StringIO()) as output:
        vm.run()
    return vm, output.getvalue()


class CollectionMoves(unittest.TestCase):
    def compare(self, source):
        reference, text = run(source, "ast")
        for opt in (False, True):
            vm, actual = run(source, optimize=opt)
            self.assertEqual((actual, vm.effects), (text, reference.effects))
        return "\n".join(vm.ir_listing())

    def test_array_in_place_and_single_evaluation(self):
        source = """int twice(int x) {
            println(x);
            return x * 2;
        }
        bool keep(int x) = x > 4;
        void main() {
            Array<int> a = [1, 2, 3];
            auto b = [...a, 4];
            auto c = b.map(twice);
            auto d = c.filter(keep);
            println(d);
        }"""
        values = []
        original = Transfer.publish
        def record(move, value, owner):
            values.append(value)
            return original(move, value, owner)
        with patch.object(Transfer, "publish", record):
            listing = self.compare(source)
        self.assertIn("reuse c", listing)
        self.assertEqual(len(values), 4)
        self.assertTrue(all(x is values[0] for x in values))
        self.assertEqual(values[0], [6, 8])

    def test_keep_shared_and_captured_arrays(self):
        listing = self.compare("""int inc(int n) = n + 1;
        void main() {
            auto a = [1, 2];
            auto copy = a;
            auto b = [...a, ...a];
            auto f = () => b[0];
            auto c = b.map(inc);
            println(copy);
            println(f());
            println(c);
        }""")
        self.assertNotIn(" reuse ", listing)

    def test_shared_paths_and_collisions(self):
        p = sys.hash_info.modulus
        for kind in ("Map", "Set"):
            old = Collection(kind)
            for k in (0, p, 2*p, 17, 18, 19):
                old = old.put(k, None, equal)
            before = list(old.pairs)
            token = object()
            branch = old.remove(p, equal, owner=token)
            root = branch._order
            updated = branch.put(p, None, equal, owner=token)
            self.assertIs(root, updated._order)
            self.assertEqual(list(old.pairs), before)
            self.assertEqual(list(updated), [0, 2*p, 17, 18, 19, p])
            other = updated.remove(17, equal, owner=object())
            self.assertIn(17, list(updated))
            self.assertNotIn(17, list(other))

    def test_set_algebra_and_map_call(self):
        listing = self.compare("""Map<String,int> add(Map<String,int> m, int n) = m.put("x", n);
        void main() {
            auto m = new Map<String,int>();
            auto n = m.put("a", 1).put("b", 2);
            auto o = add(n, 4);
            auto p = o.remove("a").put("b", 8);
            println(o);
            println(p);
            auto a = new Set([1, 2, 3, 4]);
            auto b = a.add(5).remove(2);
            auto c = b.union(new Set([6, 7])).intersection(new Set([3, 4, 5, 7]));
            auto d = c.difference(new Set([4, 7]));
            println(d.toArray());
        }""")
        self.assertIn("reuse n via add", listing)
        self.assertNotIn("reuse o", listing)
        self.assertIn("reuse c", listing)
        self.assertIn("[edit]", listing)

    def test_noop_does_not_grant_shared_nodes(self):
        self.compare("""void main() {
            auto a = new Set([1, 2, 3, 4]);
            auto b = a.add(2);
            auto c = b.remove(3).add(9);
            println(a.toArray());
            println(c.toArray());
        }""")


SAMPLE = """int fact(int n) = n <= 1 ? 1 : n * fact(n - 1);
int div(int x, int y) = x // y;
bool fits(int x) = -5 <= x <= 5;
void main() {
    int n = 50;
    println(fact(n));
    println(fits(3) && !fits(9));
    println(false && div(1, 0) == 2);
    println(div(-12, -5));
    println(-12 % -5);
    println(div(-12, 5));
    println(12 % -5);
}"""


class NpmBackend(unittest.TestCase):
    def compile(self, source):
        from modules import Project
        project = Project.untitled(source)
        vm = Machine(project.source)
        vm.project = project
        vm.run(check_only=True)
        return scalar_ir.export(vm, web=True)

    def interop(self, text=None):
        import npm_bridge
        root = EXAMPLES / "npm/interop"
        npm = npm_bridge.Registry([root / "bindings.json"])
        path = root / "main.uf"
        vm = Machine.from_file(path, buffers={path: text} if text else None, npm=npm)
        vm.run(check_only=True)
        return vm, scalar_ir.export(vm, web=True)

    def test_npm_records_callbacks_and_promises(self):
        vm, program = self.interop()
        self.assertEqual(set(vm.effects["title"]), {"Npm"})
        self.assertEqual(set(vm.effects["main"]), {"Npm", "Console"})
        npm = vm.project.npm
        ts = ir_ts.emit(program, npm=npm)
        self.assertIn("await npmPromise(", ts)
        self.assertIn("export async function run", ts)
        self.assertIn('["visible"]: function', ts)
        self.assertIn('["title"]: async function', ts)
        self.assertIn("Promise<string>", ts)
        for value in ([], [888], [0], [3, 99], [3, 0, 1], "fn"):
            bad = deepcopy(program)
            op = next(i for f in bad["functions"] for i in f["code"]
                      if i[0] == "npm" and i[2].endswith("::transform"))
            op[-1] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                ir_ts.emit(bad, npm=npm)

    def test_npm_async_rejections(self):
        source = (EXAMPLES / "npm/interop/main.uf").read_text(encoding="utf-8")
        for bad in (source.replace("await ", ""), source.replace("await ", "spawn "),
                    source.replace("s => prefix + s.upper()", "s => true"),
                    source.replace("labels.transform(original,", "labels.transform(text,"),
                    source.replace("original.text", "original.missing"),
                    source.replace("String prefix) {", "String prefix) where {} {"),
                    source.replace("visible));", "s => s.upper()));")):
            with self.subTest(source=bad), self.assertRaises(Unsupported):
                self.interop(bad)
        with self.assertRaisesRegex(ValueError, "synchronous callback"):
            self.interop(source.replace("!text.trim().isEmpty()", 'title(text, "#").isEmpty()'))

    def test_npm_callback_effects_and_named_fields(self):
        vm, _ = self.interop('''import "npm:unifer-labels" as labels;
bool logged(String text) {
    println(text);
    return true;
}
Array<String> filter(Array<String> xs) = labels.select(xs, logged);
void main() {}
''')
        self.assertEqual(set(vm.effects["filter"]), {"Npm", "Console"})
        with self.assertRaises(Unsupported):
            self.interop('''import "npm:unifer-labels" as labels;
void main() {
    (String name, bool active) x = ("Hi", true);
    auto result = await labels.transform(x, s => s);
}
''')

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_npm_runtime_boundary(self):
        vm, program = self.interop()
        js = ir_ts.emit(program, npm=vm.project.npm, typed=False)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "node_modules/unifer-labels"
            shutil.copytree(EXAMPLES / "npm/interop/labels", pkg)
            (root / "main.mjs").write_text(js, encoding="utf-8")
            test = """import assert from 'node:assert/strict';
import {createProgram, run} from './main.mjs';
const p = createProgram(), lines = [];
await run(s => lines.push(s));
assert.deepEqual(lines, ['unifer -> #UNIFER', "['Java', 'Unifer']"]);
assert.equal(await p.title("a", "$"), "a -> $A");
assert.equal(p.visible('   '), false);
"""
            subprocess.run(["node", "--input-type=module"], cwd=root, input=test,
                           text=True, check=True, timeout=12)
            (pkg / "index.js").write_text("""
export function create(text) {
  if (text === 'bad-shape') return {text};
  if (text === 'bad-type') return {text, active: 1};
  return {text, active:true};
}
export function transform(input, cb) {
  if (input.text === 'not-promise') return input;
  if (input.text === 'bad-callback') return Promise.resolve(cb(42));
  if (input.text === 'reject') return Promise.reject(Error('rejected'));
  return Promise.resolve({text:1, active:false});
}
""", encoding="utf-8")
            test = """import assert from 'node:assert/strict';
import {createProgram} from './main.mjs';
const p = createProgram();
for (const [value, error] of [['bad-shape',/InvalidNpmRecord/],['bad-type',/InvalidArguments/],
  ['not-promise',/InvalidNpmPromise/], ['bad-callback',/InvalidArguments/], ['reject',/rejected/],
  ['invalid-resolution',/InvalidArguments/]]) await assert.rejects(p.title(value, ''), error);
"""
            subprocess.run(["node", "--input-type=module"], cwd=root, input=test,
                           text=True, check=True, timeout=12)

    def test_npm_binding_and_effects(self):
        vm = Machine.from_file(EXAMPLES / "npm/main.uf")
        vm.run(check_only=True)
        self.assertEqual(set(vm.effects["main"]), {"Console", "Npm", "Overflow"})
        js = ir_ts.emit(scalar_ir.export(vm, web=True), typed=False)
        self.assertEqual(js.count('import lodash from "lodash";'), 1)
        self.assertIn("lodash.reverse(Array.from(", js)
        with self.assertRaisesRegex(Unsupported, "--run-js"):
            Machine.from_file(EXAMPLES / "npm/main.uf").run()
        for call in ("ld.uniq(xs)", "ld::uniq(xs)", "uniq(ld, xs)", "dedup(xs)"):
            src = ('import "npm:lodash" as ld;\nuse ld.uniq as dedup;\n'
                   'Array<int> f(Array<int> xs) where {Npm} = ' + call + ';\nvoid main() {}')
            self.assertIn("lodash.uniq(", ir_ts.emit(self.compile(src)))
        self.assertNotIn("lodash", ir_ts.emit(self.compile('import npm::lodash;\nvoid main() {}')))

    def test_npm_options_and_indices(self):
        src = """import npm::lodash;
Array<T> clean<T>(Array<T> xs) = lodash.uniq(xs);
Option<int> at(Array<int> xs, int n) = lodash.nth(clean(xs), n);
Array<bool> front(Array<bool> xs) where {Npm} = lodash.take(xs);
Array<String> middle(Array<String> xs) = lodash.slice(xs, 1, 3);
void main() {}
"""
        data = self.compile(src)
        self.assertEqual(data["functions"][0]["returns"], "Option<int>")
        js = ir_ts.emit(data, typed=False)
        self.assertIn("npmOption(lodash.nth(", js)
        self.assertIn("npmIndex(", js)
        instr = next(i for f in data["functions"] for i in f["code"] if i[0:1] == ["npm"] and i[2] == "npm::lodash::nth")
        instr[-1] = instr[3]
        with self.assertRaisesRegex(ValueError, "npm argument types"):
            ir_ts.emit(data)
        with self.assertRaisesRegex(Unsupported, "Overflow"):
            self.compile("import npm::lodash;\nArray<int> bad(Array<int> xs) where {Npm} = lodash.drop(xs, 2);\nvoid main() {}")
        for expr in ("take([1], true)", 'slice([1], 0, "2")', "head([1], 2)", "nth([1], 1.5)", "drop([1], 1, 2)"):
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                self.compile("import npm::lodash;\nvoid main() {\nprintln(lodash." + expr + ");\n}")

    def test_multiple_npm_packages(self):
        source = """import npm::lodash as ld;
import npm::validator as v;
use v.{trim as clean, isEmail};
bool valid(String s) = isEmail(clean(s));
void main() {
    println(ld.uniq(["cat", "cat"]));
}
"""
        data = self.compile(source)
        js = ir_ts.emit(data, typed=False)
        self.assertEqual(js.count('from "validator"'), 1)
        self.assertEqual(js.count('from "lodash"'), 1)
        self.assertIn("validator.isEmail(", js)
        # Previous Web IR files carry the unqualified Lodash method name.
        op = next(i for f in data["functions"] for i in f["code"] if i[0] == "npm" and i[2].endswith("::uniq"))
        op[2] = "uniq"
        self.assertIn("lodash.uniq(", ir_ts.emit(data))
        for bad in ("npm::validator::uniq", "npm::validator::trim", "npm::unknown::uniq"):
            op[2] = bad
            with self.assertRaisesRegex(ValueError, "npm"):
                ir_ts.emit(data)
        for expr in ("isEmail(5)", "equals(1, 2)", "trim(false)", "uniq([1])"):
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                self.compile("import npm::validator;\nvoid main() {\nprintln(validator." + expr + ");\n}")

    def test_profile_isolation(self):
        import npm_bridge
        from modules import ModuleError
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "bindings.json"
            spec = {"format":"unifer.npm/1", "package":"@example/my-words", "style":"namespace",
                    "methods":{"trim":{"params":["String"],"result":"bool"}}}
            config.write_text(json.dumps(spec), encoding="utf-8")
            registry = npm_bridge.Registry([config])
            source = root / "main.uf"
            source.write_text("""import "npm:@example/my-words" as words;
import npm::validator as v;
bool test(String text) = words.trim(v.trim(text));
void main() {}
""", encoding="utf-8")
            with self.assertRaises(ModuleError):
                Machine.from_file(source)
            vm = Machine.from_file(source, npm=registry)
            vm.run(check_only=True)
            program = scalar_ir.export(vm, web=True)
            with self.assertRaisesRegex(ValueError, "npm operation"):
                ir_ts.emit(program)
            text = ir_ts.emit(program, npm=registry)
            self.assertIn('from "@example/my-words"', text)
            self.assertIn("validator.trim(", text)
            with self.assertRaisesRegex(ValueError, "offline HTML"):
                ir_ts.html(program, npm_root=root, npm=registry)
            with self.assertRaisesRegex(ValueError, "duplicate"):
                npm_bridge.Registry([config, config])
            for key, value in (("package", "../foo"), ("package", "node:fs"), ("package", "lodash"),
                               ("style", "invalid"), ("methods", {"constructor":{}}),
                               ("methods", {"x":{"params":["String"],"result":"any"}})):
                config.write_text(json.dumps({**spec, key:value}), encoding="utf-8")
                with self.subTest(value=value), self.assertRaises(ValueError):
                    npm_bridge.Registry([config])

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_checked_npm_primitives(self):
        data = self.compile("""import npm::validator as v;
bool valid(String s) = v.isEmail(s);
String clean(String s) = v.trim(s);
void main() {}
""")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "node_modules/validator"
            package.mkdir(parents=True)
            (package / "index.js").write_text("exports.isEmail = s => s; exports.trim = s => s.trim();",
                                              encoding="utf-8")
            js = ir_ts.emit(data, typed=False) + """
import assert from 'node:assert/strict';
const p = createProgram();
assert.equal(p.clean("  cat  "), "cat");
assert.throws(() => p.valid("false"), TypeError);
"""
            (root / "demo.mjs").write_text(js, encoding="utf-8")
            subprocess.run(["node", "demo.mjs"], cwd=tmp, check=True, timeout=10)

    def test_npm_rejections(self):
        from modules import ModuleError
        for name in ("other", "../lodash", "lodash/uniq", "lodash@latest"):
            with self.assertRaisesRegex(ModuleError, "unsupported npm"):
                self.compile('import "npm:' + name + '";\nvoid main() {}')
        with self.assertRaisesRegex(ModuleError, "reserved namespace"):
            self.compile("namespace npm::lodash;\nvoid main() {}")
        for expr in ("uniq(1)", "uniq([1.0])", "uniq([1], [2])", 'union([1], ["x"])',
                     "uniq(_)", "unknown([1])", "uniq([[1]])"):
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                self.compile("import npm::lodash;\nvoid main() {\nprintln(lodash." + expr + ");\n}")
        with self.assertRaisesRegex(Unsupported, "exceeds effect bound"):
            self.compile("import npm::lodash;\nArray<int> f() where {} = lodash.uniq([1]);\nvoid main() {}")
        with self.assertRaisesRegex(Unsupported, "not imported"):
            self.compile("void main() {\nprintln(npm::lodash::uniq([1]));\n}")

    def test_npm_ir_validation_and_bundle(self):
        src = "import npm::lodash;\nvoid main() {\nprintln(lodash.uniq([1]));\n}"
        data = self.compile(src)
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "lodash@"):
                ir_ts.html(data, npm_root=Path(tmp))
        for method in ("union", "constructor", "uniq();", None):
            bad = deepcopy(data)
            ins = next(i for f in bad["functions"] for i in f["code"] if i[0] == "npm")
            ins[2] = method
            with self.assertRaisesRegex(ValueError, "npm"):
                ir_ts.emit(bad)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_npm_boundary(self):
        src = """import npm::lodash;
Array<int> source(Array<int> xs) {
    auto reversed = lodash.reverse(xs);
    return xs;
}
Array<int> unique(Array<int> xs) = lodash.uniq(xs);
Option<int> at(Array<int> xs, int n) = lodash.nth(xs, n);
void main() {}
"""
        # Deliberately mutate the argument, retain the returned array and
        # violate the declared return type to exercise both boundary checks.
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "node_modules/lodash"
            pkg.mkdir(parents=True)
            (pkg / "index.js").write_text("""
exports.reverse = xs => xs.reverse();
exports.nth = (xs, n) => n === 0 ? null : xs[n];
exports.uniq = xs => xs.length ? (globalThis.saved = xs) : ["invalid"];
""", encoding="utf-8")
            js = ir_ts.emit(self.compile(src), typed=False) + """
import assert from 'node:assert/strict';
const p = createProgram();
assert.deepEqual(p.source([1n, 2n]), [1n, 2n]);
const result = p.unique([7n]);
globalThis.saved.push(3n);
assert.ok(Object.isFrozen(result));
assert.deepEqual(result, [7n]);
assert.throws(() => p.unique([]), TypeError);
assert.throws(() => p.unique([1]), TypeError);
assert.deepEqual(p.at([1n, 0n], 1n), {tag:"Some", value:0n});
assert.deepEqual(p.at([], 1n), {tag:"None"});
assert.throws(() => p.at([], 0n), TypeError);
assert.throws(() => p.at([], 9007199254740992n), /Overflow/);
assert.throws(() => p.at([], -9007199254740992n), /Overflow/);
assert.deepEqual(p.at([], 9007199254740991n), {tag:"None"});
"""
            (root / "demo.mjs").write_text(js, encoding="utf-8")
            subprocess.run(["node", "demo.mjs"], cwd=root, check=True, timeout=10)


class ScalarBackend(unittest.TestCase):
    def export(self, source, optimize=True):
        vm = Machine(source, optimize=optimize)
        vm.run(check_only=True)
        return json.loads(json.dumps(scalar_ir.export(vm)))

    def test_standalone(self):
        with TemporaryDirectory() as temp:
            script = Path(temp) / "ir_c.py"
            shutil.copy(RUNTIME / "ir_c.py", script)
            source = Path(temp) / "sample.uf"
            source.write_text(SAMPLE, encoding="utf-8")
            output = subprocess.check_output([sys.executable, "-B", str(RUNTIME / "unifer.py"),
                                              "--emit-ir-json", str(source)], cwd=temp)
            source.unlink()
            data = Path(temp) / "demo.json"
            data.write_bytes(output)
            c = subprocess.check_output([sys.executable, "-ISB", str(script), str(data)], cwd=temp)
            self.assertIn(b"mpz_mul", c)
            self.assertNotIn(b"fact(", c)

    def test_unsupported_features_fail_closed(self):
        for source in ("println(1 / 2);", 'println("abc");', "println([3][0]);",
                       "int n = 1 where n > 0;"):
            with self.subTest(source=source), self.assertRaises(Unsupported):
                self.export("void main() {\n" + source + "\n}")

    def test_invalid_ir_rejected(self):
        base = self.export("void main() {\nprintln(3);\n}")
        for bad in [["jump", 0], ["call", None, 9], ["const", 0, '0");'],
                    ["print", 0], ["neg", True, 0], ["copy", 0, -1]]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                data = deepcopy(base)
                data["functions"][0]["code"][0] = bad
                ir_c.emit(data)

    @unittest.skipUnless(shutil.which("cc"), "requires a C99 compiler")
    def test_compile_and_run(self):
        with TemporaryDirectory() as temp:
            exe = str(Path(temp) / "demo")
            def compile_c(text):
                return subprocess.run(["cc", "-std=c99", "-Wall", "-Wextra", "-Werror",
                                       "-x", "c", "-", "-lgmp", "-o", exe],
                                      input=text, text=True, capture_output=True, timeout=30)
            if compile_c("#include <gmp.h>\nint main(void) { return 0; }").returncode:
                self.skipTest("requires GMP development files")
            for opt in (True, False):
                cc = compile_c(ir_c.emit(self.export(SAMPLE, opt)))
                self.assertEqual(cc.returncode, 0, cc.stderr)
                output = subprocess.check_output([exe], text=True, timeout=10)
                self.assertEqual(output, run(SAMPLE, "ast")[1])
            cc = compile_c(ir_c.emit(self.export("void main() {\nprintln(3 // 0);\n}")))
            self.assertEqual(cc.returncode, 0, cc.stderr)
            result = subprocess.run([exe], text=True, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("DivisionByZero", result.stderr)

    def test_web_validation_and_embedding(self):
        data = self.export(SAMPLE)
        data["functions"][0]["name"] = "</script><script>unexpected()"
        page = ir_ts.html(data, "</script><img>")
        self.assertEqual(page.lower().count("</script>"), 1)
        self.assertNotIn("<img>", page)
        data["functions"][1]["name"] = data["functions"][0]["name"]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            ir_ts.emit(data)
        data["functions"][0]["code"][0] = ["jump", 0]
        with self.assertRaisesRegex(ValueError, "branch target"):
            ir_ts.emit(data, typed=False)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_javascript(self):
        for opt in (False, True):
            data = self.export(SAMPLE, opt)
            data["functions"][0]["name"] = "__proto__"
            script = ir_ts.emit(data, typed=False) + """
import assert from 'node:assert/strict';
const p = createProgram();
assert.equal(p.__proto__(5n), 120n);
assert.equal(p.fits(0n), true);
assert.equal(p.div(-9007199254740993n, 2n), -4503599627370497n);
assert.throws(() => p.div(1n, 0n), /DivisionByZero/);
assert.throws(() => p.fits(1), TypeError);
assert.throws(() => p.div(true, 2n), TypeError);
assert.throws(() => p.fits(), TypeError);
assert.throws(() => p.__proto__(600n), /CallDepthExceeded/);
run();
"""
            out = subprocess.check_output(["node", "--input-type=module"], input=script,
                                          text=True, timeout=15)
            self.assertEqual(out, run(SAMPLE, "ast")[1])

    @unittest.skipUnless(shutil.which("tsc") and shutil.which("node"), "requires tsc and Node.js")
    def test_typescript(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / "sample.mts"
            source.write_text(ir_ts.emit(self.export(SAMPLE)) + """
const x: bigint = createProgram().fact(5n);
const ok: boolean = createProgram().fits(x);
if (ok || x !== 120n) throw new Error("unexpected value");
run();
""", encoding="utf-8")
            subprocess.run(["tsc", "--strict", "--target", "ES2020", "--module", "ES2020",
                            source.name], cwd=temp, check=True, timeout=45)
            output = subprocess.check_output(["node", "sample.mjs"], cwd=temp, text=True, timeout=10)
            self.assertEqual(output, run(SAMPLE, "ast")[1])

    def web(self, source, optimize=True):
        vm = Machine(source, optimize=optimize)
        vm.run(check_only=True)
        return json.loads(json.dumps(scalar_ir.export(vm, web=True)))

    @unittest.skipUnless(shutil.which("node") and shutil.which("tsc"), "requires tsc and Node.js")
    def test_standard_web(self):
        sample = (EXAMPLES / "web_inputs.uf").read_text(encoding="utf-8")
        reference = run(sample, "ast")[1]
        self.assertEqual(reference.splitlines(), ["90", "0", "Some(7)", "[6, 9, 12]",
                         "([1, 2], ['a', 'b'])", "[[1, 2], [3, 4], [5]]", "true", "true",
                         "Some(3)", "6", "12", "3628800"])
        with TemporaryDirectory() as temp:
            for typed in (False, True):
                file = Path(temp) / ("inputs.mts" if typed else "inputs.mjs")
                file.write_text(ir_ts.emit(self.web(sample, typed), typed=typed) + """
const p = createProgram();
if (p.score("  +99 ") !== 198n || p.score("101") !== 0n) throw Error("score");
if (p.firstNumber([]).tag !== "None") throw Error("missing");
run();
""", encoding="utf-8")
                if typed:
                    subprocess.run(["tsc", "--strict", "--target", "ES2020", "--module", "ES2020",
                                    file.name], cwd=temp, check=True, timeout=45)
                out = subprocess.check_output(["node", "inputs.mjs"], cwd=temp, text=True, timeout=15)
                self.assertEqual(out, reference)

    def test_standard_web_ir_validation(self):
        sample = (EXAMPLES / "web_inputs.uf").read_text(encoding="utf-8")
        for op in ("gcd", "option.map", "array.zip", "array.windowed", "array.last"):
            program = self.web(sample)
            ins = next(i for f in program["functions"] for i in f["code"] if i[0] == op)
            ins.pop()
            with self.subTest(op=op), self.assertRaises(ValueError):
                ir_ts.emit(program)

    def test_sequence_queries(self):
        vm, out = run(QUERIES, "ast")
        self.assertEqual(out.splitlines(), [
            "[1, 2, 2, 3, 4]", "[4, 3, 2, 2, 1]", "[4, 2, 2, 1, 3]",
            "[1, 3, 4, 2, 2]", "[4, 1, 3, 2]", "[4, 1]", "[4, 1, 3, 2, 2]",
            "Map{4: 1, 1: 1, 3: 1, 2: 2}", "Map{0: 3, 1: 2}",
            "Map{1: [4, 1], 0: [3], 2: [2, 2]}", "[5, 3, 4]", "[]",
            "12", "48", "34", "Some(1)", "Some(4)", "0", "1", "None", "None",
            "[[1], [2]]", "true", "[9, 7, 5, 3, 1]", "true", "false", "true",
            "500000000000500000000000", "1000000000000000000000000", "0", "25",
        ])
        self.assertFalse(vm.effects["odds"])
        self.assertEqual(set(vm.effects["stride"]), {"DomainError", "Overflow"})
        for opt in (False, True):
            other, actual = run(QUERIES, optimize=opt)
            self.assertEqual((actual, other.effects), (out, vm.effects))

    def test_sequence_keys_and_numeric_identity(self):
        src = """int key(int i) {
            println(i);
            return i % 2;
        }
        void main() {
            println([3, 1, 2].sortedBy(key));
            Array<rat> xs = [];
            println(xs.sum() === 0r);
            println(xs.product() === 1r);
            println(xs.sumOf(x => x) === 0r);
            println([0.1r, 0.2r].sum() === 0.3r);
            println([1.0f32, 2.0f32].sum() === 3.0f32);
            println(["😀", "猫", "a"].sorted());
            println([(1, "a"), (1, "a")].unique().length());
        }"""
        for engine in ("ast", "ir"):
            vm, out = run(src, engine)
            self.assertEqual(out.splitlines(), ["3", "1", "2", "[2, 3, 1]"] +
                             ["true"] * 5 + ["['a', '猫', '😀']", "1"])
            self.assertIn("Overflow", vm.effects["main"])
            self.assertIn("Console", vm.effects["main"])
        with self.assertRaises(Unsupported):
            run(src.replace("void main() {", "Array<int> bad() where {} = [1].sortedBy(key);\nvoid main() {"))

    def test_sequence_errors(self):
        for expr in ("[true].sum()", "[true].sorted()", "[1].sumOf(i => true)",
                     "[1].sortedBy(i => false)", "(1..3).step(true)", "(1..3).contains(false)",
                     "[1].groupBy(i => 1, 2)", "[1].unique(2)"):
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                run("void main() {\n    println(" + expr + ");\n}")
        for expr, error in (("(1..3).step(0)", "DomainError"), ("(1..3).step(-1)", "DomainError"),
                            ("(0..4294967295).toArray()", "Overflow")):
            for engine in ("ast", "ir"):
                with self.subTest(expr=expr), self.assertRaisesRegex(Fault, error):
                    run("void main() {\n    println(" + expr + ");\n}", engine)

    def test_query_web_validation(self):
        for op in ("array.sum", "range.step", "countBy", "groupBy", "sortedBy"):
            program = self.web(QUERIES)
            ins = next(i for f in program["functions"] for i in f["code"] if i[0] == op)
            ins.pop()
            with self.subTest(op=op), self.assertRaises(ValueError):
                ir_ts.emit(program)

    @unittest.skipUnless(shutil.which("node") and shutil.which("tsc"), "requires tsc and Node.js")
    def test_query_web_execution(self):
        checks = """
const p = createProgram();
if (p.total(p.odds(10n)) !== 25n) throw Error("range");
if (p.groups([3n, 1n, 6n]).get(0n)?.[1] !== 6n) throw Error("groups");
for (const n of [0n, -2n]) {
  try { p.stride(n); throw Error("step"); }
  catch (e) { if (String(e) !== "Error: DomainError") throw e; }
}
try { p.total({start:1n, stop:2n, step:0n}); throw Error("validation"); }
catch (e) { if (!(e instanceof TypeError)) throw e; }
run();
"""
        with TemporaryDirectory() as temp:
            for typed in (False, True):
                source = Path(temp) / ("queries.mts" if typed else "queries.mjs")
                source.write_text(ir_ts.emit(self.web(QUERIES, typed), typed=typed) + checks, encoding="utf-8")
                if typed:
                    subprocess.run(["tsc", "--strict", "--target", "ES2020", "--module", "ES2020",
                                    source.name], cwd=temp, check=True, timeout=45)
                out = subprocess.check_output(["node", "queries.mjs"], cwd=temp, text=True, timeout=15)
                self.assertEqual(out, run(QUERIES, "ast")[1])

    def test_array_methods(self):
        vm, expected = run(ARRAY_METHODS, "ast")
        self.assertEqual(expected.splitlines(), [
            "[9, 2, 9]", "[1, 2, 1]", "true", "true", "false", "3", "3",
            "[0, 1, 2]", "0", "-1", "[1, 2, 1, 0]", "[2, 1]", "[]",
            "[1, 2, 1]", "[1, 2, 1]", "true", "1", "[1, 2, 1]", "[1, 2, 7]",
        ])
        self.assertEqual(set(vm.effects["change"]), {"IndexOutOfBounds"})
        self.assertFalse(vm.effects["select"])
        for opt in (False, True):
            self.assertEqual(run(ARRAY_METHODS, optimize=opt)[1], expected)

    def test_array_method_contracts(self):
        for expr in ("contains(true)", "updated(false, 1)", "updatedAll([true], 1)",
                     "updatedAll([1], false)", "append(false)", "concat([false])",
                     "take(true)", "slice(1)", "length(1)", "join(1)"):
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                run("void main() {\n    println([1, 2]." + expr + ");\n}")
        for expr in ("updated(2, 0)", "updated(-3, 0)", "updatedAll([0, 2], 0)"):
            for engine in ("ast", "ir"):
                with self.subTest(expr=expr, engine=engine), self.assertRaisesRegex(Fault, "IndexOutOfBounds"):
                    run("void main() {\n    println([1, 2]." + expr + ");\n}", engine)
        _, out = run("""void main() {
            Array<int, 3> a = [1].append(2).prepend(0);
            Array<int, 4> b = a.concat([3]).reversed().indices();
            Array<int, 4> c = b.updatedAll([-4, 3], 7);
            println(c);
        }""")
        self.assertEqual(out, "[7, 1, 2, 7]\n")

    def test_array_web_validation(self):
        data = self.web(ARRAY_METHODS)
        ins = next(i for f in data["functions"] for i in f["code"] if i[0] == "array.updatedAll")
        ins[3] = ins[4]
        with self.assertRaisesRegex(ValueError, "array method arguments"):
            ir_ts.emit(data)

    @unittest.skipUnless(shutil.which("node") and shutil.which("tsc"), "requires tsc and Node.js")
    def test_array_web_execution(self):
        expected = run(ARRAY_METHODS, "ast")[1]
        checks = """
const p = createProgram();
const a = Object.freeze([4n, 5n]);
if (p.change(a, [-2n])[0] !== 9n || a[0] !== 4n) throw Error("update");
for (const i of [-3n, 2n, 1n << 80n]) {
  try { p.change(a, [0n, i]); throw Error("missing bounds check"); }
  catch (e) { if (String(e) !== "Error: IndexOutOfBounds") throw e; }
}
run();
"""
        with TemporaryDirectory() as temp:
            for typed in (False, True):
                source = Path(temp) / ("arrays.mts" if typed else "arrays.mjs")
                source.write_text(ir_ts.emit(self.web(ARRAY_METHODS, typed), typed=typed) + checks,
                                  encoding="utf-8")
                if typed:
                    subprocess.run(["tsc", "--strict", "--target", "ES2020", "--module", "ES2020",
                                    source.name], cwd=temp, check=True, timeout=45)
                out = subprocess.check_output(["node", "arrays.mjs"], cwd=temp, text=True, timeout=15)
                self.assertEqual(out, expected)

    def test_web_ir_validation(self):
        data = self.web(WEB_SAMPLE)
        with self.assertRaisesRegex(ValueError, "format"):
            ir_c.emit(data)
        for op, field, value in (("text", 2, 1), ("array", 2, "bad"), ("filter", 2, -1),
                                 ("scan", 2, 0), ("index", 3, -1), ("map", 3, False)):
            corrupt = deepcopy(data)
            ins = next(i for f in corrupt["functions"] for i in f["code"] if i[0] == op)
            ins[field] = value
            with self.subTest(op=op), self.assertRaises(ValueError):
                ir_ts.emit(corrupt)
        data["public"] = data["entry"]
        with self.assertRaisesRegex(ValueError, "public"):
            ir_ts.emit(data)

    def test_web_ir_limits(self):
        for expr in ("[[[1]]]", "[1.2]", "new Set<real>([1.0])", "new Set<Array<int>>([[1, 2]])"):
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                self.web("void main() {\nprintln(" + expr + ");\n}")

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_web_values(self):
        for opt in (True, False):
            program = self.web(WEB_SAMPLE, opt)
            js = ir_ts.emit(program, typed=False) + """
import assert from 'node:assert/strict';
const p = createProgram();
assert.ok(!Object.keys(p).some(x => x.startsWith('@')));
assert.throws(() => p.running([3]), TypeError);
assert.throws(() => p.flags([1n]), TypeError);
assert.throws(() => p.flags(Array(2)), TypeError);
assert.throws(() => p.last(''), /IndexOutOfBounds/);
assert.throws(() => p.part('🐾', 0n, 2n), /IndexOutOfBounds/);
assert.throws(() => p.render('{9}'), /FormatError/);
const a = [true, false];
const result = p.flags(a);
assert.deepEqual(result, [false, true]);
assert.ok(Object.isFrozen(result));
assert.deepEqual(a, [true, false]);
assert.deepEqual(p.tags(['猫', 'a'], '#'), ['#猫', '#a']);
assert.equal(p.last('a🐾'), '🐾');
assert.equal(p.part('🐾a', 1n, 2n), 'a');
assert.equal(p.words('Hi   WORLD').join(' '), 'hi world');
run();
"""
            out = subprocess.check_output(["node", "--input-type=module"], input=js,
                                          text=True, encoding="utf-8", timeout=15)
            self.assertEqual(out, run(WEB_SAMPLE, "ast")[1])

    @unittest.skipUnless(shutil.which("node") and shutil.which("tsc"), "requires tsc and Node.js")
    def test_web_cli(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / "example.uf"
            source.write_text(WEB_SAMPLE, encoding="utf-8")
            def cli(flag):
                return subprocess.check_output([sys.executable, "-B", str(RUNTIME / "unifer.py"),
                                                flag, str(source)], cwd=temp, encoding="utf-8")
            ir = json.loads(cli("--emit-web-ir-json"))
            self.assertEqual(ir_ts.emit(ir, typed=False) + "\n", cli("--emit-js"))
            self.assertEqual(cli("--emit-html").count("</script>"), 1)
            ts = cli("--emit-ts") + """
const names: readonly string[] = createProgram().tags(["hello"], "@");
// @ts-expect-error Array<int> accepts bigint elements only.
if (false) createProgram().running([1]);
run();
"""
            source.with_suffix(".mts").write_text(ts, encoding="utf-8")
            subprocess.run(["tsc", "--strict", "--target", "ES2020", "--module", "ES2020",
                            "example.mts"], cwd=temp, check=True, timeout=45)
            out = subprocess.check_output(["node", "example.mjs"], cwd=temp, encoding="utf-8", timeout=15)
            self.assertEqual(out, run(WEB_SAMPLE, "ast")[1])


    def test_web_collection_ir_validation(self):
        program = self.web(COLLECTION_SAMPLE)
        with self.assertRaisesRegex(ValueError, "format"):
            ir_c.emit(program)
        for op, pos, value in (("field", 3, -1), ("newMap", 2, "Map<int, int>"),
                               ("get", 3, -1), ("unwrap", 2, False), ("tuple", 2, 9999),
                               ("partition", 2, 0)):
            data = deepcopy(program)
            ins = next(i for f in data["functions"] for i in f["code"] if i[0] == op)
            ins[pos] = value
            with self.subTest(op=op), self.assertRaises(ValueError):
                ir_ts.emit(data)
        program["functions"][0]["types"][0] = "Map<int, nope>"
        with self.assertRaisesRegex(ValueError, "types"):
            ir_ts.emit(program)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_web_collections(self):
        expected = run(COLLECTION_SAMPLE, "ast")[1]
        for opt in (False, True):
            js = ir_ts.emit(self.web(COLLECTION_SAMPLE, opt), typed=False) + """
import assert from 'node:assert/strict';
const p = createProgram();
const m = new Map([['__proto__', 9007199254740993n]]);
const n = p.bump(m, '__proto__');
assert.equal(n.get('__proto__'), 9007199254740994n);
assert.equal(m.get('__proto__'), 9007199254740993n);
const s = new Set(['a','b']);
assert.deepEqual([...p.exclude(s,'a')], ['b']);
assert.equal(s.size, 2);
assert.throws(() => p.bump(new Map([['x', 1]]), 'x'), TypeError);
assert.throws(() => p.exclude(new Set([2n]), 'x'), TypeError);
assert.throws(() => p.pick({tag:'Some', value:false}), TypeError);
assert.throws(() => p.pick(null), TypeError);
assert.throws(() => p.label([1n]), TypeError);
assert.throws(() => p.guarded({tag:'None'}), /DivisionByZero/);
assert.equal(p.guarded({tag:'Some', value:0n}), 0n);
assert.equal(p.label([9n, "foo"]), "foo=9");
assert.deepEqual(p.choose(-1n), {tag:"None"});
assert.deepEqual(p.choose(0n), {tag:"Some", value:0n});
run();
"""
            out = subprocess.check_output(["node", "--input-type=module"], input=js,
                                          encoding="utf-8", timeout=15)
            self.assertEqual(out, expected)

    @unittest.skipUnless(shutil.which("node") and shutil.which("tsc"), "requires tsc and Node.js")
    def test_web_collection_types(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / "collections.mts"
            source.write_text(ir_ts.emit(self.web(COLLECTION_SAMPLE)) + """
const p = createProgram();
const m: ReadonlyMap<string, bigint> = p.bump(new Map(), "key");
const s: ReadonlySet<string> = p.exclude(new Set(["a"]), "a");
const t: readonly [bigint, string] = p.pair(5n, "red");
const selected = p.choose(0n);
if (selected.tag === "Some" && selected.value !== 0n) throw new Error("bad option");
// @ts-expect-error tuple fields are positional
if (false) p.label(["abc", 0n]);
// @ts-expect-error Map values must be bigint
if (false) p.bump(new Map([["a", 1]]), "a");
run();
""", encoding="utf-8")
            subprocess.run(["tsc", "--strict", "--target", "ES2020", "--module", "ES2020",
                            source.name], cwd=temp, check=True, timeout=45)
            actual = subprocess.check_output(["node", "collections.mjs"], cwd=temp, encoding="utf-8", timeout=15)
            self.assertEqual(actual, run(COLLECTION_SAMPLE, "ast")[1])


    def test_web_specializations(self):
        data = self.web(BOXES)
        classes = data["classes"]
        self.assertEqual(classes["@Box<int>"]["slots"], ["int"])
        self.assertEqual(classes["@Box<String>"]["bases"], ["@Readable<String>"])
        self.assertEqual(classes["@Box<Array<int>>"]["slots"], ["Array<int>"])
        public = [fn["name"] for fn in data["functions"][:data["public"]]]
        self.assertNotIn("wrap", public)
        self.assertEqual(public[data["entry"]], "main")
        bad = deepcopy(data)
        bad["classes"]["@Box<String>"]["bases"] = ["@Readable<int>"]
        with self.assertRaisesRegex(ValueError, "dispatch coverage"):
            ir_ts.emit(bad)
        bad = deepcopy(data)
        bad["classes"]["@Box<int"] = bad["classes"].pop("@Box<int>")
        with self.assertRaisesRegex(ValueError, "class name"):
            ir_ts.emit(bad)
        with self.assertRaises(Unsupported):
            self.web("T id<T>(T x) = x;\nvoid main() {\nprintln(id([0.5]));\n}")
        small = self.web("T id<T>(T x) = x;\nvoid main() {\nprintln(id(1));\nprintln(id<int>(2));\n}")
        self.assertEqual(len(small["functions"]), 2)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_web_generic_dispatch(self):
        examples = (BOXES, GENERIC_BASE, GENERIC_PAIR, GENERIC_CALLBACK,
                    (EXAMPLES / "generics.uf").read_text(encoding="utf-8"))
        for source in examples:
            for opt in (False, True):
                js = ir_ts.emit(self.web(source, opt), typed=False) + "\nrun();"
                out = subprocess.check_output(["node", "--input-type=module"], input=js,
                                              encoding="utf-8", timeout=15)
                self.assertEqual(out, run(source, "ast")[1])

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_web_generic_boundary(self):
        js = ir_ts.emit(self.web(BOXES), typed=False) + """
import assert from 'node:assert/strict';
const p = createProgram(), n = p.intBox(42n), s = p.textBox("42");
assert.equal(p.readInt(n), 42n);
assert.equal(p.readLabel(s), "42");
assert.throws(() => p.readInt(s), TypeError);
assert.throws(() => p.readLabel(n), TypeError);
assert.equal(p.badge(42n, "猫"), "猫 42");
assert.equal(p.upgrade(7n, -2n), "7 → 5");
assert.equal(p.upgrade(7n, 5n), "7 → 12");
assert.equal(p.finalScore([7n, 5n]), 5n);
assert.throws(() => p.finalScore([]));
assert.equal(p.wrap, undefined);
"""
        subprocess.run(["node", "--input-type=module"], input=js, encoding="utf-8", check=True, timeout=10)

    @unittest.skipUnless(shutil.which("node") and shutil.which("tsc"), "requires tsc and Node.js")
    def test_web_generic_types(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / "boxes.mts"
            source.write_text(ir_ts.emit(self.web(BOXES)) + """
const p = createProgram();
const n: bigint = p.readInt(p.intBox(5n));
const s: string = p.readLabel(p.textBox("5"));
if (n !== 5n || s !== "5") throw Error();
// @ts-expect-error specialization is part of the nominal identity
if (false) p.readInt(p.textBox("5"));
// @ts-expect-error private specializations are not exported
if (false) p.wrap(5n);
run();
""", encoding="utf-8")
            subprocess.run(["tsc", "--strict", "--target", "ES2020", "--module", "ES2020",
                            source.name], cwd=temp, check=True, timeout=45)
            out = subprocess.check_output(["node", "boxes.mjs"], cwd=temp, encoding="utf-8", timeout=15)
            self.assertEqual(out, run(BOXES, "ast")[1])

    def test_web_class_ir(self):
        data = self.web(KNIGHT)
        self.assertEqual(data["classes"]["@Fighter"]["bases"], ["@Named"])
        with self.assertRaisesRegex(ValueError, "format"):
            ir_c.emit(data)
        for name, fault in (("instance", "initial fields"), ("slot", "field index"),
                            ("dispatch", "dispatch coverage"), ("guard", "condition"),
                            ("replaceFields", "field update")):
            copy = deepcopy(data)
            ins = next(i for f in copy["functions"] for i in f["code"] if i[0] == name)
            if name == "instance":
                ins.pop()
            elif name == "dispatch":
                ins[4].popitem()
            elif name == "replaceFields":
                ins[3][0] = 999
            else:
                ins[3] = -1
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, fault):
                ir_ts.emit(copy)
        data["classes"]["@Knight"]["slots"][0] = "bool"
        with self.assertRaisesRegex(ValueError, "inherited layout"):
            ir_ts.emit(data)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_web_class_dispatch(self):
        for sample in ("web_knight.uf", "construction.uf", "dispatch.uf"):
            source = (EXAMPLES / sample).read_text(encoding="utf-8")
            for opt in (False, True):
                program = self.web(source, opt)
                js = ir_ts.emit(program, typed=False) + "\nrun();"
                out = subprocess.check_output(["node", "--input-type=module"], input=js,
                                              encoding="utf-8", timeout=15)
                self.assertEqual(out, run(source, "ast")[1])

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_web_class_guards_and_identity(self):
        js = ir_ts.emit(self.web(SCORE), typed=False) + """
import assert from 'node:assert/strict';
const p = createProgram(), s = p.make(12n);
assert.ok(Object.isFrozen(s));
assert.deepEqual(Object.keys(s), []);
assert.equal(p.byName(s, 5n), 17n);
assert.equal(p.get(s), 12n);
assert.equal(p.chain(2n), 8n);
assert.equal(p.equalScores(12n), true);
assert.equal(formatValue(s), "<Score>");
assert.throws(() => p.get(p.other()), TypeError);
assert.throws(() => p.get({n:12n}), TypeError);
assert.throws(() => p.unsafe(10n), /InvariantViolation/);
assert.throws(() => p.post(5n), /PostconditionViolation/);
"""
        subprocess.run(["node", "--input-type=module"], input=js, encoding="utf-8", check=True, timeout=10)

    @unittest.skipUnless(shutil.which("node") and shutil.which("tsc"), "requires tsc and Node.js")
    def test_web_class_types(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / "knight.mts"
            source.write_text(ir_ts.emit(self.web(KNIGHT)) + """
const p = createProgram();
const knight = p.knight(100n);
if (p.title(knight) !== "[Knight]" || p.remaining(knight, 12n) !== 92n) throw Error();
if (p.remaining(p.scout(100n), 12n) !== 88n) throw Error();
// @ts-expect-error class instances cannot be fabricated from field records
if (false) p.title({nick:"Knight", hp:100n, armor:4n});
// @ts-expect-error fields are not exposed by the module
if (false) console.log(knight.hp);
run();
""", encoding="utf-8")
            subprocess.run(["tsc", "--strict", "--target", "ES2020", "--module", "ES2020",
                            source.name], cwd=temp, check=True, timeout=45)
            out = subprocess.check_output(["node", "knight.mjs"], cwd=temp, encoding="utf-8", timeout=15)
            self.assertEqual(out, run(KNIGHT, "ast")[1])


EXAMPLES = ROOT / "extension" if (ROOT / "extension").exists() else ROOT / "examples"
BOXES = (EXAMPLES / "web_boxes.uf").read_text(encoding="utf-8")
GENERIC_CALLBACK = """U apply<T,U>((T) -> U f, T x) where {effectOf(f)} = f(x);
T identity<T>(T x) = x;
String via(String s) = apply(identity, s);
void main() {
    println(apply(identity, 5));
    println(via("hello"));
    println([4, 5].map(identity));
    println(apply<String, String>(identity, "word"));
}
"""
QUERIES = """Range odds(int n) = (1..n).step(2);
Array<int> stride(int n) = (1..10).step(n).toArray();
int total(Range r) = r.sum();
Map<int, Array<int>> groups(Array<int> a) = a.groupBy(x => x % 3);
void main() {
    auto a = [4, 1, 3, 2, 2];
    println(a.sorted());
    println(a.sortedDescending());
    println(a.sortedBy(x => x % 2));
    println(a.sortedByDescending(x => x % 2));
    println(a.unique());
    println(a.uniqueBy(x => x % 2));
    println(a);
    println(a.frequencies());
    println(a.countBy(x => x % 2));
    println(groups(a));
    println(groups(a).values().map(xs => xs.sum()));
    println(groups(a).get(5).orElse([]));
    println(a.sum());
    println(a.product());
    println(a.sumOf(x => x * x));
    println(a.minOrNone());
    println(a.maxOrNone());
    Array<int> empty = [];
    println(empty.sum());
    println(empty.product());
    println(empty.minOrNone());
    println(empty.maxOrNone());
    println([[1], [2], [1]].unique());
    println([1] in [[1], [2]]);
    println(odds(10).reversed().toArray());
    println(3 in odds(10));
    println(odds(10).contains(4));
    println((5..4).isEmpty());
    println((1..1000000000000).sum());
    println((1..1000000000000000000000000).length());
    println((5..1).size());
    println(total(odds(10)));
}"""


ARRAY_METHODS = """Array<int> change(Array<int> xs, Array<int> positions) =
    xs.updatedAll(positions, 9);
Array<int> select(bool keep, Array<int> xs) = keep ? (xs.isEmpty() ? [] : xs) : [];
void main() {
    auto a = [1, 2, 1];
    println(change(a, [-1, 0, 0]));
    println(a);
    println(select(false, a).isEmpty());
    println(a.contains(2));
    println(a.contains(0));
    println(a.size());
    println(a.length());
    println(a.indices());
    println(a.indexOf(1));
    println(a.indexOf(9));
    println(a.prepend(0).append(3).concat([4]).take(4).reversed());
    println(a.slice(-2, 99));
    println(a.take(-1));
    println(a.drop(-1));
    println(a.drop(0).take(99));
    println([(1, "x")].contains((1, "x")));
    println([(1, "x"), (2, "y")].indexOf((2, "y")));
    println(a.updatedAll([], 7));
    println(a.updated(-1, 7));
}"""


GENERIC_PAIR = """class Pair<A, B>(private A first, private B second) {
    public Pair<B, A> swap() = new Pair<B, A>(second, first);
    public A left() = first;
    public B right() = second;
}
class Box<T>(private T value) {
    public T get() = value;
}
T id<T>(T x) = x;
T again<T>(T x, int n) = n == 0 ? x : again(x, n - 1);
void main() {
    auto x = new Pair<int, String>(-5, "cat");
    auto y = x.swap();
    println(y.left());
    println(x);
    println(again(y.right(), 4));
    auto nest = new Box<Box<int>>(new Box<int>(7));
    println(nest.get().get());
    println(id(x).left());
}
"""
GENERIC_BASE = """interface View<V> {
    V get();
    V copy() = get();
}
abstract class Base<S>(protected S val) implements View<S> {
    public override S get() = val;
}
class Holder<T>(T x) extends Base<T>(x) {
    public U echo<U>(U x) = x;
}
int readInt(View<int> x) = x.copy();
String readLabel(View<String> x) = x.copy();
Holder<T> make<T>(T x) = new Holder<T>(x);
T nested<T>(T x) = make(x).get();
void main() {
    println(readInt(make(17)));
    println(readLabel(make("ok")));
    println(nested(3));
    println(make(1).echo("yes"));
}
"""
KNIGHT = (EXAMPLES / "web_knight.uf").read_text(encoding="utf-8")

WEB_SAMPLE = r"""
String last(String s) = s[-1];
String part(String s, int a, int b) = s.substring(a, b);
String render(String template) = String.format(template, 3);
Array<String> tags(Array<String> names, String prefix) = names.map(x => $"{prefix}{x}");
Array<String> words(String input) =
    input.lines().flatMap(x => x.lower().split(" ")).filter(w => !w.isEmpty());
int inc(int i) = i + 1;
int diff(int a, int b) = a - b;
Array<int> running(Array<int> xs) = xs.scan(0, diff);
Array<bool> flags(Array<bool> xs) = xs.map(x => !x);
String wrap(String a, String b) = a + b;
String sample(String a) = String.format("{{{0}}} {1}", a, a.length());
void main() {
    auto s = "  猫🐾太郎\nHello\t A ";
    println(s.lower().upper().trim().split(" "));
    println(s.substring(2, 4));
    println(s[-2]);
    println(s.lines());
    println(s.indexOf("太"));
    println(s.chars().join("|"));
    println(s.contains("猫") && s.startsWith(" ") && s.endsWith(" "));
    println("太" in s);
    println("🐾" > "Ａ");
    println(sample(s));
    println(tags(words("Hi   HELLO 猫"), "#"));
    println("</script>");
    println(wrap("a", "b"));
    println(s.replace("", "*"));
    Array<int> none = [];
    auto xs = [1, ...none, 2, 3];
    println(xs[-2]);
    println(xs == [1, 2, 3]);
    println(xs !== [1, 2, 3]);
    println(1 in xs);
    println(xs.map(inc));
    println(xs.filter(x => xs.any(y => x < y)));
    println(xs.mapIndexed((i,x) => i + x));
    println(xs.filter(x => x < 2));
    println(xs.flatMap(x => [x, x]));
    println(xs.count(x => x > 0));
    println(xs.takeWhile(x => x < 3));
    println(xs.dropWhile(x => x < 3));
    println(xs.all(x => x > 0));
    println(xs.any(x => x == 2));
    println(xs.fold(0, diff));
    println(running(xs));
    println(flags([true, false]));
}
"""

COLLECTION_SAMPLE = r"""
Option<int> choose(int n) = n < 0 ? None : Some(n);
int pick(Option<int> n) = match (n) {
    Some(x) => x + 1,
    None => -1
};
int guarded(Option<int> n) = match (n) {
    None => 1 // 0,
    Some(x) => x
};
Map<String, int> bump(Map<String, int> m, String k) =
    m.put(k, m.get(k).orElse(0) + 1);
Set<String> exclude(Set<String> s, String k) = s.remove(k);
(int count, String name) pair(int n, String s) = (n, s);
String label((int count, String name) p) = $"{p.name}={p.count}";
void main() {
    auto m = new Map([("x", 1), ("y", 2), ("x", 5)]);
    auto n = bump(m, "x");
    println(m);
    println(n);
    println(n.remove("x").put("x", 6).entries());
    println(n.keys());
    println(n.values());
    println(n.contains("x") && "y" in n);
    println(n.size());
    println(n.isEmpty());
    println(m == new Map([("y", 2), ("x", 5)]));
    println(m !== n);
    auto a = new Set(["b", "a", "b"]);
    auto b = new Set(["c", "b"]);
    println(a.union(b));
    println(a.intersection(b));
    println(a.difference(b));
    println(a.remove("b").add("b").toArray());
    println(a.contains("b") && "a" in a);
    println(a.size());
    println(a.isEmpty());
    println(a == new Set(["a", "b"]));
    println(m.get("q") == None);
    println(m.get("x") == Some(5));
    println(pick(None));
    println(pick(choose(0)));
    println(choose(-1).orElse(50));
    println(guarded(Some(2)));
    println([2, 3].find(x => x > 2));
    println([2, 3].find(x => x < 0));
    auto (yes, no) = [1, 2, -2].partition(x => x > 0);
    println((yes, no));
    auto p = pair(5, "red");
    auto (_, name) = p;
    println(name);
    println(p[-1]);
    println(label(p));
    println((1, "x") == (1, "x"));
    println(m.entries().map(kv => kv[1]));
    println(["a", "b"].mapIndexed((i, x) => (i, x)));
}
"""

SCORE = r"""
class Score(private int n = 1) {
    where n >= 0;
    public Self add(int x = 1) = this.with(n: n + x);
    public int value() = n;
}

class Other(public int n) {}

Score make(int n) = new Score(n);
Other other() = new Other(1);
int get(Score s) = s.value();
int byName(Score s, int x) = add(s, x).value();
int increase(int n) = new Score(n).add().value();
int unsafe(int n) = new Score(n).add(-100).value();
int chain(int n) = new Score(n).add(x: 5).add().value();
bool equalScores(int n) = make(n) == make(n);
int post(int n) where return > n = n;
void main() {
    println(increase(5));
    println(byName(make(10), 11));
}
"""
