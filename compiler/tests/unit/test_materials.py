"""Milestone 5: the ``material`` item of parts and components."""

from __future__ import annotations

import pytest

from ptahcad.api import check_source
from ptahcad.semantic.typed import TPart
from ptahcad.sim.mass import material_of


def _part(source: str) -> tuple[object, TPart]:
    result = check_source(source, "t.ptah")
    assert result.ok, result.render()
    assert result.typed is not None
    return result.typed, result.typed.parts[0]


@pytest.mark.parametrize(
    ("material", "expected"),
    [
        ("PLA", ("density", 1240.0)),
        ("ALUMINIUM", ("density", 2700.0)),
        ("density(1.1g/cm^3)", ("density", 1100.0)),
        ("lumped(9g)", ("lumped", 0.009)),
        ("m", ("density", 1270.0)),
    ],
)
def test_material_values(material: str, expected: tuple[str, float]) -> None:
    program, part = _part(f"let m = PETG\ncomponent p {{\n  material = {material}\n}}")
    assert material_of(program, part) == pytest.approx(expected)  # type: ignore[arg-type]


def test_material_is_optional() -> None:
    program, part = _part("part p { geometry = box(1mm, 1mm, 1mm) }")
    assert part.material is None
    assert material_of(program, part) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("material = PLA\n  material = ABS", "E_DUPLICATE_MATERIAL"),
        ("material = 3mm", "E_TYPE_MISMATCH"),
        ("material = density(3mm)", "E_DIMENSION_MISMATCH"),
        ("material = lumped(w * 1kg / 1mm)", "E_MATERIAL_NOT_CONSTANT"),
    ],
)
def test_material_errors(body: str, code: str) -> None:
    source = f"unknown w: Length in [1mm, 2mm]\nrequire w >= 1mm\ncomponent p {{\n  {body}\n}}"
    result = check_source(source, "t.ptah")
    assert code in [d.code for d in result.diagnostics], result.render()


def test_material_is_a_keyword() -> None:
    result = check_source("let material = 1", "t.ptah")
    assert not result.ok
