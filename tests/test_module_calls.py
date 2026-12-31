"""Compile-time module receivers, selected imports and local precedence."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime"
sys.path.insert(0, str(RUNTIME if RUNTIME.exists() else ROOT))
from unifer import Machine, Unsupported
from modules import ModuleError


class ModuleCalls(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.entry = self.root / "main.uf"
        self.write("a.uf", """namespace a;
private int hidden() = 0;
public int zero() = 0;
public int price(int x) = x + 2;
public int price(String x) = x.length();
public T identity<T>(T x) = x;
public const int rate = 3;
""")
        self.write("b.uf","namespace b;\nint price(int x) = x - 2;")

    def write(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def output(self, header, body):
        self.write("main.uf", header + "\nvoid main() {\n" + body + "\n}")
        self.vm = Machine.from_file(self.entry)
        with redirect_stdout(StringIO()) as stream:
            self.vm.run()
        return stream.getvalue().splitlines()

    def test_spellings(self):
        self.assertEqual(self.output('import "std:math";\nuse math.sum;', """
auto xs = [1,2,3];
println(math.sum(xs));
println(sum(math, xs));
println(sum(xs));
println(math::sum(xs));
auto f = math.sum;
println(f(xs));
auto g = sum(math, _);
println(g(xs));
println(xs.map(math.square));
"""), ["6"]*6 + ["[1, 4, 9]"])

    def test_alias_generic(self):
        self.assertEqual(self.output('import "a.uf" as lib;\nuse lib::{price as cost, rate};', """
println(lib.price("cat"));
println(price(lib, 4));
println(cost(5));
println(lib.identity<int>(8));
println(identity<int>(lib, 4));
println(zero(lib));
println(lib.rate + rate);
"""), ["3","6","7","8","4","0","6"])

    def test_wildcard(self):
        self.assertEqual(self.output('import "a.uf";\nuse a.*;', 'println(price(rate));'), ["5"])
        with self.assertRaises(Unsupported):
            self.output('import "a.uf";\nuse a::*;', 'println(hidden());')

    def test_shadow(self):
        self.assertEqual(self.output('''import "std:math";
use math.sum;
class Counter() {
    public int sum(Array<int> xs) = 100;
}
int select(Counter math) = math.sum([2]);''','''
auto math = new Counter();
auto sum = 9;
println(math.sum([1]));
println(math::sum([1]));
println(select(math));
println(sum);
println([2].map(math => math + 1));
'''), ["100","1","100","9","[3]"])

    def test_conflicts(self):
        for header in ['use a.price;\nuse b.price;', 'use a.hidden;', 'use a.missing;',
                       'use c.*;', 'use a.*;\nuse b.*;', 'use a.price;\nint price() = 1;']:
            with self.subTest(header=header), self.assertRaises((ModuleError, Unsupported)):
                self.output('import "a.uf";\nimport "b.uf";\n'+header, 'println(1);')
        self.assertEqual(self.output('''import "a.uf";
import "b.uf";
use a.price as left;
use b.price as right;''','println(left(10) - right(10));'), ["4"])

    def test_file_scope(self):
        self.write("other.uf",'import "a.uf";\nuse a.price;\nint local() = price(2);')
        with self.assertRaises(Unsupported):
            self.output('import "other.uf";','println(price(2));')

    def test_effects(self):
        header = 'import "std:io";\nuse io.readLines as lines;'
        for call in ['io.readLines("a")','readLines(io, "a")','io::readLines("a")','lines("a")']:
            with self.subTest(call=call), self.assertRaisesRegex(Unsupported,"FileRead"):
                self.output(header+'\nvoid bad() where {} {\n _ = '+call+';\n}',"")
        self.output(header,'_ = lines("missing");')
        self.assertEqual(self.vm.effects["main"], ["FileRead"])

    def test_visibility_and_errors(self):
        for call in ['a.hidden()', 'hidden(a)', 'a.price(true)', 'price(a, true)', 'a.missing()']:
            with self.subTest(call=call), self.assertRaises(Unsupported):
                self.output('import "a.uf";',f'println({call});')
