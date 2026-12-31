"""Independent values and callback information across type-preserving operations."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime"
sys.path.insert(0, str(RUNTIME if RUNTIME.exists() else ROOT))
from unifer import Machine, StaticError


def output(machine):
    with redirect_stdout(StringIO()) as stream:
        machine.run()
    return stream.getvalue().splitlines()


IDS = """distinct type UserId = int where value > 0;
distinct type OrderId = int where value > 0;
type UserKey = UserId;
"""


class Identity(unittest.TestCase):
    def test_distinct_and_alias(self):
        self.assertEqual(output(Machine(IDS + """void main() {
            UserKey id = UserId(1);
            println(id === UserId(1));
            println(id === 1);
            println(id !== OrderId(1));
            println(id == 1);
            println(id == OrderId(1));
            println(int(id) === 1);
            println(id);
            println(try UserId(0));
        }""")), ["true", "false", "true", "true", "true", "true", "1", "Err(ConstraintViolation)"])

    def test_recursive_comparison(self):
        self.assertEqual(output(Machine(IDS + """class Box<T>(public T item) {}
        T echo<T>(T x) = x;
        void main() {
            auto a = echo(UserId(7));
            auto b = OrderId(7);
            println([a] !== [b]);
            println(new Box(a) === new Box(b));
            println((a, 1) === (b, 1));
            println(Some(a) === Some(b));
            println(new Map([(1, a)]) === new Map([(1, b)]));
            println(new Set([a]) === new Set([b]));
            println(new Set([a]) == new Set([b]));
        }""")), ["true", "false", "false", "false", "false", "false", "true"])

    def test_namespaces(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("a", "b"):
                (root / (name + ".uf")).write_text(
                    f"namespace {name};\npublic distinct type Id = int where value > 0;\n",
                    encoding="utf-8")
            path = root / "main.uf"
            path.write_text('''import "a.uf" as left;
import "b.uf" as right;
void main() {
    println(left::Id(1) === right::Id(1));
    println(left::Id(1) === left::Id(1));
}''', encoding="utf-8")
            self.assertEqual(output(Machine.from_file(path)), ["false", "true"])

    def test_constraints(self):
        for source, error in [
            ("distinct type A = int where typo > 0;", "unknown identifier"),
            ("distinct type A = int where value + 1;", "expected bool"),
            ("distinct type A = B;\ndistinct type B = A;", "cyclic"),
            ("distinct type A = int;\ndistinct type A = int;", "conflicting"),
            ("distinct type A = int;\nclass A {}", "conflicting"),
            (IDS + "void main() {\n UserId id = OrderId(2);\n}", "expected UserId")
        ]:
            with self.subTest(source=source), self.assertRaisesRegex(StaticError, error):
                Machine(source).run(check_only=True)


DEFS = """int quiet(int x) = x;
int noisy(int x) {
    println(x);
    return x;
}
class Box<T>(public T item) {
    public Self replace(T value) = this.with(item: value);
}
T choose<T>(T a, T b) = b;
"""


class Callbacks(unittest.TestCase):
    def check_both(self, body):
        src = DEFS + """int invoke(bool b) where {IndexOutOfBounds, InvariantViolation} {
            BODY
        }
        void main() {
            _ = invoke(false);
        }""".replace("BODY", body)
        with redirect_stdout(StringIO()) as stream, self.assertRaisesRegex(StaticError, "Console"):
            Machine(src).run()
        self.assertEqual(stream.getvalue(), "")
        pure = Machine(src.replace(body, body.replace("noisy", "quiet")))
        self.assertEqual(output(pure), [])
        self.assertNotIn("UnknownCall", pure.effects["invoke"])

    def test_typed_containers(self):
        for body in [
            "Option<(int) -> int> p = b ? Some(quiet) : None;\nreturn p.orElse(noisy)(2);",
            'Result<(int) -> int, String> p = b ? Ok(quiet) : Err("x");\nreturn p.orElse(noisy)(2);',
            "Array<(int) -> int> fs = [quiet, noisy];\nreturn fs[1](2);",
            "((int) -> int, int) pair = (noisy, 1);\nreturn pair[0](2);"
        ]:
            with self.subTest(body=body):
                self.check_both(body)

    def test_immutable_updates(self):
        for body in [
            "return new Map([(1, quiet)]).put(1, noisy).get(1).orElse(quiet)(2);",
            "return new Set([quiet]).add(noisy).toArray()[0](2);",
            "return new Set([quiet]).union(new Set([noisy])).toArray()[0](2);",
            "return new Box(quiet).with(item: noisy).item(2);",
            "return new Box(quiet).replace(noisy).item(2);",
            "return choose(quiet, noisy)(2);"
        ]:
            with self.subTest(body=body):
                self.check_both(body)

    def test_unknown_callback_stays_unknown(self):
        with self.assertRaisesRegex(StaticError, "UnknownCall"):
            Machine(DEFS + """int invoke(Option<(int) -> int> p) where {} {
                return p.orElse(quiet)(2);
            }""").run(check_only=True)
