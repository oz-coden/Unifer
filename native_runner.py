"""Own compilation, process lifetime and scratch files for one native run."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace

from diagnostics import Unsupported


@contextmanager
def cancellation():
    # A signal may arrive during Popen, before the child handle exists. Record
    # it without unwinding until the spawning thread owns the handle.
    cancelled = SimpleNamespace(requested=False)
    previous = {}
    def request(signum, frame):
        cancelled.requested = True
    try:
        if os.name == "posix" and threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                previous[sig] = signal.signal(sig, request)
        yield cancelled
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def execute(command, folder, cancelled, **options):
    if cancelled.requested:
        return 130
    grouped = os.name == "posix"
    process = subprocess.Popen(command, cwd=folder, start_new_session=grouped, **options)
    try:
        while not cancelled.requested:
            try:
                return process.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                continue
        return 130
    finally:
        if process.returncode is None:
            # A compiler may have started an assembler or linker. Kill only
            # this invocation's private group, then reap before removing files.
            try:
                if grouped:
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
            process.wait()


def run(source, grants=None):
    flags = {"readText": "--allow-read", "writeText": "--allow-write"}
    options = []
    for (op, _), path in (grants or {}).items():
        options.extend([flags[op], str(path)])
    cc = next((p for name in ("cc", "gcc", "clang") if (p := shutil.which(name))), None)
    if cc is None:
        raise Unsupported("--run-native requires a C99 compiler and GMP")
    with cancellation() as cancelled, TemporaryDirectory() as folder:
        program = Path(folder, "program.c")
        exe = Path(folder, "program.exe")
        program.write_bytes(source.encode("utf-8"))
        command = [cc, "-std=c99", str(program), "-lgmp", "-o", str(exe)]
        return execute(command, folder, cancelled) or execute([str(exe), *options], folder, cancelled)
