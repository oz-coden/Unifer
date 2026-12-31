"""Interactive front end using the same grammar and analysis as .uf files."""
import sys

from grammar.parser import Node, check, location, tokenize
from diagnostics import Fault, Unsupported
from taskhost import TaskScope
from diagnostics import StaticError

HELP = """Enter an expression, binding, function, class or enum.
:type EXPR     Show the inferred type without evaluating EXPR
:effects EXPR  Show possible effects without evaluating EXPR
:reset         Clear definitions and values
:cancel        Discard unfinished input
:quit          Exit (or send EOF)"""
CLOSE = {"(": ")", "[": "]", "{": "}"}


def pending(tokens):
    stack = []
    for word, kind, _ in tokens:
        if kind != "lit":
            continue
        if word in CLOSE:
            stack.append(CLOSE[word])
        elif word in CLOSE.values() and (not stack or stack.pop() != word):
            raise SyntaxError(f"unexpected {word}")
    return bool(stack)


def parse(source, tokens):
    # Only the outermost prompt entry can omit its final semicolon.
    last = tokens[-1][0]
    if last == "}":
        for rule in ("declaration", "statement"):
            try:
                return check(source, start=rule, tree=True)
            except SyntaxError:
                pass
    if last != ";":
        source += ";"
    if tokens[0][0] in ("public", "private", "protected", "internal", "package", "distinct", "type"):
        return check(source, start="declaration", tree=True)
    if any(word == "operator" for word, _, _ in tokens):
        return check(source, start="declaration", tree=True)
    return check(source, start="statement", tree=True)


class Session:
    def __init__(self, machine, debug=False, host=None):
        self.machine = machine
        self.debug = debug
        self.host = host
        self.reset()

    def reset(self):
        self.declarations = []
        self.values = {}

    def submit(self, source, tasks, query=None):
        tokens = tokenize(source)
        if not tokens:
            return
        entry = parse(source, tokens)
        expr = entry.get("expr")
        show = expr is not None and entry.parts[0] == expr
        if query and not show:
            raise SyntaxError(f"{query} requires an expression")
        if entry.kind == "statement" and (entry.parts[0] in ("return", "this")
                or entry.get("foreachStmt") and "return" in entry.words()):
            raise SyntaxError("expected an expression or declaration")
        declaration = entry if entry.kind == "declaration" else None
        binding = entry.get("binding") or entry.get("constant")
        if not declaration and (binding or entry.get("function")):
            declaration = Node("declaration", entry.parts, entry.offset)

        # Recheck the candidate against earlier declarations. Only the new entry
        # is evaluated, and its environment is published only after success.
        declarations = self.declarations + ([declaration] if declaration else [])
        vm = self.machine(source, self.debug, fetch_text=self.host)
        vm.tasks = tasks
        try:
            root = Node("program", declarations.copy(), 0)
            extra = None if declaration else entry
            checker = vm.resolve(root, extra, interactive=True)
            if not declaration:
                checker.check_type_uses(entry)
                if expr:
                    typ = checker.infer(expr, checker.globals)
                else:
                    checker.block(Node("block", [entry], 0), checker.globals.copy(), "void")
            analysis = vm.analyze(root, checker, extra)
            vm.globals.update(self.values)
            if declaration and not binding:
                self.declarations = declarations
                return
            analysis.callbacks = set()
            effects = analysis.visit(binding or entry, set())
            if query == ":type":
                return str(typ) if typ is not None else "?"
            if query == ":effects":
                return "{" + ", ".join(sorted(effects)) + "}"
            vm.require_host(effects, entry.offset)
            if binding:
                vm.bind(binding, vm.globals)
                self.values = {k: v for k, v in vm.globals.items() if k not in vm.tags}
                self.declarations = declarations
            elif expr:
                value = vm.expr(expr, vm.globals)
                if show and value is not None:
                    return value
            else:
                vm.block(Node("block", [entry], 0), vm.globals.copy())
        except (Unsupported, Fault) as error:
            category = "type error" if isinstance(error, StaticError) else "error"
            raise Unsupported(f"{location(source, vm.offset)} {category}: {error}") from error


def interact(machine, display, debug=False, host=None):
    session = Session(machine, debug, host)
    terminal = sys.stdin.isatty()
    if terminal:
        try:
            import readline  # noqa: F401 - enables line editing where available
        except ImportError:
            pass
        print("Unifer REPL  |  :help for commands")
    lines = []
    try:
        with TaskScope(host) as tasks:
            while True:
                try:
                    prompt = "... " if lines else "uf> "
                    line = input(prompt if terminal else "")
                    command = line.strip()
                    if command in (":q", ":quit"):
                        break
                    if command in (":reset", ":cancel"):
                        lines.clear()
                        if command == ":reset":
                            session.reset()
                        continue
                    if not lines and command == ":help":
                        print(HELP)
                        continue
                    lines.append(line)
                    source = "\n".join(lines).strip()
                    query = None
                    if source.startswith(":"):
                        pieces = source.split(None, 1)
                        if pieces[0] not in (":type", ":effects") or len(pieces) != 2:
                            raise SyntaxError("expected :type EXPR or :effects EXPR (see :help)")
                        query, source = pieces
                    tokens = tokenize(source)
                    if pending(tokens):
                        continue
                    lines.clear()
                    if not tokens or all(kind == "DOC" for _, kind, _ in tokens):
                        continue
                    result = session.submit(source, tasks, query)
                    if result is not None:
                        print(display(result))
                except EOFError:
                    if lines:
                        print("incomplete input", file=sys.stderr)
                        return 1
                    break
                except KeyboardInterrupt:
                    lines.clear()
                    print()
                except (SyntaxError, Unsupported, ArithmeticError, ValueError, TypeError,
                        LookupError, AttributeError, StopIteration, RecursionError) as error:
                    lines.clear()
                    print(error, file=sys.stderr)
    except Unsupported as error:
        print(error, file=sys.stderr)
        return 1
    return 0
