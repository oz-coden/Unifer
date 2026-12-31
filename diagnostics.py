"""Failures visible to the program and diagnostics reported by the toolchain."""

class Fault(Exception):
    """A failure catchable by Unifer try."""


class Unsupported(Exception):
    pass


class StaticError(Unsupported):
    """A source error diagnosed before evaluation."""

    def __init__(self, message, *, evidence=()):
        super().__init__(message)
        self.evidence = evidence
