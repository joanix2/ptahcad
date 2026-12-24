"""Shared helpers for compiler tests."""

from __future__ import annotations

from ptahcad.api import CompileResult, check_source
from ptahcad.diagnostics import Diagnostic, Severity


def compile_ok(source: str) -> CompileResult:
    result = check_source(source, "test.ptah")
    errors = [d for d in result.diagnostics if d.severity is Severity.ERROR]
    assert not errors, "\n".join(d.render(source) for d in errors)
    return result


def codes(source: str) -> list[str]:
    return [d.code for d in check_source(source, "test.ptah").diagnostics]


def errors(source: str) -> list[Diagnostic]:
    found = check_source(source, "test.ptah").diagnostics
    return [d for d in found if d.severity is Severity.ERROR]


def only_error(source: str) -> Diagnostic:
    found = errors(source)
    assert len(found) == 1, [d.render(source) for d in found]
    return found[0]
