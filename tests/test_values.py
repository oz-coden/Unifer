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

class StandardOperations(unittest.TestCase):
    def compare(self, body, expected, defs="", stdin=""):
        from unittest.mock import patch
        for engine, optimize in [("ast", False), ("ir", False), ("ir", True)]:
            with self.subTest(engine=engine, optimize=optimize):
                vm = Machine(defs + "\nvoid main() {\n" + body + "\n}", engine=engine, optimize=optimize)
                with redirect_stdout(StringIO()) as out, patch("sys.stdin", StringIO(stdin)):
                    vm.run()
                self.assertEqual(out.getvalue().splitlines(), expected)

    def test_options_and_results(self):
        self.compare("""
println("45".toIntOrNone().filter(x => 0 <= x <= 100).map(x => x * 2).orElse(0));
println("x".toIntOrNone().map(trace).isNone());
println(Some("1").flatMap(s => s.toIntOrNone()).isSome());
println(positive(-1).map(trace).mapError(e => e.upper()));
println(positive(3).map(trace).flatMap(positive).isOk());
println(positive(2).filter(x => x > 5, "small"));
println(positive(-1).filter(x => true, "small").isErr());
""", ["90", "true", "true", "Err(BAD)", "3", "true", "Err(small)", "true"],
                     """Result<int, String> positive(int x) = x > 0 ? Ok(x) : Err("bad");
int trace(int x) {
    println(x);
    return x;
}""")

    def test_console_and_conversion(self):
        self.compare("""
print("answer=");
println(readInt().orElse(0));
println(readLine());
println(readInt());
println(readLine());
println(toIntOrNone("0x10"));
println(toRatOrNone(" 3/4 ").orElse(0r) === 0.75r);
println("1/0".toRatOrNone());
println(12.toString() == toString(12));
""", ["answer=-42", "Some(猫)", "None", "None", "None", "true", "None", "true"],
                     stdin=" -42 \r\n猫\ninvalid\n")

    def test_windows_and_zip(self):
        self.compare("""
auto xs = [1, 2, 3, 4, 5];
auto (left, right) = xs.zip(["a", "b"]).unzip();
println(left);
println(right);
println(xs.windowed(3, 2));
println(xs.chunked(2));
println(xs.windowed(6));
println(xs.get(-5));
println(xs.get(-6));
println(xs.get(5));
Array<int> empty = [];
println(empty.first());
println(empty.last());
println(xs.last());
println(try xs.chunked(0));
println(try xs.windowed(1, -1));
""", ["[1, 2]", "['a', 'b']", "[[1, 2, 3], [3, 4, 5]]", "[[1, 2], [3, 4], [5]]",
      "[]", "Some(1)", "None", "None", "None", "None", "Some(5)", "Err(DomainError)", "Err(DomainError)"])

    def test_math(self):
        self.compare("""
println(gcd(-36, 24));
println(lcm(0, 3));
println(factorial(0));
println(factorial(20));
println(try factorial(-1));
println(floor(-2.1r));
println(ceil(-2.1));
println(round(2.5r));
println(round(3.5r));
println(average([1,2]).orElse(0r) === 1.5r);
println([1.0,2.0].average().orElse(0.0) === 1.5);
Array<int> empty = [];
println(empty.average());
""", ["12", "0", "1", "2432902008176640000", "Err(DomainError)", "-3", "-2",
      "2", "4", "true", "true", "None"])

    def test_random(self):
        self.compare("""
Random rng = new(42);
auto (a, next) = rng.nextInt(1, 100);
println(a);
println(rng.nextInt(1, 100) == new Random(42).nextInt(1, 100));
auto xs = [10,20];
auto (choice, tail) = next.choice(xs);
println(choice);
auto (cards, after) = tail.shuffle([1,2,3]);
println(cards);
println(xs);
Array<int> empty = [];
println(after.choice(empty)[0]);
println(Random.nextInt(5, 5));
println(Random.shuffle(xs).sorted() == xs);
println(Random.choice(xs).isSome());
println(try rng.nextInt(2, 1));
""", ["22", "true", "Some(20)", "[2, 1, 3]", "[10, 20]", "None", "5", "true", "true", "Err(DomainError)"])

    def test_json(self):
        self.compare(r'''
auto text = "{\"n\":9007199254740993,\"xs\":[true,null],\"label\":\"猫\"}";
auto doc = parseJson(text);
println(doc.map(j => j.get("n").flatMap(v => v.asInt())));
println(doc.map(j => j.get("xs").flatMap(v => v.at(1)).map(v => v.isNull())));
println(doc.map(j => j.get("n").flatMap(v => v.asBool())));
println(doc.map(j => j.get("missing").isNone()));
println(doc.flatMap(j => toJson(j)).orElse("") == text);
println(toJson(new Map([("x", [1,2])])));
println(toJson(1 / 3));
println(toJson(0.125r));
println(parseJson("NaN"));
println(parseJson("{\"a\":1,\"a\":2}"));
println(parseJson("[true]") == parseJson("[1]"));
println(parseJson("0.1").map(j => j.asRat().orElse(0r) === 0.1r));
''', ["Ok(Some(9007199254740993))", "Ok(Some(true))", "Ok(None)", "Ok(true)", "true",
      'Ok({"x":[1,2]})', "Err(NonTerminatingDecimal)", "Ok(0.125)", "Err(InvalidJson)",
      "Err(InvalidJson)", "false", "Ok(true)"])

    def test_standard_effects(self):
        from unittest.mock import patch
        vm = Machine("""int trace(int x) {
    println(x);
    return x;
}
Option<int> input() = readInt();
Option<int> mapped(Option<int> x) = x.map(trace);
Array<int> deal(Array<int> xs) = Random.shuffle(xs);
Array<int> repeatable(Array<int> xs) where {} = new Random(42).shuffle(xs)[0];
""")
        with patch("sys.stdin", StringIO("3\n")) as source:
            vm.run(True)
            self.assertEqual(source.tell(), 0)
        self.assertEqual(vm.effects["input"], ["Console"])
        self.assertEqual(vm.effects["mapped"], ["Console"])
        self.assertEqual(vm.effects["deal"], ["Random"])
        self.assertFalse(vm.effects["repeatable"])

    def test_standard_rejections(self):
        for expr in ("Some(1).filter(x => x)", "Some(1).flatMap(x => x)",
                     'Some(1).mapError(x => x)', 'Err("bad").flatMap(x => Err(2))',
                     'Some(1).map(x => println(x))', 'Ok(1).filter(x => true)',
                     'new Random(true)', 'Random.nextInt(1, false)', 'Random.choice("x")',
                     '[1].zip(true)', '[1].unzip()', '[1].get(false)', '[1].windowed(true)',
                     'gcd(true, 1)', 'average([false])', 'parseJson(1)', 'readInt(2)'):
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                Machine("void main() {\n    _ = " + expr + ";\n}").run(True)
