"""Order, short-circuiting, effects and type inference for array transformations."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime"
sys.path.insert(0, str(RUNTIME if RUNTIME.exists() else ROOT))
from unifer import Machine, Unsupported

DEFS = """
int add(int a, int b) = a + b;
bool positive(int n) {
    println(n);
    return n > 0;
}
"""


def run(body):
    with redirect_stdout(StringIO()) as out:
        Machine(DEFS + "\nvoid main() {\n" + body + "\n}").run()
    return out.getvalue().splitlines()


class SequenceTests(unittest.TestCase):
    def test_partition(self):
        self.assertEqual(run("""auto (yes, no) = partition([3,-1,2,0], positive);
println(yes);
println(no);"""), ["3","-1","2","0","[3, 2]","[-1, 0]"])

    def test_prefix_only(self):
        for op, expected in [("takeWhile","[3]"), ("dropWhile","[0, 4]")]:
            self.assertEqual(run(f"println([3,0,4].{op}(positive));"), ["3","0",expected])

    def test_empty(self):
        self.assertEqual(run("""auto xs = [1].filter(x => false);
println(xs.scan(7, add));
println(xs.partition(positive));
println(xs.takeWhile(positive));
println(xs.dropWhile(positive));
println(xs.mapIndexed((i, x) => i + x));"""), ["[7]","([], [])","[]","[]","[]"])

    def test_full_prefix(self):
        self.assertEqual(run("""println(takeWhile([1,2], x => true));
println(dropWhile([1,2], x => true));"""), ["[1, 2]", "[]"])

    def test_scan_spread(self):
        self.assertEqual(run("""println(scan([2,3], 1, add));
println(add(...[3].scan(1, add)));"""), ["[1, 3, 6]", "5"])

    def test_index_types(self):
        self.assertEqual(run("""println(mapIndexed(["a","b"], (i, x) => (i + 1, x)));
println(add(...[4,5].mapIndexed((i, x) => i + x)));"""), ["[(1, a), (2, b)]","10"])

    def test_type_errors(self):
        for expr in ("scan(1, (a,b) => true)", "mapIndexed(x => x)", "partition(n => n)",
                     "takeWhile(n => 1)", "dropWhile(n => 0)", "scan(add)"):
            with self.subTest(expr=expr), self.assertRaises(Unsupported):
                Machine(DEFS + "void main() {\n _ = [1]." + expr + ";\n}").run(True)

    def test_effects(self):
        for expr in ("scan(true, (a,b) => positive(b))", "mapIndexed((i,x) => positive(x))",
                     "partition(positive)", "takeWhile(positive)", "dropWhile(positive)"):
            with self.subTest(expr=expr), self.assertRaisesRegex(Unsupported, "Console"):
                Machine(DEFS + "void bad() where {} {\n _ = [1]." + expr + ";\n}").run(True)
