"""Integration tests for file loading, visibility and higher-order array queries."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime"
sys.path.insert(0, str(RUNTIME if RUNTIME.exists() else ROOT))
from unifer import Machine, Unsupported, StaticError
from modules import ModuleError


class Modules(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def load(self, entry, **files):
        for name, src in files.items():
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(src, encoding="utf-8")
        main = self.root / "main.uf"
        main.write_text(entry, encoding="utf-8")
        return Machine.from_file(main)

    def output(self, body, header="", **files):
        vm = self.load(header + "\nvoid main() {\n" + body + "\n}", **files)
        with redirect_stdout(StringIO()) as out:
            vm.run()
        return out.getvalue().splitlines()

    def test_diamond(self):
        vm = self.load('; header\nimport "a.uf";\nimport "b.uf";', **{
            "a.uf": 'import "c.uf";\nint a() = c();',
            "b.uf": 'import "c.uf";\nint b() = c();',
            "c.uf": 'internal int c() = 42;'})
        vm.run(check_only=True)
        self.assertEqual(len(vm.project.paths), 4)
        self.assertEqual(vm.project.origin(vm.source.index("int b")), (self.root / "b.uf", 15))

    def test_bad_paths(self):
        for name in ["missing.uf", "../x.uf", "/x.uf", "a.py", "a\\b.uf"]:
            with self.subTest(name=name), self.assertRaises(ModuleError):
                self.load(f'import "{name}";')

    def test_cycle(self):
        with self.assertRaisesRegex(ModuleError, "cyclic"):
            self.load('import "a.uf";', **{"a.uf": 'import "main.uf";'})

    def test_scope(self):
        for scope, path, valid in [("private","a.uf",False), ("package","a.uf",True),
                                   ("package","lib/a.uf",False), ("internal","lib/a.uf",True),
                                   ("public","lib/a.uf",True)]:
            with self.subTest(scope=scope, path=path):
                def invoke():
                    return self.output("println(f());", f'import "{path}";',
                                       **{path: f"{scope} int f() = 5;"})
                if valid:
                    self.assertEqual(invoke(), ["5"])
                else:
                    with self.assertRaisesRegex(Unsupported, "accessible"):
                        invoke()

    def test_conflicts(self):
        for src in ["int f() = 2;", "void main() {\n}"]:
            with self.assertRaises(Unsupported):
                self.load('import "lib.uf";\nint f() = 1;', **{"lib.uf":src}).run(True)

    def test_effects(self):
        vm = self.load('import "lib.uf";\nvoid quiet() where {} = noisy();',
                       **{"lib.uf":'void noisy() {\n println(1);\n}'})
        with self.assertRaises((StaticError, Unsupported)):
            vm.run(True)

    def test_short_circuit(self):
        header = "bool first(int x) {\n println(x);\n return x == 1;\n}"
        self.assertEqual(self.output("""println([1,2].any(first));
println([2,1].all(first));
auto found = [1,2].find(first);""", header), ["1","true","2","false","1"])

    def test_empty(self):
        self.assertEqual(self.output("""auto xs = [1].filter(n => false);
println(xs.any(n => true));
println(xs.all(n => false));
println(xs.count(n => true));
println(match (xs.find(n => true)) {
    Some(x) => x,
    None => -1
});"""), ["false","true","0","-1"])

    def test_flat_map(self):
        self.assertEqual(self.output("""auto xs = [1,2].flatMap(n => [n, n + 1]);
println(count(xs, n => n == 2));"""), ["2"])

    def test_bad_callbacks(self):
        for expr in ["count(x => x)", "flatMap(x => x)"]:
            with self.assertRaises((StaticError, Unsupported)):
                self.output(f"auto xs = [1].{expr};")
