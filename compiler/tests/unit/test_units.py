from fractions import Fraction

import pytest

from ptahcad.units import (
    ANGLE,
    CURRENT,
    DENSITY,
    DIMENSIONLESS,
    FORCE,
    LENGTH,
    POWER,
    PRESSURE,
    TIME,
    TORQUE,
    VOLTAGE,
    VOLUME,
    Dimension,
    UnknownUnitError,
    parse_unit,
)


@pytest.mark.parametrize(
    ("text", "dimension", "rational", "pi_power"),
    [
        ("mm", LENGTH, Fraction(1, 1000), 0),
        ("m", LENGTH, Fraction(1), 0),
        ("in", LENGTH, Fraction(254, 10_000), 0),
        ("deg", ANGLE, Fraction(1, 180), 1),
        ("rad", ANGLE, Fraction(1), 0),
        ("mm^3", VOLUME, Fraction(1, 10**9), 0),
        ("kg/m^3", DENSITY, Fraction(1), 0),
        ("g/cm^3", DENSITY, Fraction(1000), 0),
        ("N", FORCE, Fraction(1), 0),
        ("Ncm", TORQUE, Fraction(1, 100), 0),
        ("MPa", PRESSURE, Fraction(10**6), 0),
        ("V", VOLTAGE, Fraction(1), 0),
        ("mAh", CURRENT * TIME, Fraction(18, 5), 0),
        ("Wh", TORQUE, Fraction(3600), 0),
        ("mA", CURRENT, Fraction(1, 1000), 0),
    ],
)
def test_unit_table(text: str, dimension: Dimension, rational: Fraction, pi_power: int) -> None:
    unit = parse_unit(text)
    assert unit.dimension == dimension
    assert unit.scale.rational == rational
    assert unit.scale.pi_power == pi_power


@pytest.mark.parametrize("text", ["furlong", "mm^", "m/", "kg/m/s", "", "2mm"])
def test_unknown_units_are_rejected(text: str) -> None:
    with pytest.raises(UnknownUnitError):
        parse_unit(text)


def test_derived_dimensions() -> None:
    assert Dimension.of(length=1, mass=1, time=-2) == FORCE
    assert PRESSURE * VOLUME == TORQUE  # energy and torque share a dimension
    assert (LENGTH / LENGTH).is_dimensionless
    assert LENGTH ** Fraction(2) == LENGTH * LENGTH


def test_dimension_names() -> None:
    assert LENGTH.name() == "Length"
    assert DIMENSIONLESS.name() == "Scalar"
    assert (LENGTH ** Fraction(1, 2)).name() == "L^1/2"
    assert (LENGTH * ANGLE).name() == "L·A"
    assert Dimension.of().formula() == "1"


def test_angle_is_not_dimensionless() -> None:
    assert ANGLE != DIMENSIONLESS


def test_electrical_dimensions() -> None:
    assert VOLTAGE * CURRENT == POWER
    assert VOLTAGE * (CURRENT * TIME) == TORQUE  # a battery holds an energy
    assert POWER.name() == "Power"
    assert TORQUE.name() == "Torque"  # "Energy" is accepted as a type, shown as Torque
