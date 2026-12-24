"""``text``: letters as solids, from the packaged font (ADR-031). No CAD kernel."""

from __future__ import annotations

import pytest

from ptahcad.api import check_source
from ptahcad.geometry import font
from ptahcad.geometry.ir import Difference, Extrude, Shape, Union, bounding_box
from ptahcad.geometry.lower import LoweredPart, lower_program


def lower(expression: str, before: str = "") -> LoweredPart:
    result = check_source(f"{before}\npart p {{ geometry = {expression} }}", "t.ptah")
    assert result.ok, result.render()
    assert result.typed is not None
    (part,) = lower_program(result.typed)
    return part


def shape(expression: str, before: str = "") -> Shape:
    part = lower(expression, before)
    assert part.shape is not None, part.diagnostics
    return part.shape


def test_size_is_the_height_of_a_capital_and_the_line_is_centred() -> None:
    box = bounding_box(shape('text("HE", 10mm, 2mm)'))
    assert box.low == pytest.approx((-box.high[0], -5e-3, 0))
    assert box.high[1:] == pytest.approx((5e-3, 2e-3))
    assert box.high[0] > 5e-3


def test_every_digit_is_centred_on_its_ink() -> None:
    # A dial needs it: "1" is narrow, and centring its advance would shift it.
    for digit in "0123456789":
        box = bounding_box(shape(f'text("{digit}", 5mm, 1mm)'))
        assert box.low[0] == pytest.approx(-box.high[0]), digit
        assert box.high[1] == pytest.approx(2.5e-3, abs=0.1e-3), digit


def test_counters_are_holes_and_islands_are_kept() -> None:
    assert isinstance(shape('text("1", 5mm, 1mm)'), Extrude)
    for character, holes in {"0": 1, "8": 2, "R": 1}.items():
        letter = shape(f'text("{character}", 5mm, 1mm)')
        assert isinstance(letter, Difference), character
        assert len(letter.tools) == holes, character
    copyright_sign = shape('text("©", 5mm, 1mm)')  # a ring, and a C inside its hole
    assert isinstance(copyright_sign, Union)
    assert {type(s) for s in copyright_sign.shapes} == {Extrude, Difference}


def test_content_may_be_computed() -> None:
    digits = 'let digits = ["0", "1", "2", "3"]\nfn mark(k: Scalar, word: Text) -> Solid = '
    computed = shape('mark(3, "x")', digits + 'text(["a", word, "b", word][k], 5mm, 1mm)')
    assert computed == shape('text("x", 5mm, 1mm)')


def test_two_texts_are_joined() -> None:
    joined = shape('text(name("x"), 5mm, 1mm)', 'fn name(word: Text) -> Text = "a" + word')
    assert joined == shape('text("ax", 5mm, 1mm)')
    assert not check_source('part p { geometry = text("a" + 1, 5mm, 1mm) }', "t.ptah").ok


def test_accents_and_spaces() -> None:
    noel = shape('text("Noël", 5mm, 1mm)')
    assert isinstance(noel, Union)
    assert len(noel.shapes) == 6  # the diaeresis counts for two
    apart, together = (bounding_box(shape(f'text("{t}", 5mm, 1mm)')) for t in ("a b", "ab"))
    assert apart.high[0] > together.high[0]


@pytest.mark.parametrize(
    ("expression", "code"),
    [
        ('text("日", 5mm, 1mm)', "E_GEOM_GLYPH"),
        ('text("  ", 5mm, 1mm)', "E_GEOM_DEGENERATE"),
        ('text("", 5mm, 1mm)', "E_GEOM_DEGENERATE"),
        ('text("a", 0mm, 1mm)', "E_GEOM_NON_POSITIVE"),
        ('text("a", 5mm, -1mm)', "E_GEOM_NON_POSITIVE"),
    ],
)
def test_what_cannot_be_drawn_is_reported(expression: str, code: str) -> None:
    part = lower(expression)
    assert part.shape is None
    assert [d.code for d in part.diagnostics] == [code]


def test_content_must_be_a_text() -> None:
    result = check_source("part p { geometry = text(3, 5mm, 1mm) }", "t.ptah")
    assert not result.ok


def test_the_whole_font_can_be_laid_out() -> None:
    glyphs = font.glyphs()
    assert set("ABCXYZabcxyz0123456789éèêëàâäçîïôöùûüœæÉÀÇŒ«»’€?!.,;:-+°") <= glyphs.keys()
    strokes = font.layout("".join(glyphs))
    assert sum(1 + len(holes) for _, holes in strokes) == sum(
        len(glyph.outlines) for glyph in glyphs.values()
    )
