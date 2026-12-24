"""Physical dimensions, the unit table and canonical (SI) conversion.

A :class:`Dimension` is a vector of rational exponents over the base dimensions
length, mass, time, plane angle, electric current (ADR-025) and temperature
(ADR-033). Angle is a base dimension on purpose: it makes ``1mm + 1deg`` a static
error (ADR-009). Canonical internal units are SI (m, kg, s, rad, A, K); a
temperature is counted from 0 °C, so that ``degC`` and ``K`` are the same step.
Conversions are exact rationals except for units that involve pi (degrees), whose
factor is tracked symbolically as a power of pi.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

BASE_NAMES = ("L", "M", "T", "A", "I", "K")  # length, mass, time, angle, current, temperature


@dataclass(frozen=True, slots=True, order=True)
class Dimension:
    exponents: tuple[Fraction, ...]  # one per base dimension, in the order of BASE_NAMES

    @staticmethod
    def of(
        length: int | Fraction = 0,
        mass: int | Fraction = 0,
        time: int | Fraction = 0,
        angle: int | Fraction = 0,
        current: int | Fraction = 0,
        *,
        temperature: int | Fraction = 0,
    ) -> Dimension:
        base = (length, mass, time, angle, current, temperature)
        return Dimension(tuple(Fraction(e) for e in base))

    def __mul__(self, other: Dimension) -> Dimension:
        pairs = zip(self.exponents, other.exponents, strict=True)
        return Dimension(tuple(a + b for a, b in pairs))

    def __truediv__(self, other: Dimension) -> Dimension:
        pairs = zip(self.exponents, other.exponents, strict=True)
        return Dimension(tuple(a - b for a, b in pairs))

    def __pow__(self, power: Fraction) -> Dimension:
        return Dimension(tuple(e * power for e in self.exponents))

    @property
    def is_dimensionless(self) -> bool:
        return all(e == 0 for e in self.exponents)

    def name(self) -> str:
        """The conventional type name when one exists, else the exponent form."""
        named = _NAME_BY_DIMENSION.get(self)
        return named if named is not None else self.formula()

    def formula(self) -> str:
        if self.is_dimensionless:
            return "1"
        parts = []
        for base, exp in zip(BASE_NAMES, self.exponents, strict=True):
            if exp == 0:
                continue
            parts.append(base if exp == 1 else f"{base}^{exp}")
        return "·".join(parts)


DIMENSIONLESS = Dimension.of()
LENGTH = Dimension.of(length=1)
MASS = Dimension.of(mass=1)
TIME = Dimension.of(time=1)
ANGLE = Dimension.of(angle=1)
AREA = LENGTH * LENGTH
VOLUME = AREA * LENGTH
FORCE = MASS * LENGTH / (TIME * TIME)
TORQUE = FORCE * LENGTH  # Same dimension as energy: the type system cannot tell them apart.
PRESSURE = FORCE / AREA
DENSITY = MASS / VOLUME
# Electricity (ADR-025): current is a base dimension, the rest follow from it.
CURRENT = Dimension.of(current=1)
ENERGY = TORQUE
POWER = ENERGY / TIME
CHARGE = CURRENT * TIME
VOLTAGE = POWER / CURRENT
RESISTANCE = VOLTAGE / CURRENT
CAPACITANCE = CHARGE / VOLTAGE
INDUCTANCE = VOLTAGE * TIME / CURRENT
FREQUENCY = DIMENSIONLESS / TIME
TEMPERATURE = Dimension.of(temperature=1)

# Type names usable in declarations (``unknown w: Length``).
DIMENSION_TYPES: dict[str, Dimension] = {
    "Scalar": DIMENSIONLESS,
    "Length": LENGTH,
    "Area": AREA,
    "Volume": VOLUME,
    "Mass": MASS,
    "Angle": ANGLE,
    "Time": TIME,
    "Force": FORCE,
    "Torque": TORQUE,
    "Pressure": PRESSURE,
    "Density": DENSITY,
    "Current": CURRENT,
    "Voltage": VOLTAGE,
    "Resistance": RESISTANCE,
    "Capacitance": CAPACITANCE,
    "Inductance": INDUCTANCE,
    "Power": POWER,
    "Charge": CHARGE,
    "Frequency": FREQUENCY,
    "Temperature": TEMPERATURE,
    "Energy": ENERGY,  # the same type as Torque
}
_NAME_BY_DIMENSION = {dim: name for name, dim in DIMENSION_TYPES.items() if name != "Energy"}


@dataclass(frozen=True, slots=True)
class Scale:
    """Conversion factor to SI: ``rational * pi**pi_power``."""

    rational: Fraction
    pi_power: int = 0

    def __mul__(self, other: Scale) -> Scale:
        return Scale(self.rational * other.rational, self.pi_power + other.pi_power)

    def __truediv__(self, other: Scale) -> Scale:
        return Scale(self.rational / other.rational, self.pi_power - other.pi_power)

    def __pow__(self, power: int) -> Scale:
        return Scale(self.rational**power, self.pi_power * power)

    @property
    def is_rational(self) -> bool:
        return self.pi_power == 0


@dataclass(frozen=True, slots=True)
class Unit:
    symbol: str
    dimension: Dimension
    scale: Scale


def _u(symbol: str, dimension: Dimension, rational: Fraction | int, pi_power: int = 0) -> Unit:
    return Unit(symbol, dimension, Scale(Fraction(rational), pi_power))


_ATOMS: tuple[Unit, ...] = (
    _u("m", LENGTH, 1),
    _u("cm", LENGTH, Fraction(1, 100)),
    _u("mm", LENGTH, Fraction(1, 1000)),
    _u("um", LENGTH, Fraction(1, 1_000_000)),
    _u("µm", LENGTH, Fraction(1, 1_000_000)),
    _u("km", LENGTH, 1000),
    _u("in", LENGTH, Fraction(254, 10_000)),
    _u("kg", MASS, 1),
    _u("g", MASS, Fraction(1, 1000)),
    _u("mg", MASS, Fraction(1, 1_000_000)),
    _u("s", TIME, 1),
    _u("ms", TIME, Fraction(1, 1000)),
    _u("min", TIME, 60),
    _u("rad", ANGLE, 1),
    _u("deg", ANGLE, Fraction(1, 180), pi_power=1),
    _u("N", FORCE, 1),
    _u("mN", FORCE, Fraction(1, 1000)),
    _u("kN", FORCE, 1000),
    _u("Nm", TORQUE, 1),
    _u("Ncm", TORQUE, Fraction(1, 100)),
    _u("mNm", TORQUE, Fraction(1, 1000)),
    _u("Pa", PRESSURE, 1),
    _u("kPa", PRESSURE, 1000),
    _u("MPa", PRESSURE, 1_000_000),
    _u("GPa", PRESSURE, 1_000_000_000),
    _u("us", TIME, Fraction(1, 1_000_000)),
    _u("µs", TIME, Fraction(1, 1_000_000)),
    _u("ns", TIME, Fraction(1, 1_000_000_000)),
    _u("h", TIME, 3600),
    # Electricity (ADR-025).
    _u("A", CURRENT, 1),
    _u("mA", CURRENT, Fraction(1, 1000)),
    _u("uA", CURRENT, Fraction(1, 1_000_000)),
    _u("µA", CURRENT, Fraction(1, 1_000_000)),
    _u("nA", CURRENT, Fraction(1, 1_000_000_000)),
    _u("V", VOLTAGE, 1),
    _u("mV", VOLTAGE, Fraction(1, 1000)),
    _u("kV", VOLTAGE, 1000),
    _u("ohm", RESISTANCE, 1),
    _u("mohm", RESISTANCE, Fraction(1, 1000)),
    _u("kohm", RESISTANCE, 1000),
    _u("Mohm", RESISTANCE, 1_000_000),
    _u("Ω", RESISTANCE, 1),
    _u("kΩ", RESISTANCE, 1000),
    _u("MΩ", RESISTANCE, 1_000_000),
    _u("F", CAPACITANCE, 1),
    _u("mF", CAPACITANCE, Fraction(1, 1000)),
    _u("uF", CAPACITANCE, Fraction(1, 1_000_000)),
    _u("µF", CAPACITANCE, Fraction(1, 1_000_000)),
    _u("nF", CAPACITANCE, Fraction(1, 1_000_000_000)),
    _u("pF", CAPACITANCE, Fraction(1, 1_000_000_000_000)),
    _u("H", INDUCTANCE, 1),
    _u("mH", INDUCTANCE, Fraction(1, 1000)),
    _u("uH", INDUCTANCE, Fraction(1, 1_000_000)),
    _u("µH", INDUCTANCE, Fraction(1, 1_000_000)),
    _u("nH", INDUCTANCE, Fraction(1, 1_000_000_000)),
    _u("J", ENERGY, 1),
    _u("Wh", ENERGY, 3600),
    _u("W", POWER, 1),
    _u("mW", POWER, Fraction(1, 1000)),
    _u("uW", POWER, Fraction(1, 1_000_000)),
    _u("C", CHARGE, 1),
    _u("mAh", CHARGE, Fraction(36, 10)),
    _u("Ah", CHARGE, 3600),
    _u("Hz", FREQUENCY, 1),
    _u("kHz", FREQUENCY, 1000),
    _u("MHz", FREQUENCY, 1_000_000),
    # Temperature, counted from 0 °C (ADR-033).
    _u("K", TEMPERATURE, 1),
    _u("degC", TEMPERATURE, 1),
)
UNIT_ATOMS: dict[str, Unit] = {u.symbol: u for u in _ATOMS}

# Grammar of a unit suffix: atom[^int] optionally followed by /atom[^int].
_UNIT_RE = re.compile(r"^([^\W\d_]+)(?:\^(-?\d+))?(?:/([^\W\d_]+)(?:\^(-?\d+))?)?$")


class UnknownUnitError(ValueError):
    pass


def parse_unit(text: str) -> Unit:
    """Resolve a unit suffix such as ``mm``, ``deg``, ``kg/m^3`` or ``m^2``."""
    match = _UNIT_RE.match(text)
    if match is None:
        raise UnknownUnitError(text)
    num, num_exp, den, den_exp = match.groups()
    unit = _power(_atom(num, text), int(num_exp) if num_exp else 1)
    if den is not None:
        denominator = _power(_atom(den, text), int(den_exp) if den_exp else 1)
        unit = Unit(text, unit.dimension / denominator.dimension, unit.scale / denominator.scale)
    return Unit(text, unit.dimension, unit.scale)


def _atom(symbol: str, whole: str) -> Unit:
    try:
        return UNIT_ATOMS[symbol]
    except KeyError:
        raise UnknownUnitError(whole) from None


def _power(unit: Unit, power: int) -> Unit:
    return Unit(unit.symbol, unit.dimension ** Fraction(power), unit.scale**power)


def known_unit_symbols() -> list[str]:
    return sorted(UNIT_ATOMS)
