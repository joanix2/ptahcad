"""What an order costs (ADR-033): the sums of the house, the post and the taxes, by hand."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ptahcad.electronics import stock
from ptahcad.electronics.job import job_of
from ptahcad.electronics.price import Delivery, delivery_of, finish, joints, price
from ptahcad.electronics.rules import Fab, fab_of
from ptahcad.pcb.footprints import Pad
from ptahcad.pcb.make import BoardModel
from tests.unit.test_electronics import model, pads_of, part, source

FEES = {
    "boards": 4.0,
    "TIN": 2.0,
    "GOLD": 18.0,
    "setup": 8.0,
    "stencil": 1.5,
    "confirm": 0.5,
    "joint": 0.01,
    "loading": 3.0,
    "hand": 3.5,
    "hand joint": 0.1,
}
HOME = Delivery("Here", "€", 1.25, "Post", 10.0, 9.0, vat=0.2, duty=3.0, handling=2.0, limit=150.0)
# J1 is soldered by hand and C2 is not always on the machine.
KNOWN = stock.Stock(
    {
        "C1": part("C1", price=0.5),
        "C2": part("C2", price=1.0, basic=False),
        "C3": part("C3", price=0.1),
    }
)


def house(m: BoardModel, **changes: object) -> Fab:
    given = {
        "prices": tuple(FEES.items()),
        "finishes": (("TIN", 0.5), ("GOLD", 0.3)),
        "batch": 5.0,
        "fewest": 2.0,
        **changes,
    }
    return replace(fab_of(m), **given)  # type: ignore[arg-type]


def drilled(m: BoardModel) -> dict[str, tuple[Pad, ...]]:
    pads = pads_of(m)
    return {**pads, "J1": tuple(replace(p, through=True) for p in pads["J1"])}


def test_the_sums_of_the_house() -> None:
    m = model(source())
    pads = drilled(m)
    assert joints(m, pads) == (4 + 2, 2)
    five = price(m, pads, house(m), KNOWN, boards=5)
    assert five is not None
    assert five.parts == pytest.approx(5 * 1.6)
    assert five.bare == pytest.approx(4 + 2)
    assert five.assembly == pytest.approx(8 + 1.5 + 0.5 + 3 + 5 * (6 * 0.01 + 2 * 0.1) + 3.5)
    assert five.total == pytest.approx(five.factory)
    assert five.money == "$"
    six = price(m, pads, house(m), KNOWN, boards=6)
    assert six is not None
    assert six.bare == pytest.approx(2 * five.bare)  # a second batch


def test_the_post_the_customs_and_the_taxes() -> None:
    m = model(source())
    pads = drilled(m)
    two = price(m, pads, house(m), KNOWN, boards=2, delivery=HOME)
    assert two is not None
    assert two.customs == pytest.approx(5 * 1.25)
    assert two.total == pytest.approx((two.factory + 10 + 5 * 1.25) * 1.2 / 1.25)
    assert two.money == "€"
    assert not two.over
    assert two.to_json()["total"] == round(two.total, 2)
    # Goods worth more pay other duties: nothing is made up, and the price says so.
    dear = price(m, pads, house(m), KNOWN, boards=2, delivery=replace(HOME, limit=10.0))
    assert dear is not None
    assert dear.over
    assert dear.customs == 0.0


def test_the_finish_suits_the_closest_pins() -> None:
    m = model(source())
    assert finish(m, house(m)) == "TIN"
    close = model(source().replace("SOIC-8_3.9x4.9mm_P1.27mm", "QFN-56_7x7mm_P0.4mm"))
    assert finish(close, house(close)) == "GOLD"
    gold = price(close, drilled(close), house(close), KNOWN, boards=5)
    assert gold is not None
    assert gold.bare == pytest.approx(4 + 18)
    closer = model(source().replace("SOIC-8_3.9x4.9mm_P1.27mm", "QFN-56_7x7mm_P0.2mm"))
    assert finish(closer, house(closer)) == "GOLD"  # the best it has
    assert finish(m, house(m, finishes=())) == ""


def test_no_price_is_made_up() -> None:
    m = model(source())
    assert price(m, drilled(m), house(m, prices=()), KNOWN, boards=5) is None
    below = model(source().replace("(4mm, 3.4mm))", '(4mm, 3.4mm), side = "bottom")'))
    assert {c.side for c in below.chips} == {"top", "bottom"}
    assert price(below, drilled(below), house(below), KNOWN, boards=5) is None


def test_the_library_gives_a_house_and_a_place() -> None:
    text = source().replace(
        "import pcb.fab as fab", "import pcb.fab as fab\nimport pcb.delivery as delivery"
    )
    text = text.replace(
        "    fab = fab.jlcpcb(2)", "    fab = fab.jlcpcb(2)\n    delivery = delivery.france()"
    )
    m = model(text)
    sent = delivery_of(m.delivery)
    assert sent is not None
    assert (sent.country, sent.money) == ("France", "€")
    assert sent.vat == pytest.approx(0.2)
    fab = job_of(m).fab
    assert (fab.batch, fab.fewest) == (5, 2)
    assert set(FEES) - {"TIN", "GOLD"} <= {name for name, _ in fab.prices}
    assert {name for name, _ in fab.finishes} <= {name for name, _ in fab.prices}
    assert delivery_of(model(source()).delivery) is None
    more = model(text.replace("fab.jlcpcb(2)", "fab.jlcpcb(4)"))
    assert dict(fab_of(more).prices)["boards"] > dict(fab.prices)["boards"]
    # A price that changes does not ask for a new drawing of the board.
    assert repr(replace(fab, prices=())) == repr(fab)
