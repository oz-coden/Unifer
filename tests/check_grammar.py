"""Run syntax checks against the shared Unifer grammar."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from grammar.parser import ROOT, RULES, check
from modules import Project
from npm_bridge import DEFAULT, Registry


def regression():
    valid = [
        "real x() = 1f + 0.1f + 1.0;",
        "rat x() = 1r + 0.1r;",
        "f32 x() = 1f32;",
        "f64 x() = 1.0f64;",
        'int cost(int n) = store::price(n);',
        'math::Point make() = new math::Point(1, 2);',
        'int value() = lib::utils::identity<int>(5);',
        'bool test(State s) = match (s) { ui::Open => true, ui::Closed => false };',
        "V operator *(V v, int k) = v;",
        "class V { public V operator +(V other) = other;\n}",
        'interface Sized { int size();\n bool empty() = size() == 0;\n}',
        'sealed abstract class A<T> implements I<T>, J permits B { abstract T get();\n}',
        'class B extends A<int>() { override int get() = 1;\n}',
        "Array<Array<int, 2>> grid() = [[1, 2]];",
        "Result<int, A | B> f() = try read();",
        "int f(int x) = x >> 2;",
        "autoFn compose() = f >> g;",
        "bool between(int x) = 0 < x < 10;",
        "typeOf(x) copy() = x;",
        "U apply<T, U>((T) -> U f, T x) where {effectOf(f)} = f(x);",
        "void f() { auto x = new(3);\nauto g = add(1, _);\n_ = g(4);\n}",
        "int f() = match (x) { Some(y) if y > 0 => y, _ => 0 };",
        "int f() where {} { return 1;\n}",
        "int f() where debug return >= 0 = 2 ** -3 ** 2;",
        'String f() = "; //"; a comment',
        "int f() = 7 // 2;",
        "int f() = a ? b : c ? d : e;",
        "class C { private int n = 1 where n > 0;\n}",
        "void f() { auto a = [...b, ...c];\ng(...a);\n}",
        "void f() { int g(int a) = a;\n_ = g(0);\n}",
        "int f() = 1; 日本語のコメント @",
        "int f() = 1;; old spelling",
        "; comment\nint f() = 1\n  ; between lines\n + 2;",
        "bool f() = a <= b < c <= d;",
        "bool f() = a > b >= c > d;",
        "int g() = f<T>(x);",
        "int g() = f < T > (x);",
        "int g() = f<Array<int>>(x);",
        "int g() = a.f<T, U>(x, y);",
        "int g() = outer(f<A, B>(x));",
        "int g() = a < b >> (c);",
        ';; example\n;; @param x value\nint f(int x) = x; ordinary',
        'int f() = 1;; ordinary',
        'String s() = "{x};";',
        r'String s() = $"\\ \{x\} {a + b};";',
        'String s() = $"{f(";", 1)}";',
        'String s() = $"{match (x) { A => 1, B => 2 }}";',
        'String s() = $"{f($"inner {x}")}";',
        'String s() = String.format("{1}: {0}", a, b);',
        'const int n = twice(3);',
        'bool ok(int n) = n in 0..limit - 1;',
        'void f() {\n foreach (int i in 1..3) {\n print(i);\n }\n}',
        'int f() = g(1, y: 2, z: 3);',
        'void f() {\n auto k = new Knight(strength: 20);\n}',
        'void f() {\n auto g = f(x: _, y: 2);\n}',
    ]
    invalid = [
        "real bad() = 1ff;", "rat bad() = 0.1rr;", "real bad() = 1.0f128;",
        'int f() = util::();',
        'int util::f() = 1;',
        'int f() = util::::value;',
        'int f() = ::value;',
        "V operator @(V a, V b) = a;",
        "V operator ==(V a, V b) = a;",
        'class C implements {}',
        'sealed class A permits {}',
        'class B extends A, C {}',
        "int f() = 1", "int f() { return 1; }",
        "int f() = a > > b;", "Array<Array<int> f() = [];",
        "void f() { where x > 0;\n}", "int f() where {IO,} = 1;",
        "int f() where {} where {} = 1;", "int f() = return;",
        "int f() = 2 ** ;", "void f() { auto (x,) = pair;\n}",
        "int f() = match (x) { _ -> 0 };", "int f() = 1.;",
        "int f() = 1;\ngarbage", "int f() = 1;\n@",
        "bool f() = a < b > c;", "bool f() = a >= b < c;",
        "bool f() = a < b <= c >= d;", "bool f() = a > b > c <= d;",
        "int g() = f<>(x);", "int f() = 1\n; comment",
        "void f() { foreach (int x in xs) print(x);\n}",
        "void f() { auto a = ;\n}", "void f() {",
        ';; orphan',
        'String s() = $"{}";',
        'String s() = $"{x";',
        'String s() = $"x}";',
        'String s() = $"{a + }";',
        'String s() = $"not closed;',
        'int f() = g(x: 1, 2);',
        'int f() = g(x: );',
        'const int n;',
        'bool ok() = x in 1..2..3;',
    ]
    if check("void f() {\n attack(); heal();\n}") != check("void f() {\n attack();\n}"):
        raise AssertionError("text after semicolon was tokenized")
    for source in valid:
        check(source)
    for source in invalid:
        try:
            check(source)
        except SyntaxError:
            continue
        raise AssertionError(f"unexpected acceptance: {source}")
    print(f"{len(RULES)} rules, {len(valid)} positive and {len(invalid)} negative cases passed")


if __name__ == "__main__":
    paths = list(map(Path, sys.argv[1:])) or sorted((ROOT / "examples").rglob("*.uf")) + sorted((ROOT / "stdlib").glob("*.uf"))
    for path in paths:
        try:
            npm = DEFAULT
            if path.resolve() == ROOT / "examples/npm/custom.uf":
                npm = Registry([path.with_name("change-case.json")])
            if path.resolve() == ROOT / "examples/npm/interop/main.uf":
                npm = Registry([path.with_name("bindings.json")])
            print(path.name, check(Project(path, npm=npm).source), "tokens")
        except (SyntaxError, ValueError) as exc:
            raise SystemExit(f"{path}: {exc}") from exc
    if not sys.argv[1:]:
        regression()
