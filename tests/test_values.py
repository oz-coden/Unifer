"""Runtime and checker contracts for value collections, strings and text grants."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime"
sys.path.insert(0, str(RUNTIME if RUNTIME.exists() else ROOT))
from unifer import Machine, Unsupported
from valueops import TextFiles, LIMIT


def run(body, files=None, defs=""):
    vm = Machine(defs + "\nvoid main() {\n" + body + "\n}")
    if files:
        vm.text_files = files
    with redirect_stdout(StringIO()) as out:
        vm.run()
    return out.getvalue().splitlines()


class Values(unittest.TestCase):
    def test_map(self):
        self.assertEqual(run("""
Map<String, int> initial = new();
auto a = initial.put("x", 1).put("y", 3);
auto b = a.put("x", 2);
println(initial.isEmpty());
println(a.get("x"));
println(b.entries());
println(b.remove("x").get("x"));
println(b.contains("x"));
println(b.size());
println(b == new Map([("y", 3), ("x", 2)]));
println(b.keys().join(","));
println(b.values());"""), ["true","Some(1)","[(x, 2), (y, 3)]","None","true","2","true","x,y","[2, 3]"])

    def test_nested(self):
        defs = "V lookup<K, V>(Map<K, V> m, K k, V fallback) = m.get(k).orElse(fallback);"
        self.assertEqual(run("""
auto m = new Map<Array<int>, String>().put([1,2], "yes");
println(lookup(m, [1,2], "no"));
println(new Map([("k", 1), ("k", 3)]).get("k"));
println(new Set([true]) == new Set([1]));""", defs=defs), ["yes","Some(3)","false"])

    def test_sets(self):
        self.assertEqual(run("""
auto a = new Set([3,1,3]);
Set<int> b = new([1,2]);
println(a.union(b).toArray());
println(a.intersection(b).toArray());
println(a.difference(b).toArray());
println(a.add(1).remove(1).size());
println(a.contains(1));
println(a == new Set([1,3]));
println(new Set<String>().isEmpty());"""), ["[3, 1, 2]","[1]","[3]","1","true","true","true"])

    def test_iterate(self):
        self.assertEqual(run("""
auto m = new Map([("c", 1), ("b", 2)]);
println("b" in m);
foreach (String k in m) {
    println(k);
}
auto xs = new Set([2,3,2]);
println(1 in xs);
foreach (int n in xs) {
    println(n);
}"""), ["true","c","b","false","2","3"])

    def test_contextual(self):
        defs = """
int sizeOf(Set<int> s) = s.size();
int sizeOf(Map<String, int> m) = m.size();
T first<T>(Set<T> s) = s.toArray()[0];
"""
        self.assertEqual(run("""println(sizeOf(new([1,2,1])));
println(sizeOf(new([("k",1)])));
println(first(new(["ok"])));""", defs=defs), ["2","1","ok"])

    def test_string(self):
        self.assertEqual(run(r'''
println(" 猫🙂 ".trim().length());
println("猫🙂a".substring(1, 3).upper());
println("ABC".lower().replace("b", "xy"));
println("a::b:".split(":").join(","));
println("猫🙂".split("").join("/"));
println("a\r\nb\n".lines().join(","));
println("猫🙂".chars().join(""));
println("abc".indexOf("e"));
println("abc".startsWith("a") && "abc".endsWith("c") && "abc".contains("b"));
println(try "a".substring(-1, 1));'''),
            ["2","🙂A","axyc","a,,b,","猫/🙂","a,b","猫🙂","-1","true","Err(IndexOutOfBounds)"])

    def test_invalid(self):
        for expr in ['new Map()', 'new Map<int>()', 'new Set<bool>([1])',
                     'new Set([1]).add(true)', 'new Map<int,int>().put("a", 3)',
                     'new Map<int,int>().get(false)', 'new Set<int>().union(new Set<bool>())',
                     'new Map<int, int>([1])', '"x".split(1)', '"x".substring(0, true)',
                     '[1].join(",")','readText(3)', 'writeText("a",1)', 'new Set<int>().size(1)']:
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                Machine("void main() {\n _ = " + expr + ";\n}").run(True)

    def test_effects(self):
        for expr, effect in [('readText("input")', 'FileRead'),('writeText("out", "x")', 'FileWrite'),
                             ('"abc".substring(0, 4)', 'IndexOutOfBounds')]:
            with self.subTest(expr=expr), self.assertRaisesRegex(Unsupported, effect):
                Machine("void bad() where {} {\n _ = " + expr + ";\n}").run(True)
        vm = Machine('void save() where {IO} {\n _ = writeText("out", "t");\n}')
        vm.run(True)
        self.assertEqual(vm.effects["save"], ["FileWrite"])


class FileTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "words.txt"
        self.output = self.root / "counts.txt"
        self.host = TextFiles([self.source], [self.output])

    def test_grants(self):
        self.source.write_bytes(b"ok")
        self.assertEqual(run('''println(readText("../words.txt"));
println(readText("counts.txt"));
println(writeText("words.txt", "bad"));
println(readText("words.txt"));''', self.host),
            ["Err(PermissionDenied)"] * 3 + ["Ok(ok)"])
        self.assertEqual(run('println(readText("words.txt"));'), ["Err(PermissionDenied)"])
        self.assertEqual(self.source.read_bytes(), b"ok")
        with self.assertRaises(ValueError):
            TextFiles([self.source, self.root / "nested/words.txt"])

    def test_failures(self):
        expr = 'println(readText("words.txt"));'
        self.assertEqual(run(expr, self.host), ["Err(FileNotFound)"])
        self.source.write_bytes(b"\xff")
        self.assertEqual(run(expr, self.host), ["Err(InvalidUtf8)"])
        self.source.write_bytes(b"a" * (LIMIT + 1))
        self.assertEqual(run(expr, self.host), ["Err(TooLarge)"])

    def test_check_only(self):
        vm = Machine('void main() {\n _ = writeText("counts.txt", "猫");\n}')
        vm.text_files = self.host
        vm.run(True)
        self.assertFalse(self.output.exists())

    def test_real_report(self):
        example = (ROOT / "extension" if RUNTIME.exists() else ROOT / "examples") / "wordcount.uf"
        self.source.write_bytes("猫 CAT\nCat 猫".encode("utf-8-sig"))
        for status in ["Wrote 13 bytes","Write failed: AlreadyExists"]:
            vm = Machine.from_file(example)
            vm.text_files = self.host
            with redirect_stdout(StringIO()) as out:
                vm.run()
            self.assertEqual(out.getvalue().splitlines(), ["猫: 2","cat: 2",status])
            self.assertEqual(self.output.read_bytes(), "猫: 2\ncat: 2".encode())
            self.assertEqual(vm.effects["main"],["Console","FileRead","FileWrite"])
            self.assertEqual(vm.effects["report"],[])
