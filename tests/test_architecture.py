"""Invariants of the interpreter, shared IR, and portable distribution."""
import ast
from contextlib import redirect_stdout
from io import StringIO
from graphlib import TopologicalSorter
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "extension/runtime" if (ROOT / "extension/runtime").exists() else ROOT
sys.path.insert(0, str(CORE))
from intrinsics import ARRAY_OPS, BUILTIN_HINTS, SIGNATURES, query_hint
from library_ops import FUNCTIONS
from type_model import Applied
from unifer import Machine, StaticError
from diagnostics import Unsupported
import scalar_ir
import typed_ops


def dependencies(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.If) and isinstance(n.test, ast.Name) and n.test.id == "TYPE_CHECKING":
            n.body = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            yield from (a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            yield n.module


class Architecture(unittest.TestCase):
    def test_import_boundaries(self):
        paths = {p.stem: p for p in CORE.glob("*.py")}
        paths["grammar.parser"] = CORE / "grammar/parser.py"
        if CORE != ROOT:
            paths.update({p.stem: p for p in (ROOT / "extension").glob("*.py")})
        graph = {n: set(dependencies(p)).intersection(paths) for n, p in paths.items()}
        list(TopologicalSorter(graph).static_order())
        emitters = {"ir_ts", "web_runtime", "web_std", "native_c", "native_runner", "ir_c"}
        seen = set()
        def check(n):
            if n in seen:
                return
            seen.add(n)
            self.assertNotIn(n, emitters | {"unifer", "web_ops"})
            for dep in graph[n]:
                check(dep)
        self.assertFalse(graph["ir_types"] & {"typed_ops", "lowering", "ir_ts", "npm_bridge"})
        self.assertNotIn("typed_ops", graph["ir_conversions"])
        for name in ("ir_schema", "ir_types", "typed_ops", "lowering", "scalar_ir", "frontend", "type_model"):
            check(name)

    def test_embedded_scalar_verifier(self):
        shared = (CORE / "ir_schema.py").read_text(encoding="utf-8")
        standalone = (CORE / "ir_c.py").read_text(encoding="utf-8")
        self.assertEqual(standalone[standalone.index("FORMAT ="):standalone.index("def signature(")].strip(),
                         shared[shared.index("FORMAT ="):].strip())

    def test_standard_operations(self):
        self.assertEqual(set(SIGNATURES), set(FUNCTIONS) - {"generate", "unfold", "memoize"})
        for name in ("map", "sumOf"):
            self.assertIn(name, ARRAY_OPS)
            self.assertIn(name, typed_ops.CALLBACKS)
            self.assertIn(name + "(", query_hint(name, Applied("array", "int")))
        self.assertIn("abs", typed_ops.STANDARD)
        self.assertIn("abs(", BUILTIN_HINTS["abs"])

    def test_sealed_analysis(self):
        vm = Machine("rat widen(int x) = x;\nvoid main() {\nprintln(widen(1));\n}")
        vm.run(check_only=True)
        for table in (vm.checked.coercions, vm.checked.type_arguments, vm.checked.tail_sites):
            with self.assertRaises(TypeError):
                table[0] = None

        with self.assertRaises(AttributeError):
            vm.checked.coercions = {}
        self.assertIsInstance(vm.checked.case_types["Some"], tuple)

    def test_export_requires_expression_plans(self):
        vm = Machine("void main() {\nprintln(1);\n}", engine="ast")
        vm.run(check_only=True)
        for target in ("scalar", "typed", "web", "native"):
            with self.subTest(target=target), self.assertRaisesRegex(Unsupported, 'engine="ir"'):
                scalar_ir.lower(vm, target)

    def test_repeated_analysis(self):
        source = """class Box(public rat x) {}
void main() {
    println(new Box(1).x === 1r);
}"""
        for engine in ("ast", "ir"):
            vm = Machine(source, engine=engine, precision=19)
            grants = vm.text_files
            vm.run(check_only=True)
            previous = vm.checked
            self.assertTrue(previous.coercions)
            with redirect_stdout(StringIO()) as out:
                vm.run()
                vm.run()
            self.assertEqual(out.getvalue(), "true\ntrue\n")
            self.assertEqual(vm.context.prec, 19)
            self.assertIs(vm.text_files, grants)
            self.assertIsNot(previous, vm.checked)
            self.assertTrue(previous.coercions)
            vm.source = 'void main() {\nint x = false;\n}'
            with self.assertRaises(StaticError):
                vm.run(check_only=True)
            vm.source = "void main() {}"
            vm.run(check_only=True)
            self.assertFalse(vm.checked.coercions)
            self.assertNotIn("Box", vm.objects.decls)
