"""Regression tests for the independent A7 verification of milestone 1 (B1-B10)."""

import time
from pathlib import Path

import pytest

from ptahcad.cli import main
from ptahcad.semantic.checker import MAX_DEFINITION_DEPTH
from tests.support import codes, compile_ok, only_error


@pytest.mark.parametrize("literal", ["1e3", "1.5E2", "2e-3", "1E+3"])
def test_b1_scientific_numbers_without_unit(literal: str) -> None:
    compile_ok(f"let x = {literal}")


def test_b1_exponent_versus_unit() -> None:
    assert codes("let x = 1e3mm + 2mm") == []
    assert codes("let x = 2em") == ["E_UNKNOWN_UNIT"]
    assert codes("assert 1mm^0.5 * 1mm^0.5 == 1mm") == []


@pytest.mark.parametrize(
    "source",
    ["letx = 1", "requirex > 0mm", "assertion: 1 < 2", "let let = 1", "let true = 2", "let in = 3"],
)
def test_b2_keywords_are_whole_words_and_reserved(source: str) -> None:
    assert codes(source) == ["E_SYNTAX_UNEXPECTED_TOKEN"]


def test_b2_reserved_keyword_hint() -> None:
    assert "reserved keyword" in (only_error("let weight = 2").hint or "")


def test_b3_long_definition_chains_are_limited_not_crashing() -> None:
    n = 4 * MAX_DEFINITION_DEPTH
    source = "\n".join(f"let a{i} = a{i + 1}" for i in range(n)) + f"\nlet a{n} = 1"
    assert codes(source) == ["E_LIMIT_NESTING"]
    ok = "\n".join(f"let a{i} = a{i + 1}" for i in range(MAX_DEFINITION_DEPTH - 2))
    compile_ok(ok + f"\nlet a{MAX_DEFINITION_DEPTH - 2} = 1")


@pytest.mark.parametrize(
    "source",
    ["let a = 2^10000.5", "let a = 1e400deg", "assert 1e400mm > pi*1mm", "let a = sin(1e400rad)"],
)
def test_b4_overflow_is_a_diagnostic(source: str) -> None:
    assert codes(source) == ["E_NUMERIC_OVERFLOW"]


@pytest.mark.parametrize("source", ["let a = 10^(10^8)", "let a = 1e100000000m"])
def test_b5_tiny_inputs_are_cheap(source: str) -> None:
    start = time.perf_counter()
    assert len(codes(source)) == 1
    assert time.perf_counter() - start < 2.0


def test_b6_tolerance_is_relative_only() -> None:
    assert codes("assert pi*1um^3 > 0m^3") == []
    assert codes("assert 1e-16deg > 0deg") == []
    assert codes("assert pi*1um^3 != 2*pi*1um^3") == []
    assert codes("assert 0.1 * pi + 0.2 * pi == 0.3 * pi") == []


def test_b7_no_duplicate_or_cascading_diagnostics() -> None:
    assert codes("param p: Length = 1mm in [1mm/0, 2mm]") == ["E_DIVISION_BY_ZERO"]
    assert codes("let a = 2mm^(1/0)") == ["E_DIVISION_BY_ZERO"]


def test_b7_exponent_cannot_depend_on_parameters() -> None:
    d = only_error("param n: Scalar = 2\nlet a = 1mm^n")
    assert d.code == "E_INVALID_EXPONENT"


def test_b9_non_utf8_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.ptah"
    bad.write_bytes(b"let a = \xff\xfe")
    assert main(["check", str(bad)]) == 2


def test_bom_is_ignored(tmp_path: Path) -> None:
    f = tmp_path / "bom.ptah"
    f.write_bytes("﻿let a = 1mm".encode())
    assert main(["check", str(f)]) == 0


def test_b10_messages() -> None:
    d = only_error("let a = difference(tools = box(1mm, 1mm, 1mm))")
    assert "cannot be passed by name" in d.message
    assert "monotone" in only_error("assert 1 != 2 != 1").message
    assert only_error("assert true < false").message == "operator '<' needs quantities, got Bool"
    assert only_error("let a = atan2(1mm, 1deg)").message.count("atan2") == 1
    assert codes("prefer 1mm > 2mm") == ["W_CONSTANT_PREFERENCE"]
    assert "unterminated block comment" in (only_error("let a = 1 /* x").hint or "")


def test_unused_unknown_means_unreachable() -> None:
    assert codes("unknown u: Length in [1mm, 2mm]\nlet x = u") == ["W_UNUSED_UNKNOWN"]
    assert codes("unknown u: Length in [1mm, 2mm]\npart p { geometry = sphere(u) }") == []


def test_long_tokens_are_truncated_in_messages() -> None:
    d = only_error("let a = 1 " + "x" * 10_000)
    assert len(d.message) < 400
