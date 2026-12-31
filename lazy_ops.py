"""Replayable lazy pipelines and bounded, ordered callback execution."""
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from threading import Lock

from diagnostics import Fault, Unsupported
from objects import Instance
from valueops import Case, Collection, Distinct, TupleValue


def _step(vm, kind, seed, fn):
    state = seed
    while True:
        if kind == "generate":
            yield state
            state = vm.call(fn, [(None, state)])
        else:
            pair = vm.call(fn, [(None, state)])
            if pair.tag == "None":
                return
            value, state = pair.fields[0].items
            yield value


def _stage(vm, source, op, arg):
    # Python's islice is limited to sys.maxsize. Unifer counts are arbitrary integers.
    if op == "take":
        for _ in range(arg):
            try:
                item = next(source)
            except StopIteration:
                return
            yield item
        return
    if op == "drop":
        for _ in range(arg):
            try:
                next(source)
            except StopIteration:
                return
        yield from source
        return
    for x in source:
        if op == "coerce":
            yield vm.coerce(x, arg)
            continue
        result = vm.call(arg, [(None, x)])
        if op == "map":
            yield result
        elif op == "flatMap":
            yield from result
        elif vm.boolean(result):
            yield x
        elif op == "takeWhile":
            return


@dataclass(frozen=True, eq=False)
class Pipeline:
    source: object
    kind: str = "lazy"
    step: object = None
    stages: tuple = ()
    item: object = None

    def __str__(self):
        return "<lazy>"

    def append(self, op, arg, item):
        if op in ("take", "drop") and arg < 0:
            raise Fault("DomainError")
        return Pipeline(self.source, self.kind, self.step, self.stages + ((op, arg),), item)

    def iterate(self, vm):
        if vm.constant:
            raise Unsupported("lazy iteration requires a runtime call")
        it = iter(self.source) if self.kind == "lazy" else _step(vm, self.kind, self.source, self.step)
        for op, arg in self.stages:
            it = _stage(vm, it, op, arg)
        return it

    def invoke(self, vm, op, args, item):
        if op == "toArray":
            return list(self.iterate(vm))
        if op == "first":
            for value in self.iterate(vm):
                return Case("Option", "Some", (value,))
            return Case("Option", "None", ())
        return self.append(op, args[0], item)


class _Identity:
    """Retain opaque values so a reused address can never hit an old entry."""
    def __init__(self, value):
        self.value = value

    def __hash__(self):
        return id(self.value)

    def __eq__(self, other):
        return self.value is other.value


def _key(x):
    # A callback can observe both numeric types and iteration order. For example,
    # two equal maps need not produce the same keys() array.
    if isinstance(x, (list, tuple)):
        return type(x), tuple(map(_key, x))
    if isinstance(x, TupleValue):
        return type(x), x.labels, _key(x.items)
    if isinstance(x, Instance):
        return type(x), x.kind, _key(tuple(x.fields.items()))
    if isinstance(x, Collection):
        return type(x), x.kind, _key(tuple(x.pairs))
    if isinstance(x, Case):
        return type(x), x.enum, x.tag, _key(x.fields)
    if isinstance(x, Distinct):
        return type(x), x.name, _key(x.value)
    if isinstance(x, float):
        return type(x), x.hex()
    if type(x) in (int, bool, str, type(None)):
        return type(x), x
    if isinstance(x, Decimal):
        return type(x), x.as_tuple()
    if isinstance(x, Fraction):
        return type(x), x
    return type(x), _Identity(x)


class Memo:
    def __init__(self, fn, capacity=256):
        if capacity <= 0:
            raise Fault("DomainError")
        self.fn, self.capacity = fn, capacity
        self.cache = OrderedDict()
        self.lock = Lock()

    def call(self, vm, args):
        key = tuple(_key(x) for _, x in args)
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
        # Do not hold the lock over recursive calls. Unsuccessful evaluations never enter the cache.
        value = vm.call(self.fn, args)
        with self.lock:
            self.cache[key] = value
            self.cache.move_to_end(key)
            if len(self.cache) > self.capacity:
                self.cache.popitem(last=False)
        return value


def _worker(vm):
    worker = copy(vm)
    worker.context = vm.context.copy()
    worker.objects = copy(vm.objects)
    worker.objects.vm = worker
    worker.in_parallel = True
    return worker


def _chunk(worker, op, callback, items, start, stop):
    out = []
    for i in range(start, stop):
        item = items[i]
        result = worker.call(callback, [(None, item)])
        if op == "parallelMap":
            out.append(result)
        elif worker.boolean(result):
            out.append(item)
    return out


def _process_chunk(machine_type, source, engine, optimize, debug, precision, op, name, items):
    # Dispatch and coercion tables are indexed by node identity. Rebuild them in the
    # child from the parent's checked source snapshot, never by reopening the file.
    worker = machine_type(source, debug, precision=precision, engine=engine, optimize=optimize)
    worker.in_parallel = True
    worker.run(check_only=True, suite=True)
    try:
        return _chunk(worker, op, worker.function(name), items, 0, len(items)), None
    except Fault as exc:
        return None, (worker.offset, exc)


def _can_spawn(vm, callback, items):
    if not getattr(vm, "use_processes", False) or not isinstance(callback, vm.function):
        return False
    if vm.project and (len(vm.project.paths) > 1 or vm.project.imports[vm.project.entry]
                       or vm.project.namespaces[vm.project.entry]):
        return False
    group = vm.groups.get(callback.name, ())
    if len(group) != 1 or callback.fixed or group[0].get("typeParams"):
        return False
    result = "".join(group[0].get("type").words())
    return (result in ("int", "nat", "bool", "String", "rat", "real", "f32", "f64")
            and all(type(x) in (int, str, bool) for x in items))


def _processes(vm, op, name, items, workers):
    from multiprocessing import get_context
    result = []
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn")) as pool:
        jobs = [pool.submit(_process_chunk, type(vm), vm.source, vm.engine, vm.optimize, vm.debug,
                            vm.context.prec, op, name, items[i * len(items) // workers:(i + 1) * len(items) // workers])
                for i in range(workers)]
        for job in jobs:
            part, error = job.result()
            if error:
                vm.offset, exc = error
                raise exc
            result.extend(part)
    return result


def parallel(vm, op, items, callback):
    """Use a fixed number of contiguous chunks. Observe failures in input order."""
    if vm.constant:
        raise Unsupported("parallel operations require a runtime call")
    if not items:
        return []
    workers = 1 if getattr(vm, "in_parallel", False) else min(4, len(items))

    if workers == 1:
        return _chunk(vm, op, callback, items, 0, len(items))
    if _can_spawn(vm, callback, items):
        return _processes(vm, op, callback.name, items, workers)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="unifer-parallel") as pool:
        tasks = []
        for i in range(workers):
            worker = _worker(vm)
            job = pool.submit(_chunk, worker, op, callback, items, i * len(items) // workers, (i + 1) * len(items) // workers)
            tasks.append((worker, job))
        result = []
        for worker, job in tasks:
            try:
                result.extend(job.result())
            except Exception:
                vm.offset = worker.offset
                raise
        return result
