"""Nominal dispatch, inherited contracts and generic base projections."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unifer import Machine, Unsupported

SAMPLE = (ROOT / "examples/dispatch.uf").read_text(encoding="utf-8")
BOX = """class Box<T>(public T value) {
    public T get() = value;
    public T echo(T x) = x;
}
class Wrap<U>(U item) extends Box<U>(item) {}
class Num extends Wrap<int>(3) {}
T read<T>(Box<T> b) = b.get();
"""


def main(body):
    return 'void main() {\n' + body + '\n}'


def output(src):
    with redirect_stdout(StringIO()) as buf:
        Machine(src).run()
    return buf.getvalue().splitlines()


class Dispatch(unittest.TestCase):
    def reject(self, source, reason):
        with self.assertRaisesRegex(Unsupported, reason):
            Machine(source).run(check_only=True)

    def test_sample(self):
        self.assertEqual(output(SAMPLE), ["[Award]", "42"])

    def test_nominal(self):
        src = """interface Has {
            int get();
        }
        class Same {
            int get() = 1;
        }
        """
        self.reject(src + main("Has h = new Same();"), "expected Has")
        self.reject(src + "class Missing implements Has {}", "must implement get")
        self.reject(src + "class Bad extends Has {}", "implements")
        self.reject(src + "class Bad implements Same {}", "interface")

    def test_abstract(self):
        src = """abstract class Base {
            abstract int count();
        }
        """
        self.reject(src + main("_ = new Base();"), "instantiate")
        self.reject("interface I {}\n" + main("_ = new I();"), "instantiate")
        self.reject(src + "class Bad extends Base {}", "must implement")
        self.reject(src + "class Bad extends Base {\n int count() = super.count();\n}", "abstract")
        self.reject("interface Bad {\n int x;\n}", "public methods")
        self.reject("abstract class A {\n abstract int f() = 5;\n}", "body")

    def test_sealed(self):
        src = "sealed interface Tag permits A {}\nclass A implements Tag {}\n"
        self.reject(src + "class B implements Tag {}", "not permitted")
        self.reject("sealed class Base permits Ghost {}", "unknown permitted")
        self.reject("sealed class Base permits Bad {} class Bad {}", "directly")
        self.reject("sealed class Base permits A, A {} class A extends Base {}", "duplicate")
        self.reject("class Base permits A {}", "requires sealed")
        self.assertEqual(output(src + "class B extends A {}\n" + main("Tag t = new B();\nprintln(t);")), ["<B>"])

    def test_defaults(self):
        src = """interface A {
            int get() = 1;
        }
        interface B {
            int get() = 2;
        }
        """
        self.reject(src + "class C implements A, B {}", "conflicting")
        self.assertEqual(output(src + """class C implements A, B {
            override int get() = 3;
        }
        void main() {
            A a = new C();
            B b = new C();
            println(a.get() + b.get());
        }"""), ["6"])

    def test_generic_inheritance(self):
        self.assertEqual(output(BOX + main('''Box<int> a = new Num();
            println(a.get());
            println(read(new Num()));
            println(new Wrap("ok").value);
            println(new Num().with(value: 8).get());
        ''')), ["3", "3", "ok", "8"])
        for line in ('Box<bool> a = new Num();', 'String s = new Num().value;',
                     'auto x = new Num().echo(false);', 'auto x = new Num().with(value: false);'):
            self.reject(BOX + main(line), "expected")
        self.reject(BOX + 'class Wrong extends Box<int>(false) {}', "expected int")

    def test_generic_interface(self):
        src = """interface Identity<T> {
            T echo(T x);
            T twice(T x) = echo(echo(x));
        }
        class Ints implements Identity<int> {
            override int echo(int x) = x + 1;
        }
        """
        self.assertEqual(output(src + main("Identity<int> a = new Ints();\nprintln(a.twice(3));")), ["5"])
        self.reject(src.replace("int echo(int", "int echo(bool"), "parameters")
        self.reject(src.replace("int echo(int", "bool echo(int"), "override return")
        self.reject(src + main("Identity<String> a = new Ints();"), "expected Identity")

    def test_effect_union(self):
        src = """interface Reader {
            int read();
        }
        class Quiet implements Reader {
            int read() = 0;
        }
        class Loud implements Reader {
            int read() {
                println(1);
                return 1;
            }
        }
        int via(Reader r) = r.read();
        """
        vm = Machine(src)
        vm.run(True)
        self.assertEqual(vm.effects["via"], ["Console"])
        self.assertEqual(vm.effects["Quiet.read"], [])
        self.reject(src.replace("via(Reader r)", "via(Reader r) where {}"), "Console")
        self.reject(src.replace("int read();", "int read() where {};"), "Loud.read.*Console")

    def test_contracts(self):
        src = """interface Rule {
            int f(int x) where x > 0 where return > 0;
        }
        class Bad implements Rule {
            int f(int x) = 0;
        }
        """
        self.assertEqual(output(src + main("""Rule r = new Bad();
            println(try r.f(0));
            println(try r.f(1));""")),
            ["Err(PreconditionViolation)", "Err(PostconditionViolation)"])
        self.reject(src.replace("f(int x) = 0", "f(int x) where x > 2 = 0"), "preconditions")


if __name__ == "__main__":
    unittest.main()
