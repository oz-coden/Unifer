"""Drive the interactive interpreter through its actual stdin and CLI."""
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


def run(source, *args):
    return subprocess.run([sys.executable, "-B", str(ROOT / "unifer.py"), *args],
                          input=source, capture_output=True, text=True, timeout=30, cwd=ROOT)


class ReplTests(unittest.TestCase):
    def session(self, source, expected, *args):
        result = run(source, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.splitlines(), expected)

    def test_default_calculator(self):
        self.session('1 / 3\n0.1r + 0.2r === 0.3r; exact\n-7 % 3\n:quit\n42\n',
                     ["1/3", "true", "2"])

    def test_persistent_and_no_replay(self):
        self.session('''int log(int x) {
            println("once");
            return x;
        }
        auto n = log(3)
        int plus(int x) = n + x
        auto f = plus >> plus
        [1,2].map(f)
        n
        :type f
        :effects plus(4)
        ''', ["once", "[7, 8]", "3", "(int) -> int", "{}"], "--repl")

    def test_types_and_effects_do_not_run(self):
        self.session(''':type 1 / 0
        :type [1,2,3].map(x => x + 1)
        :effects println("not printed")
        :effects try await fetchText("offline")
        :type (2, false)
        ''', ["rat", "Array<int, 3>", "{Console}", "{Network}", "(int, bool)"])

    def test_rollback(self):
        result = run('''auto x = 3
        auto x = 4
        auto y = 1 / 0
        auto y = 7
        auto z = 0 where z > 0
        auto z = 1
        int wrong() = true
        int wrong() = x + y + z
        wrong()
        ''')
        self.assertEqual(result.stdout, "11\n")
        for issue in ("duplicate binding", "DivisionByZero", "ConstraintViolation", "expected int"):
            self.assertIn(issue, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_reset_and_cancel(self):
        result = run('auto x = 2\n(1 +\n:cancel\nx\n:reset\nx\nauto x = 8\nx\n')
        self.assertEqual(result.stdout, "2\n8\n")
        self.assertIn("unknown identifier x", result.stderr)

    def test_multiline_and_comments(self):
        self.session('''; comment
        int square(int x) {
            return x * x; }
        }
        [
            2, 3,
            4
        ].map(square)
        "a; {"
        $"n={square(5)}"
        ''', ["[4, 9, 16]", "a; {", "n=25"])

    def test_declarations_and_values(self):
        self.session('''class Box<T>(private T v) {
            public T get() = v;
        }
        auto b = new Box(5)
        b
        enum State { Idle, Done(int n) }
        auto s = Done(b.get())
        match (s) {
            Idle => 0,
            Done(n) => n
        }
        try (1 / 0)
        Some(b.get())
        ''', ["<Box>", "5", "Err(DivisionByZero)", "Some(5)"])

    def test_local_effects_and_alias(self):
        self.session("""type Count = int
        Count n = 2
        :effects [1, 2].map(x => {
            int local(int y) = x + y;
            return local(n);
        })
        [1, 2].map(x => {
            int local(int y) = x + y;
            return local(n);
        })
        """, ["{}", "[3, 4]"])

    def test_task_across_entries(self):
        self.session('''auto t = fetchText("https://example.org/message")
        auto h = spawn t
        await h
        await t
        ''', ["Hello from Unifer!"] * 2, "--responses", "examples/responses.json")

    def test_host_and_syntax_errors(self):
        result = run('1 + )\nawait fetchText("x")\n1 + 2\n')
        self.assertIn("unexpected )", result.stderr)
        self.assertIn("Network host unavailable", result.stderr)
        self.assertEqual(result.stdout, "3\n")

    def test_cli_errors(self):
        for source, args in [("(", []), ("", ["--check"]), ("", ["--effects"]),
                             ("", ["--repl", "examples/status.uf"])]:
            result = run(source, *args)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
