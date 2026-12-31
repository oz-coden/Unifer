"""Document and command-line formatting."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
sys.path.insert(0, str(RUNTIME))
from formatter import format_source


def fmt(*args, data=None):
    return subprocess.run([sys.executable, "-B", RUNTIME / "unifer.py", "fmt", *args],
                          input=data, capture_output=True, timeout=30)


class Formatting(unittest.TestCase):
    def test_directives(self):
        header = 'import "missing.uf";\nuse missing.{a, b};\n;; Example\n'
        text = header + 'void main(){\nprintln($"a;b {a(3)}");  ; 💡\n}\n'
        expected = header + 'void main() {\n    println($"a;b {a(3)}");  ; 💡\n}\n'
        self.assertEqual(format_source(text), expected)
        self.assertEqual(format_source(expected), expected)

    def test_default(self):
        p = fmt("--indent", "2", "-", data=b"void main(){\r\nprintln(7//2); note\r\n}")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, b"void main() {\r\n  println(7 // 2); note\r\n}")

    def test_write_and_check(self):
        with TemporaryDirectory() as temp:
            a, b = Path(temp, "a.uf"), Path(temp, "b.uf")
            original = b"\xef\xbb\xbfvoid main(){\nprintln(1+2);\n}\n"
            a.write_bytes(original)
            b.write_bytes(b"void main( {")
            self.assertEqual(fmt("--check", a).returncode, 1)
            self.assertEqual(fmt("--write", a, b).returncode, 2)
            self.assertEqual(a.read_bytes(), original)
            self.assertEqual(fmt("--write", a).returncode, 0)
            self.assertEqual(a.read_bytes(), b"\xef\xbb\xbfvoid main() {\n    println(1 + 2);\n}\n")
            self.assertEqual(fmt("--check", a).returncode, 0)
