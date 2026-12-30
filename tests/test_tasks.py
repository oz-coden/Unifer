"""Task scheduling and host capability checks without external I/O."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from taskhost import fixture_host, https_host
from unifer import Machine, StaticError, Unsupported, Fault

PROGRAM = (ROOT / "examples/tasks.uf").read_text(encoding="utf-8")


def run(source, host=None, check=False):
    vm = Machine(source, fetch_text=host)
    with redirect_stdout(StringIO()) as output:
        vm.run(check)
    return output.getvalue().splitlines(), vm.effects["main"]


def main(body):
    return 'void main() {\n' + body + '\n}'


class Tasks(unittest.TestCase):
    def test_example(self):
        host = fixture_host(ROOT / "examples/responses.json")
        self.assertEqual(run(PROGRAM, host), (["started", "Hello from Unifer!"], ["Console", "Network"]))

    def test_missing_host(self):
        with redirect_stdout(StringIO()) as out, self.assertRaisesRegex(Unsupported, "Network host"):
            Machine(PROGRAM).run()
        self.assertEqual(out.getvalue(), "")

    def test_lazy(self):
        self.assertEqual(run(main('Task<String> t = fetchText("a");')), ([], []))
        host = Mock()
        run(PROGRAM, host, check=True)
        host.assert_not_called()

    def test_parallel(self):
        barrier = Barrier(2, timeout=4)

        def fetch(url):
            barrier.wait()
            return url

        lines, _ = run(main('''auto a = spawn fetchText("a");
Running<String> b = spawn fetchText("b");
println(await b);
println(await a);'''), fetch)
        self.assertEqual(lines, ["b", "a"])

    def test_await_once(self):
        host = Mock(return_value="ok")
        lines, effects = run(main('''auto t = fetchText("x");
println(await t);
auto h = spawn t;
println(await h);
println(await t);'''), host)
        self.assertEqual(lines, ["ok"] * 3)
        self.assertEqual(set(effects), {"Console", "Network", "NetworkError", "PermissionDenied"})
        host.assert_called_once_with("x")

    def test_failure(self):
        host = Mock(side_effect=OSError())
        self.assertEqual(run(PROGRAM, host)[0], ["started", "unavailable"])
        host.reset_mock()
        lines, _ = run(main('''auto t = fetchText("x");
auto a = try await t;
auto b = try await t;
println(a.orElse("a"));
println(b.orElse("b"));'''), host)
        self.assertEqual(lines, ["a", "b"])
        host.assert_called_once_with("x")

    def test_unobserved(self):
        with self.assertRaisesRegex(Unsupported, "unobserved task failure"):
            run(main('auto h = spawn fetchText("x");'), Mock(side_effect=OSError()))

    def test_effect_boundary(self):
        with self.assertRaisesRegex(StaticError, "Network"):
            run('void main() where {} {\nauto r = try await fetchText("x");\n}', check=True)
        vm = Machine('String read(Running<String> t) {\nreturn await t;\n}\nvoid main() {\n}')
        vm.run(check_only=True)
        self.assertEqual(set(vm.effects["read"]), {"NetworkError", "PermissionDenied"})

    def test_type_errors(self):
        with self.assertRaises(StaticError):
            run(main('Task<String, int> t = fetchText("x");'), check=True)
        for expr in ('spawn 1', 'await true', 'fetchText(1)', 'spawn spawn fetchText("x")',
                     '(try await fetchText("x")).orElse(1)'):
            with self.subTest(expr=expr), self.assertRaises(StaticError):
                run(main('auto x = ' + expr + ';'), check=True)

    @patch("taskhost.HTTPSConnection")
    def test_https(self, connection):
        url = "https://example.org/a?q=1"
        host = https_host([url])
        with self.assertRaisesRegex(Fault, "PermissionDenied"):
            host(url + "2")
        connection.assert_not_called()
        response = connection.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b"OK"
        self.assertEqual(host(url), "OK")
        connection.return_value.request.assert_called_once_with("GET", "/a?q=1", headers={"Accept": "text/plain"})
        response.status = 302
        with self.assertRaisesRegex(Fault, "NetworkError"):
            host(url)
        self.assertEqual(connection.call_count, 2)


if __name__ == "__main__":
    unittest.main()
