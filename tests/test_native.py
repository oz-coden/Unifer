"""End-to-end checks for standalone C99 output."""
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
                     "sequence", "status", "structures", "web_inputs", "web_labels", "web/scoreboard"):
            with self.subTest(name=name):
                path = EXAMPLES / (name + ".uf")
                self.compare(Machine.from_file(path), Machine.from_file(path, engine="ast"))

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
