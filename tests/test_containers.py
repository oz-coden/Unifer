"""Nominal type substitution and the standard Option and Result cases."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unifer import Machine, Unsupported

BOX = """class Box<T>(public T value) {
    public T get() = value;
    public Self replace(T v) = this.with(value: v);
    public Box<U> map<U>((T) -> U f) where {effectOf(f)} = new Box<U>(f(value));
}
"""
EITHER = "enum Either<L, R> { Left(L left), Right(R right) }\n"


def main(body):
    return "void main() {\n" + body + "\n}"


def output(source):
    with redirect_stdout(StringIO()) as out:
        Machine(source).run()
    return out.getvalue().splitlines()


class Containers(unittest.TestCase):
    def reject(self, src, reason):
        with self.assertRaisesRegex(Unsupported, reason):
            Machine(src).run(check_only=True)

    def test_program(self):
        source = (ROOT / "examples/containers.uf").read_text(encoding="utf-8")
        self.assertEqual(output(source), ["3.5", "0", "3.5"])

    def test_box_map(self):
        self.assertEqual(output(BOX + main('''
            auto x = new Box(41);
            Box<String> y = x.map(n => $"answer={n + 1}");
            println(y.get());
            println(x.replace(2).value);
            println(x.get());
        ''')), ["answer=42", "2", "41"])

    def test_box_types(self):
        for line in ['auto b = new Box<int>("a");', 'String s = new Box(2).get();',
                     'auto b = new Box(2).replace(false);', 'auto b = new Box(1).with(value: "a");',
                     'Box<rat> b = new Box<int>(2);', 'String s = new Box(1).value;']:
            with self.subTest(line=line):
                self.reject(BOX + main(line), "expected")

    def test_arity(self):
        for line in ['auto b = new Box<int, String>(1);', 'Box b = new Box(2);',
                     'Option<int, int> f() = None;', 'Result<int> f() = Ok(1);',
                     'auto r = Some<int, int>(1);']:
            src = line if 'f()' in line else main(line)
            self.reject(BOX + src, 'type arguments')
        self.reject(BOX + main('auto b = new Box<Unknown>(1);'), 'unknown type argument')
        self.reject('enum Bad<T, T> { Empty }', 'duplicate')
        self.reject(BOX + 'class Other extends Box<int, String>(0) {}', 'type arguments')

    def test_custom_enum(self):
        src = EITHER + '''T choose<T>(Either<T, T> e) = match (e) {
            Left(x) => x, Right(y) => y
        };
        void main() {
            Either<int, int> a = Right(7);
            println(choose(a));
            println(choose(Left<int, int>(9)));
        }'''
        self.assertEqual(output(src), ["7", "9"])
        self.reject(EITHER + main('Either<int, String> x = Right(3);'), 'expected Either')

    def test_optional(self):
        self.assertEqual(output(main('''
            Option<int> n = None;
            println(n.orElse(8));
            println(None<int>().orElse(5));
            println(Some(3).orElse(9));
            println(None == None());
        ''')), ["8", "5", "3", "true"])
        self.reject(main('Option<int> n = Some(false);'), 'expected Option')
        self.reject(main('println(Some(true).orElse(0));'), 'expected bool')

    def test_result(self):
        src = '''String show(Result<rat, Failure> r) = match (r) {
            Ok(x) => $"ok={x}", Err(e) => $"error={e}"
        };
        void main() {
            println(show(try (3 / 2)));
            println(show(try (1 / 0)));
            Result<int, String> r = Err("bad");
            println(match (r) { Ok(_) => "ok", Err(e) => e });
            println(Ok<int, String>(4).orElse(7));
        }'''
        self.assertEqual(output(src), ["ok=1.5", "error=DivisionByZero", "bad", "4"])
        self.reject(main('Result<int, String> r = try (1 / 0);'), 'expected Result')

    def test_exhaustive(self):
        self.reject(main('println(match (Some(2)) { Some(v) => v });'), 'missing None')
        self.assertEqual(output(main('println(match (try 1) { Ok(v) => v });')), ["1"])
        self.reject(main('println(match (try (1 // 0)) { Ok(v) => v });'), 'missing Err')
        self.reject(main('println(match (Some(1)) { Ok(v) => v, _ => 0 });'), 'unknown Option')
        self.reject(main('println(match (try 1) { Ok(v) => v, Err(_) => false });'), 'incompatible')

    def test_effects(self):
        src = BOX + '''int noisy(int x) {
            println(x);
            return x;
        }
        Box<int> transform(Box<int> x) where {} = x.map(noisy);
        '''
        self.reject(src, 'Console')

    def test_try_await(self):
        src = main('''auto response = try await fetchText("x");
            println(match (response) { Ok(text) => text, Err(_) => "offline" });''')
        vm = Machine(src, fetch_text=lambda _: "online")
        with redirect_stdout(StringIO()) as out:
            vm.run()
        self.assertEqual(out.getvalue(), "online\n")
        self.assertEqual(vm.effects["main"], ["Console", "Network"])


if __name__ == "__main__":
    unittest.main()
