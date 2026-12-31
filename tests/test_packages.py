"""Qualified binding, offline graph resolution and portable locks."""
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import redirect_stdout
from io import StringIO
import json
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
EDITOR = ROOT / "extension"
RUNTIME = EDITOR / "runtime" if EDITOR.exists() else ROOT
SHOP = (EDITOR if EDITOR.exists() else ROOT / "examples") / "shop"
sys.path.insert(0, str(RUNTIME))
from unifer import Machine, Unsupported
from packages import Packages, PackageError, LOCK, MANIFEST, save
from modules import ModuleError
from valueops import TextFiles


class PackageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.main = self.root / "main.uf"

    def write(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def execute(self, text, files=None):
        self.write("main.uf", text)
        vm = Machine.from_file(self.main)
        if files:
            vm.text_files = files
        with redirect_stdout(StringIO()) as out:
            vm.run()
        return out.getvalue().splitlines()

    def cli(self, *args, ok=True):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(RUNTIME / "unifer.py"), *args],
                                cwd=self.root, text=True, encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout if ok else result.stderr

    def test_namespace(self):
        self.write("a.uf", """namespace a;
private int twice(int n) = n * 2;
public int value(int n) = twice(n);
public T identity<T>(T x) = x;
public class Box(public int item) {
    public int get() = item;
}
public const int limit = 7;
public enum Answer { Yes, No }
""")
        self.write("b.uf", "namespace b;\nint value(int n) = n + 1;")
        self.assertEqual(self.execute('''import "a.uf" as alpha;
import "b.uf";
void main() {
    auto box = new alpha::Box(alpha::limit);
    println(alpha::identity<int>(box.get()));
    println(a::value(3));
    println(b::value(3));
    println(match (alpha::Yes) {
        a::Yes => true,
        a::No => false
    });
    println("a::value"); a::bad
}'''), ["7","6","4","true","a::value"])

    def test_shadow(self):
        self.write("a.uf", """namespace test::nested;
const int x = 7;
int fn(int x) = x;
int calc() = [2].map(x => x + 1)[0];
int local() {
    auto x = 10;
    return x;
}""")
        self.assertEqual(self.execute('''import "a.uf" as m;
void main() {
    println(m::fn(2));
    println(m::calc());
    println(m::local());
}'''), ["2","3","10"])

    def test_bad_names(self):
        self.write("a.uf","namespace a;\nprivate int secret() = 0;")
        self.write("b.uf","namespace b;\nint fn() = 1;")
        self.write("plain.uf","int fn() = 1;")
        for src in ['import "a.uf";\nint x() = a::secret();',
                    'import "a.uf";\nint x() = a::missing();',
                    'import "a.uf" as x;\nimport "b.uf" as x;',
                    'import "a.uf";\nnamespace n;', 'import "plain.uf" as p;',
                    'namespace std::bad;', 'import "std:bad";', 'import "pkg:missing";']:
            with self.subTest(src=src), self.assertRaises((ModuleError, Unsupported, SyntaxError)):
                self.write("main.uf",src)
                Machine.from_file(self.main).run(True)

    def test_std(self):
        self.assertEqual(self.execute('''import "std:collections" as seq;
import "std:math" as math;
import "std:text" as text;
void main() {
    println(seq::compact([None, Some(2), Some(4)]));
    println(seq::first([1,2]));
    println(seq::flatten([[1],[2]]));
    println(math::product([2,3,4]));
    println(std::math::square(5));
    println(text::isBlank("  "));
    println(text::frequencies("a b b").get("b"));
}'''), ["[2, 4]","Some(1)","[1, 2]","24","25","true","Some(2)"])

    def test_io(self):
        self.write("in.txt","a\nb\n")
        out = self.root / "out.txt"
        host = TextFiles([self.root / "in.txt"], [out])
        self.assertEqual(self.execute('''import "std:io" as io;
void main() {
    println(io::writeLines("out.txt", io::readLines("in.txt").orElse(["oops"])));
}''',host), ["Ok(3)"])
        self.assertEqual(out.read_bytes(), b"a\nb")
        with self.assertRaisesRegex(Unsupported, "FileRead"):
            self.execute('import "std:io" as io;\nvoid main() where {} {\n _ = io::readLines("in");\n}')

    def test_cli(self):
        self.cli("pkg","init","sample")
        self.cli("pkg","--project","vendor/util","init","util","--lib")
        self.cli("pkg","add","vendor/util")
        self.assertIn("util@0.1.0",self.cli("pkg","tree"))
        self.write("main.uf",'import "pkg:util";\nvoid main() {\n println(util::identity(8));\n}')
        self.cli("pkg","lock")
        self.assertEqual(self.cli("--locked","."),"8\n")
        self.cli("pkg","remove","util")
        self.assertTrue((self.root / "vendor/util/lib.uf").exists())
        self.assertIn("undeclared",self.cli(".",ok=False))

    def test_portable_lock(self):
        shutil.copytree(SHOP,self.root,dirs_exist_ok=True)
        self.assertIn("verify OK",self.cli("pkg","verify"))
        self.assertEqual(self.cli("--locked","."),"[12, 8]\n20\ntea, coffee\n2\n")
        lock = (self.root / LOCK).read_bytes()
        self.cli("pkg","lock")
        self.assertEqual(lock,(self.root / LOCK).read_bytes())
        dep = self.root / "vendor/retail/lib.uf"
        self.write("vendor/retail/lib.uf",dep.read_text().replace("+ 2","+ 4"))
        self.assertIn("lock mismatch",self.cli("--locked",".",ok=False))
        self.cli("pkg","lock")
        self.assertIn("[14, 8]",self.cli("--locked","."))

    def test_dependency_visibility(self):
        shutil.copytree(SHOP,self.root,dirs_exist_ok=True)
        for kind in ("internal", "private", "package"):
            self.write("vendor/retail/lib.uf",f"namespace retail;\n{kind} int hidden() = 1;")
            with self.assertRaisesRegex(Unsupported,"accessible"):
                self.execute('import "pkg:retail";\nvoid main() {\n println(retail::hidden());\n}')
        with self.assertRaisesRegex(ModuleError,"boundary"):
            self.execute('import "vendor/retail/lib.uf";')
        self.write("vendor/retail/lib.uf","namespace other;\nint hidden() = 1;")
        with self.assertRaisesRegex(ModuleError,"namespace retail"):
            self.execute('import "pkg:retail";')

    def test_manifest_failures(self):
        shutil.copytree(SHOP,self.root,dirs_exist_ok=True)
        m = json.loads((self.root/MANIFEST).read_text())
        for path, version in [("../outside","1.0.0"),("vendor/retail","1.2.0"),("vendor/retail","*")]:
            m["dependencies"]["retail"] = dict(path=path,version=version)
            save(self.root/MANIFEST,m)
            with self.assertRaises(PackageError):
                Packages(self.root)
        self.write(MANIFEST,'{"name":"one","name":"two"}')
        with self.assertRaisesRegex(PackageError,"duplicate"):
            Packages(self.root)

    def test_dependency_cycle(self):
        shutil.copytree(SHOP,self.root,dirs_exist_ok=True)
        retail = self.root / "vendor/retail/unifer.json"
        spec = json.loads(retail.read_text())
        spec["dependencies"]["shop"] = dict(path="../..",version="0.1.0")
        save(retail,spec)
        with self.assertRaisesRegex(PackageError,"cyclic"):
            Packages(self.root)
