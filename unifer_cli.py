"""Check, execute and compile Unifer source files and packages."""
import argparse
from pathlib import Path
import sys

from effect_flow import diagnostic, listing
from diagnostics import Fault, Unsupported, StaticError
from modules import ModuleError, SYNTAX
from packages import PackageError, command
from taskhost import fixture_host, https_host
from valueops import TextFiles
import numeric
import npm_bridge


def check_api(machine, args, current):
    """Report both verdicts before the caller may build from this same API."""
    import library_api
    import consumer_api
    if args.check_api is None and args.previous_lib is None:
        sys.stdout.buffer.write(library_api.encode(current).encode("utf-8"))
        return
    if args.previous_lib is not None:
        import consumer_delta
        report = consumer_delta.check_update(machine, current, args.previous_lib, args.consumer,
                                             precision=args.precision, locked=args.locked,
                                             new_only=args.new_only, baseline=args.check_api)
    else:
        report = library_api.compare(library_api.load(args.check_api), current)
    if args.consumer is not None and args.previous_lib is None:
        consumer = machine.from_file(args.consumer, args.debug, precision=args.precision,
                                     buffers=machine.project.original)
        report["consumer"] = consumer_api.inspect(consumer, machine.project, locked=args.locked)
    if args.api_json:
        output = library_api.encode(report)
    else:
        lines = list(library_api.describe(report, machine))
        if args.consumer is not None:
            lines.extend(consumer_api.describe(report["consumer"]))
        output = "\n".join(lines) + "\n"
    sys.stdout.buffer.write(output.encode("utf-8"))
    sys.stdout.buffer.flush()
    if (not report["compatible"] or (args.consumer is not None and not report["consumer"]["ok"])
            or (args.previous_lib is not None and not report["consumer"]["comparison"]["previousComplete"])):
        sys.exit(1)


def main(Machine, display):
    if sys.argv[1:2] in (["add"], ["remove"], ["install"]):
        sys.argv.insert(1, "pkg")
    if sys.argv[1:2] == ["fmt"]:
        from formatter import command as format_command
        sys.exit(format_command(sys.argv[2:]))
    if sys.argv[1:2] == ["pkg"]:
        try:
            command(sys.argv[2:], Machine)
        except (PackageError, OSError, ValueError, SyntaxError, Unsupported, RuntimeError) as exc:
            sys.exit(str(exc))
        sys.exit(0)
    cli = argparse.ArgumentParser(description=__doc__, epilog="Packages: unifer.py pkg --help. Formatting: unifer.py fmt --help")
    cli.add_argument("--precision", type=int, default=numeric.DEFAULT_PRECISION, help="real significant digits (1..10000, default 34)")
    cli.add_argument("--npm-bindings", action="append", type=Path, default=[], metavar="FILE",
                     help="enable an explicitly trusted npm profile for this file (repeatable)")
    cli.add_argument("--locked", action="store_true", help="require matching unifer.lock.json")
    cli.add_argument("file", type=Path, nargs="?", help="Unifer file (default: interactive session)")
    cli.add_argument("--repl", action="store_true", help="start an interactive session")
    cli.add_argument("--engine", choices=("ir", "ast"), default="ir",
                     help="execute checked expression IR (default) or use the tree walker")
    cli.add_argument("--parallel-processes", action="store_true",
                     help="use worker processes for eligible scalar parallel calls in a single file")
    cli.add_argument("--no-opt", action="store_true", help="disable expression IR optimizations")
    exports = cli.add_mutually_exclusive_group()
    exports.add_argument("--build-lib", type=Path, metavar="DIR",
                         help="build an npm library from unifer.json (with --check: validate without writing)")
    exports.add_argument("--emit-api", dest="target", action="store_const", const="api",
                         help="write a public library API snapshot to stdout")
    cli.add_argument("--check-api", type=Path, metavar="BASELINE",
                     help="check against a snapshot or npm package before an optional --build-lib")
    cli.add_argument("--consumer", type=Path, metavar="APP",
                     help="also check the Unifer application importing this library with pkg:")
    cli.add_argument("--previous-lib", type=Path, metavar="OLD",
                     help="compare the same --consumer against old and current library sources")
    cli.add_argument("--new-only", action="store_true",
                     help="show only newly observed consumer issues (requires --previous-lib)")
    cli.add_argument("--api-json", action="store_true", help="print the --check-api report as JSON")
    exports.add_argument("--emit-ir-json", dest="target", action="store_const", const="json",
                         help="export standalone int/bool IR as JSON")
    exports.add_argument("--emit-c", dest="target", action="store_const", const="c",
                         help="emit a standalone C99 source file using GMP")
    exports.add_argument("--run-native", dest="target", action="store_const", const="run-native",
                         help="compile with the local C99 compiler and GMP, then run")
    exports.add_argument("--run-js", dest="target", action="store_const", const="run-js",
                         help="run generated JavaScript with Node.js and trusted local dependencies")
    for target, description in (("web-ir-json", "Web IR JSON"), ("ts", "TypeScript module"), ("js", "ES2020 module"),
                                ("html", "offline browser runner including entry source")):
        exports.add_argument("--emit-" + target, dest="target", action="store_const", const=target,
                             help="export checked program as " + description)
    cli.add_argument("--emit-ir", action="store_true", help="list checked expression IR without running main")
    cli.add_argument("--effects", action="store_true", help="show inferred body effects without running")
    cli.add_argument("--explain-effects", action="store_true",
                     help="trace inferred effects and failures handled by try to source locations")
    cli.add_argument("--check", action="store_true", help="check without running")
    cli.add_argument("--debug", action="store_true", help="evaluate where debug")
    runners = cli.add_mutually_exclusive_group()
    runners.add_argument("--test", action="store_true", help="run entry-file test_* functions")
    runners.add_argument("--bench", type=int, metavar="N", help="time N calls to each bench_* function")
    cli.add_argument("--allow-list", type=Path, action="append", default=[], help="allow directory names only")
    cli.add_argument("--allow-read", type=Path, action="append", default=[], help="allow readText by base name")
    cli.add_argument("--allow-write", type=Path, action="append", default=[], help="allow writeText to create a new file by base name")
    hosts = cli.add_mutually_exclusive_group()
    hosts.add_argument("--responses", type=Path, help="read URL responses from a JSON file without network access")
    hosts.add_argument("--allow-url", action="append", help="allow GET of this exact HTTPS URL (repeatable)")
    args = cli.parse_args()
    args.effects = args.effects or args.explain_effects
    comparing = args.check_api is not None or args.previous_lib is not None
    if args.new_only and args.previous_lib is None:
        cli.error("--new-only requires --previous-lib")
    if args.previous_lib is not None and args.consumer is None:
        cli.error("--previous-lib requires --consumer")
    if args.consumer is not None and not comparing:
        cli.error("--consumer requires --check-api")
    if args.api_json and (not comparing or args.build_lib is not None):
        cli.error("--api-json requires --check-api or --previous-lib without --build-lib")
    if comparing:
        if args.target:
            cli.error("--check-api can only be combined with --build-lib")
        args.target = "api"
    if args.build_lib is not None or args.target == "api":
        args.target = args.target or "library"
        if args.responses or args.allow_url or args.allow_list or args.allow_read or args.allow_write:
            cli.error("library inspection and builds do not take host grants")
    suite = args.test or args.bench is not None
    if suite and (not args.file or args.target or args.emit_ir or args.check or args.effects):
        cli.error("test and benchmark modes require a file and no other action")
    if args.bench is not None and args.bench < 1:
        cli.error("--bench needs a positive iteration count")
    if not 1 <= args.precision <= 10000:
        cli.error("--precision must be between 1 and 10000")
    if args.npm_bindings and not args.file:
        cli.error("--npm-bindings requires a file")
    try:
        npm = npm_bridge.Registry(args.npm_bindings) if args.npm_bindings else npm_bridge.DEFAULT
    except (OSError, ValueError, RecursionError) as exc:
        cli.error(str(exc))
    if args.repl and args.file:
        cli.error("--repl does not take a file")
    if args.target in ("run-native", "run-js") and args.check:
        cli.error(f"--{args.target} cannot be combined with --check")
    if args.target in ("run-native", "c") and (args.allow_list or args.allow_url or args.responses):
        cli.error("native output does not support directory or network grants")
    if args.target == "c" and (args.allow_read or args.allow_write):
        cli.error("pass --allow-read and --allow-write when running the compiled executable")
    if args.target and (args.emit_ir or args.effects or args.engine != "ir" or not args.file):
        cli.error("code export requires a file, the ir engine and no other listing")
    if args.emit_ir and (not args.file or args.engine != "ir"):
        cli.error("--emit-ir requires a file and the ir engine")
    if not args.file and (args.check or args.effects):
        cli.error("--check, --effects and --explain-effects require a file")
    try:
        host = (fixture_host(args.responses) if args.responses else
                https_host(args.allow_url) if args.allow_url else None)
    except (ValueError, OSError) as exc:
        cli.error(str(exc))
    if args.file is None:
        if args.parallel_processes:
            cli.error("--parallel-processes requires a source file")
        if args.locked:
            cli.error("--locked requires a package")
        if args.allow_read or args.allow_write or args.allow_list:
            cli.error("file grants require a source file")
        from repl import interact
        from functools import partial
        sys.exit(interact(partial(Machine, precision=args.precision, engine=args.engine, optimize=not args.no_opt), display, args.debug, host))
    try:
        if args.target in ("js", "ts", "html", "run-js", "web-ir-json"):
            if args.target == "run-js" and (args.allow_url or args.allow_read or args.allow_write or args.allow_list):
                cli.error("--run-js supports --responses and explicit JS hosts only")
            # Compilation checks types without granting ambient host authority.
            if host is None:
                def host(url):
                    raise Fault("PermissionDenied")
        machine = Machine.from_file(args.file, args.debug, fetch_text=host, precision=args.precision, engine=args.engine, optimize=not args.no_opt, npm=npm)
        machine.use_processes = args.parallel_processes
        npm = machine.project.npm
        graph = machine.project.packages
        npm_root = machine.project.entry.parent
        if args.locked:
            if not machine.project.packages:
                cli.error("--locked requires a package")
            machine.project.packages.verify(machine.project)
        try:
            machine.text_files = TextFiles(args.allow_read, args.allow_write, args.allow_list)
        except ValueError as exc:
            cli.error(str(exc))
        if suite:
            machine.run(check_only=True, suite=True)
            sys.exit(0 if machine.run_suite(args.bench) else 1)
        if args.target in ("api", "library") or (machine.project.library and args.target in ("ts", "js")):
            import npm_library
            machine.prepare()
            description = None
            if args.target == "api":
                description = npm_library.describe(machine)
                try:
                    check_api(machine, args, description[0]["unifer"]["api"])
                except PackageError as exc:
                    cli.error(str(exc))
                if args.build_lib is None:
                    return
            if args.build_lib is not None:
                npm_library.build(machine, args.build_lib, check_only=args.check, description=description)
            else:
                _, source = npm_library.prepare(machine, typed=args.target == "ts")
                sys.stdout.buffer.write((source + "\n").encode("utf-8"))
            return
        if args.effects and not (args.check or args.emit_ir):
            machine.inspect_effects()
        else:
            machine.run(args.check or args.emit_ir or args.target is not None)
        if args.target:
            import json
            import scalar_ir
            target = "native" if args.target in ("c", "run-native") else "scalar" if args.target == "json" else "web"
            program = scalar_ir.lower(machine, target)
            if graph and graph.npm and args.target in ("run-js", "html"):
                import npm_project
                if not args.locked:
                    npm_project.installed(graph.root, graph.npm)
                npm_root = npm_project.location(graph.root)
            if args.target in ("c", "run-native"):
                import native_c
                output = native_c.emit(program)
                if args.target == "run-native":
                    try:
                        sys.exit(native_c.run(output, machine.text_files.grants))
                    except OSError as exc:
                        sys.exit(f"native execution failed: {exc}")
            elif args.target in ("json", "web-ir-json"):
                output = json.dumps(program, indent=2)
            else:
                import ir_ts
                if args.target == "html":
                    params = [[p.parts[1] for p in f.get("parameters").all("parameter")]
                              for item in program["functions"][:program["public"]]
                              for f in [machine.functions[item["name"]]]]
                    output = ir_ts.html(program, machine.project.original[machine.project.entry], params,
                                        npm_root=npm_root, npm=npm)
                elif args.target == "run-js":
                    import subprocess
                    source = ir_ts.emit(program, typed=False, npm=npm)
                    if args.responses:
                        fixture = json.dumps(args.responses.read_text(encoding="utf-8"))
                        source += f"\nconst responses = JSON.parse({fixture});\n"
                        source += "await run(undefined,{fetchText: url => responses[url]});\n"
                    else:
                        source += "\nawait run();\n"
                    proc = subprocess.run(["node", "--input-type=module"], cwd=npm_root,
                                          input=source.encode("utf-8"))
                    sys.exit(proc.returncode)
                else:
                    output = ir_ts.emit(program, typed=args.target == "ts", npm=npm)
            sys.stdout.buffer.write((output + "\n").encode("utf-8"))
        if args.emit_ir:
            for line in machine.ir_listing():
                print(line)
        if args.effects:
            position = machine.project.describe if args.explain_effects else None
            for line in listing(machine.effect_reports, position):
                print(line)
    except (PackageError, ModuleError) as exc:
        sys.exit(str(exc))
    except SyntaxError as exc:
        match = SYNTAX.match(str(exc))
        if match:
            at = sum(len(x)+1 for x in machine.source.split('\n')[:int(match[1])-1]) + int(match[2])-1
            sys.exit(f"{machine.project.describe(at)}: {match[3]}")
        sys.exit(f"{args.file}: {exc}")
    except (OSError, UnicodeError) as exc:
        sys.exit(f"{args.file}: {exc}")
    except StaticError as exc:
        message = diagnostic(exc, machine.project.describe)
        sys.exit(f"{machine.project.describe(machine.offset)}: type error: {message}")
    except Unsupported as exc:
        sys.exit(f"{machine.project.describe(machine.offset)}: unsupported or invalid: {exc}")
    except (Fault, ArithmeticError, ValueError, TypeError, LookupError,
            AttributeError, StopIteration, RecursionError) as exc:
        sys.exit(f"{machine.project.describe(machine.offset)}: {exc}")
