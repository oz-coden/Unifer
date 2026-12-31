"""Build the portable scalar or extended typed program before target code generation."""
from diagnostics import Unsupported
from class_ir import lower_classes, needs_specialization
from ir_schema import FORMAT, validate
from lowering import Lower
import npm_bridge
import numeric
import typed_ops


def export(vm, *, web=False):
    """Compatibility API. New clients can use lower() with a target name."""
    return lower(vm, "web" if web else "scalar")


def lower(vm, target="typed", *, exports=()):
    if target not in ("scalar", "typed", "web", "native", "library"):
        raise ValueError(f"unknown IR target {target}")
    if vm.engine != "ir":
        raise Unsupported('IR export requires a Machine with engine="ir"')
    extended = target != "scalar"
    library = target == "library"
    if library != bool(exports):
        raise ValueError("explicit exports are required only for a library")
    conflicts = vm.functions.keys() & {"println", "abs", "min", "max", "int", "String"}
    if library and conflicts:
        raise Unsupported(f"library function conflicts with built-in {min(conflicts)}")
    if not library and ("main" not in vm.functions or conflicts):
        raise Unsupported("IR requires main and non-conflicting function names")
    if not extended and (vm.objects.decls or vm.aliases or vm.constants or any(len(g) != 1 for g in vm.groups.values())):
        raise Unsupported("scalar IR requires main and simple top-level functions")
    ids = {name: i for i, name in enumerate(vm.functions)}
    extra = [] if extended else None
    if extended:
        # Overload resolution is static. Compile each selected signature on
        # demand, keeping the public JS namespace unambiguous.
        concrete = [n for n, f in vm.functions.items()
                    if not needs_specialization(f) and len(vm.groups[n]) == 1 and not n.startswith("operator ")]
        ids = {name: i for i, name in enumerate(exports if library else concrete)}
        if library:
            if len(ids) != len(exports) or ids.keys() - set(concrete) or "main" in ids:
                raise Unsupported("library requires distinct, concrete export functions")
        elif "main" not in ids:
            raise Unsupported("typed IR requires a concrete main")
        functions, classes = lower_classes(vm, ids, extra, set(concrete) if library else None)
        program = dict(format=typed_ops.FORMAT, public=len(ids),
                       functions=functions + extra, classes=classes)
        if not library:
            program["entry"] = ids["main"]
        if vm.context.prec != numeric.DEFAULT_PRECISION:
            program["precision"] = vm.context.prec
        validate(program, extension=typed_ops.dialect(program, npm_bridge.for_vm(vm)), library=library)
        if target in ("web", "library"):
            typed_ops.async_functions(program["functions"], npm_bridge.for_vm(vm))
        return program
    functions = [Lower(vm, ids, fn).lower(fn) for fn in vm.functions.values()]
    program = dict(format=FORMAT, entry=ids["main"], functions=functions)
    validate(program)
    return program
