"""Whole-pipeline checks on the shipped examples (parse -> typed program)."""

import json
from pathlib import Path

import pytest

from ptahcad.api import check_file
from ptahcad.semantic import typed
from ptahcad.semantic.typed import TCall
from ptahcad.semantic.types import SOLID

pytestmark = pytest.mark.integration

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def test_case_1_plate_is_well_typed() -> None:
    result = check_file(EXAMPLES / "plate.ptah")
    assert result.diagnostics == ()
    program = result.typed
    assert program is not None
    assert [p.symbol.name for p in program.parameters] == [
        "width",
        "height",
        "thickness",
        "hole_diameter",
        "spacing",
    ]
    (part,) = program.parts
    assert part.geometry is not None
    assert part.geometry.type == SOLID
    assert isinstance(part.geometry, TCall)
    assert part.geometry.function == "difference"
    tools = part.geometry.argument("tools")
    assert isinstance(tools, tuple)
    assert len(tools) == 2


def test_case_2_has_one_unknown_one_requirement_one_objective() -> None:
    result = check_file(EXAMPLES / "plate_min_width.ptah")
    assert result.diagnostics == ()
    program = result.typed
    assert program is not None
    assert [u.symbol.name for u in program.unknowns] == ["width"]
    assert [c.kind.value for c in program.constraints] == ["require", "minimize"]
    (part,) = program.parts
    assert part.geometry is not None
    assert part.geometry.unknowns == {"width"}


def test_invalid_example_reports_all_errors() -> None:
    result = check_file(EXAMPLES / "invalid_units.ptah")
    assert [d.code for d in result.diagnostics] == [
        "E_EMPTY_DOMAIN",
        "E_DIMENSION_MISMATCH",
        "E_UNDEFINED_NAME",
    ]
    report = result.report()
    assert report["ok"] is False
    assert report["errors"] == 3


@pytest.mark.parametrize("name", ["plate.ptah", "plate_min_width.ptah", "invalid_units.ptah"])
def test_compilation_is_deterministic(name: str) -> None:
    first = check_file(EXAMPLES / name)
    second = check_file(EXAMPLES / name)
    assert json.dumps(first.report()) == json.dumps(second.report())
    if first.typed is not None and second.typed is not None:
        assert json.dumps(typed.to_json(first.typed)) == json.dumps(typed.to_json(second.typed))
