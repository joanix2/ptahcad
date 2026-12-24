"""The cone primitive: typing, lowering and volume."""

from __future__ import annotations

import math

from ptahcad.api import check_source
from ptahcad.geometry.ir import Cone, primitive_volume


def test_cone_volume_is_frustum() -> None:
    v = primitive_volume(Cone(10, 5, 30))
    assert v is not None
    assert math.isclose(float(v), math.pi * 30 * (100 + 50 + 25) / 3)


def test_cone_typechecks() -> None:
    result = check_source(
        "part p { geometry = cone(radius1 = 10mm, radius2 = 0mm, height = 20mm) }"
    )
    assert result.ok, result.render()
