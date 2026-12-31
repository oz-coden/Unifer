"""Immutable calendar, duration and path values and Unicode string operations."""
from datetime import date, datetime, time, timedelta, timezone
from pathlib import PurePosixPath
import re


CONSTRUCTORS = {
    "Date": ("int", "int", "int"), "Time": ("int", "int", "int"),
    "DateTime": ("Date", "Time"), "Duration": ("int",), "Path": ("String",),
}
VALUES = (date, time, timedelta, PurePosixPath)
METHODS = {
    "Date": {"year": ((), "int"), "month": ((), "int"), "day": ((), "int"),
             "plusDays": (("int",), "Date"), "daysUntil": (("Date",), "int")},
    "Time": {"hour": ((), "int"), "minute": ((), "int"), "second": ((), "int")},
    "DateTime": {"date": ((), "Date"), "time": ((), "Time"),
                 "plus": (("Duration",), "DateTime"), "until": (("DateTime",), "Duration")},
    "Duration": {"seconds": ((), "int"), "plus": (("Duration",), "Duration")},
    "Path": {"name": ((), "String"), "parent": ((), "Path"),
             "extension": ((), "String"), "join": (("String",), "Path")},
}
TEXT = {
    "padStart": (("int", "String"), "String"), "padEnd": (("int", "String"), "String"),
    "repeat": (("int",), "String"), "replaceFirst": (("String", "String"), "String"),
    "replaceRange": (("int", "int", "String"), "String"),
    "matches": (("String",), "bool"), "replaceRegex": (("String", "String"), "String"),
}
REGEX = ("matches", "findAll", "replaceRegex")
EFFECTS = {
    **dict.fromkeys(REGEX, "FormatError"),
    **dict.fromkeys(("Date", "Time", "Duration", "plusDays", "plus", "repeat", "padStart", "padEnd"), "DomainError"),
    "replaceRange": "IndexOutOfBounds", "exists": "FileRead", "list": "FileRead",
    "utcNow": "Clock", "assert": "AssertionError", "assertEqual": "AssertionError",
}


def construct(kind, args):
    from diagnostics import Fault
    try:
        if kind == "Duration":
            return timedelta(seconds=args[0])
        if kind == "DateTime":
            return datetime.combine(*args, tzinfo=timezone.utc)
        return {"Date": date, "Time": time, "Path": PurePosixPath}[kind](*args)
    except (OverflowError, ValueError) as exc:
        raise Fault("DomainError") from exc


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def invoke(vm, value, op, args, case):
    from diagnostics import Fault, Unsupported
    if op in ("exists", "list"):
        if vm.constant:
            raise Unsupported("file operations require a direct runtime call")
        return vm.text_files.inspect(op, str(value), case)
    try:
        if op == "join":
            return value / args[0]
        if op == "extension":
            return value.suffix
        if op in ("date", "time"):
            return getattr(value, op)()
        if op == "plusDays":
            return value + timedelta(days=args[0])
        if op == "plus":
            return value + args[0]
        if op == "daysUntil":
            return (args[0] - value).days
        if op == "until":
            return args[0] - value
        if op == "seconds":
            return value.days * 86400 + value.seconds
        if op in ("year", "month", "day", "hour", "minute", "second", "parent", "name"):
            return getattr(value, op)
    except (OverflowError, ValueError) as exc:
        raise Fault("DomainError") from exc
    raise Unsupported(f"unknown method {op}")


def text(s, op, args):
    from diagnostics import Fault
    if op in REGEX:
        try:
            pattern = re.compile(args[0])
            if op == "matches":
                return pattern.fullmatch(s) is not None
            if op == "findAll":
                return [m[0] for m in pattern.finditer(s)]
            return pattern.sub(lambda _: args[1], s)
        except (re.error, OverflowError, RecursionError) as exc:
            raise Fault("FormatError") from exc
    if op == "replaceFirst":
        return s.replace(*args, 1)
    if op == "replaceRange":
        start, end, replacement = args
        if not 0 <= start <= end <= len(s):
            raise Fault("IndexOutOfBounds")
        return s[:start] + replacement + s[end:]
    n = args[0]
    if n < 0 or (n * len(s) if op == "repeat" else n) > 4_194_304:
        raise Fault("DomainError")
    if op == "repeat":
        return s * n if s else ""
    fill = args[1]
    if not fill:
        raise Fault("DomainError")
    count, rest = divmod(max(0, n - len(s)), len(fill))
    padding = fill * count + fill[:rest]
    return padding + s if op == "padStart" else s + padding
