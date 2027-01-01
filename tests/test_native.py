"""End-to-end checks for standalone C99 output."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import os
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
EXAMPLES = ROOT / "examples" if (ROOT / "examples").exists() else ROOT / "extension"
sys.path.insert(0, str(RUNTIME))
from unifer import Machine, Unsupported
import native_c
import scalar_ir


def lower(vm):
    vm.run(check_only=True)
    return scalar_ir.export(vm, web=True)


class Emit(unittest.TestCase):
    def test_rejects_broken_ir(self):
        program = lower(Machine("void main() {\nprintln(3);\n}"))
        program["functions"][0]["code"][0][2] = "3; return 0;"
        with self.assertRaises(ValueError):
            native_c.emit(program)

    def test_unsupported_numeric_domain(self):
        with self.assertRaisesRegex(Unsupported, "real"):
            native_c.emit(lower(Machine("void main() {\nprintln(1.25);\n}")))

    def test_cli(self):
        p = subprocess.run([sys.executable, "-B", RUNTIME / "unifer.py", "--emit-c", EXAMPLES / "battle.uf"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("int main(void)", p.stdout)
        self.assertIn("#include <gmp.h>", p.stdout)
        self.assertNotIn('#include "native_runtime.h"', p.stdout)


class Execution(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cc = next((p for name in ("cc", "gcc", "clang") if (p := shutil.which(name))), None)
        if not cls.cc:
            raise unittest.SkipTest("requires a C99 compiler")
        with TemporaryDirectory() as folder:
            p = subprocess.run([cls.cc, "-std=c99", "-x", "c", "-", "-lgmp", "-o", "probe.exe"],
                               input="#include <gmp.h>\nint main(void) {return 0;}\n",
                               capture_output=True, text=True, cwd=folder)
            if p.returncode:
                raise unittest.SkipTest("requires GMP development headers and library")

    def compile_run(self, vm):
        src = native_c.emit(lower(vm))
        with TemporaryDirectory() as folder:
            exe = Path(folder, "native.exe")
            p = subprocess.run([self.cc, "-std=c99", "-Wall", "-Wextra", "-DUNIFER_CHECK_VALUES",
                                "-x", "c", "-", "-lgmp", "-o", str(exe)],
                               input=src, text=True, capture_output=True, timeout=60, cwd=folder)
            self.assertEqual(p.returncode, 0, p.stderr)
            return subprocess.run([str(exe)], capture_output=True, encoding="utf-8", timeout=20, cwd=folder)

    def compare(self, vm, reference):
        with redirect_stdout(StringIO()) as out:
            reference.run()
        p = self.compile_run(vm)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, out.getvalue())

    def test_samples(self):
        for name in ("arrays", "battle", "containers", "effects", "generics", "loops", "numbers",
                     "queries", "web_counts", "web_text", "wordcount", "sequence", "status", "structures", "web_inputs", "web_labels",
                     "web/scoreboard", "effects/failures"):
            with self.subTest(name=name):
                path = EXAMPLES / (name + ".uf")
                self.compare(Machine.from_file(path), Machine.from_file(path, engine="ast"))

    def test_nested_failure_dispatch(self):
        source = """int read(int i) = match (try (try (12 // [4,0][i]))) {
    Ok(inner) => match (inner) {
        Err(MathError) if i == 1 => -1,
        Err(IndexOutOfBounds) => -2,
        Ok(n) => n,
        Err(_) => -3
    }
};
void main() {
    println(read(0));
    println(read(1));
    println(read(2));
}"""
        self.compare(Machine(source), Machine(source, engine="ast"))

    def test_callback_with_caught_failure(self):
        source = """int noisy(int n) {
    println(n);
    return 12 // n;
}
int recover((int) -> int f, int n) = (try f(n)).orElse(-1);
int fallback((int) -> int f = noisy) = recover(f, 0);
void main() {
    auto alias = noisy;
    auto partial = recover(alias, _);
    println(partial(0));
    println(fallback());
    int bias = 2;
    auto add = recover((int n) => noisy(n + bias), _);
    println(add(1));
}"""
        vm = Machine(source)
        self.compare(vm, Machine(source, engine="ast"))
        self.assertEqual(vm.effects["main"], ["Console"])

    def test_closures_and_failure_cleanup(self):
        source = '''int sum(int bias) {
    auto xs = [1, 2, 3].map(i => bias + i);
    return xs.fold(0, (a, b) => a + b);
}
void main() {
    println(sum(7));
    println(try [1, 2][-3]);
    println(try (1 / 0));
    println((1 / 3) + (1 / 6));
    println(1r === 1);
    println(1r == 1);
    println(2 ** -20);
    println(-13 // -5);
    println(-13 % -5);
    println("猫🐾"[-1]);
}'''
        self.compare(Machine(source), Machine(source, engine="ast"))

    def test_strings_are_data(self):
        source = 'void main() {\nprintln("??/ %s \\\\ \\"猫\\"");\n}'
        self.compare(Machine(source), Machine(source, engine="ast"))

    def test_unhandled_fault(self):
        p = self.compile_run(Machine("void main() {\nprintln(2 // 0);\n}"))
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stderr.strip(), "DivisionByZero")

    def test_run_native(self):
        p = subprocess.run([sys.executable, "-B", RUNTIME / "unifer.py", "--run-native", EXAMPLES / "arrays.uf"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, "21\n5\n12\n")

    def test_collection_updates(self):
        source = '''void main() {
    auto table = new Map([("a", 1), ("b", 2), ("a", 5)]);
    auto changed = table.put("a", 7).put("c", 4);
    println(table);
    println(changed);
    println(changed.remove("b").keys());
    println(changed.values());
    println(changed.get("unknown"));
    println(changed.contains("a"));
    println(new Map([("b", 2), ("a", 5)]) == table);
    auto xs = new Set([1, 2, 3, 2]);
    auto ys = new Set([3, 2, 5]);
    println(xs.union(ys));
    println(xs.intersection(ys));
    println(xs.difference(ys));
    println(xs.remove(3).add(1));
    println(xs);
    println([1, 4294967292, 1, 4294967292, 3, 4, 5, 6].frequencies());
}'''
        self.compare(Machine(source), Machine(source, engine="ast"))

    def test_keyed_reductions(self):
        source = '''void main() {
    auto numbers = [1, 4, 7, 8, 5, 2];
    int k = 3;
    println(numbers.groupBy(x => x % k));
    println(numbers.countBy(x => x % k));
    println(numbers.uniqueBy(x => x % k));
    println(numbers.sumOf(x => x * k));
    println(try numbers.sumOf(x => 2 // (x - 7)));
}'''
        self.compare(Machine(source), Machine(source, engine="ast"))

    def test_ranges(self):
        source = '''void main() {
    auto r = (2..12).step(3).reversed();
    println(r);
    println(r.length());
    println(r.toArray());
    println(r.sum());
    println(r.contains(8));
    println(7 in r);
    println((5..2).reversed().isEmpty());
    println((1..9999999999999999999999999).step(3).sum());
    println(try (1..10).step(0));
    foreach (int x in r) {
        println(x);
    }
}'''
        self.compare(Machine(source), Machine(source, engine="ast"))

    def test_unicode(self):
        source = r'''void main() {
    println("猫😀 AΣ AΣA İΣ".lower());
    println("straße 猫 ﬄ".upper());
    println("猫😀🐾".indexOf("🐾"));
    println("x,,y,".split(","));
    println("abc".split(""));
    println("猫犬".replace("", "/"));
    println("x\r\ny\n\n".lines());
    println("abc".startsWith("a"));
    println("abc".endsWith("bc"));
}'''
        self.compare(Machine(source), Machine(source, engine="ast"))

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "requires POSIX no-follow")
    def test_text_grants(self):
        with TemporaryDirectory() as work:
            exe = Path(work, "count")
            words, counts = Path(work, "words.txt"), Path(work, "counts.txt")
            src = native_c.emit(lower(Machine.from_file(EXAMPLES / "wordcount.uf")))
            subprocess.run([self.cc, "-std=c99", "-DUNIFER_CHECK_VALUES", "-x", "c", "-",
                            "-lgmp", "-o", exe], input=src.encode(), check=True, timeout=60)

            def run(*options):
                return subprocess.check_output([exe, *options], cwd=work, timeout=20, encoding="utf-8")

            words.write_bytes(b"\xef\xbb\xbfA a\n" + "猫".encode())
            self.assertEqual(run(), "Read failed: PermissionDenied\n")
            self.assertTrue(run("--allow-read", words).endswith("Write failed: PermissionDenied\n"))
            options = ["--allow-read", words, "--allow-write", counts]
            self.assertEqual(run(*options), "a: 2\n猫: 1\nWrote 11 bytes\n")
            self.assertEqual(counts.read_bytes(), "a: 2\n猫: 1".encode())
            counts.write_bytes(b"keep")
            self.assertTrue(run(*options).endswith("Write failed: AlreadyExists\n"))
            self.assertEqual(counts.read_bytes(), b"keep")
            words.write_bytes(b"\xf0\x80\x80\x80")
            self.assertEqual(run(*options), "Read failed: InvalidUtf8\n")
            words.write_bytes(b"x" * (4194304 + 1))
            self.assertEqual(run(*options), "Read failed: TooLarge\n")
            words.unlink()
            words.symlink_to(counts)
            self.assertEqual(run(*options), "Read failed: PermissionDenied\n")
