"""Built-in functions and constants with their static signatures.

Geometric built-ins are only *typed* here. Their meaning is given by the
Geometry IR and its backends (milestone 2); this module never imports one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction

from ptahcad.semantic.types import (
    BOOL,
    MATERIAL,
    PROFILE,
    SOLID,
    TEXT,
    EdgeType,
    InterfaceType,
    ListType,
    PointType,
    ProfileType,
    QuantityType,
    SketchType,
    SolidType,
    TextType,
    TupleType,
    Type,
)
from ptahcad.units import ANGLE, DENSITY, DIMENSIONLESS, LENGTH, MASS, Dimension

Bound = Mapping[str, Type | tuple[Type, ...]]


class SignatureError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ParamSpec:
    name: str
    expected: str
    accepts: Callable[[Type], bool]
    dimension: Dimension | None = None  # set when a specific dimension is expected
    default: str | None = None  # name of a built-in constant
    variadic: bool = False
    min_count: int = 0
    optional: bool = False  # may be left out, with no default value bound


@dataclass(frozen=True, slots=True)
class Builtin:
    name: str
    params: tuple[ParamSpec, ...]
    result: Callable[[Bound], Type]
    doc: str


@dataclass(frozen=True, slots=True)
class Constant:
    """A built-in constant. ``value`` is in SI units; vectors are tuples."""

    name: str
    type: Type
    value: Fraction | float | tuple[Fraction, ...]
    doc: str


def _quantity(dim: Dimension) -> Callable[[Type], bool]:
    return lambda t: isinstance(t, QuantityType) and t.dimension == dim


def _any_quantity(t: Type) -> bool:
    return isinstance(t, QuantityType)


def _solid(t: Type) -> bool:
    return isinstance(t, SolidType)


def _vec3(dim: Dimension) -> Callable[[Type], bool]:
    def accepts(t: Type) -> bool:
        return (
            isinstance(t, TupleType)
            and len(t.items) == 3
            and all(isinstance(i, QuantityType) and i.dimension == dim for i in t.items)
        )

    return accepts


def _profile(t: Type) -> bool:
    return isinstance(t, SketchType | ProfileType)


def _length(name: str) -> ParamSpec:
    return ParamSpec(name, "Length", _quantity(LENGTH), LENGTH)


def _solid_result(_: Bound) -> Type:
    return SOLID


def _same_dimension(bound: Bound) -> Type:
    given = bound["values"] if "values" in bound else tuple(bound.values())
    assert isinstance(given, tuple)
    values = [v for v in given if not isinstance(v, tuple)]
    dims = {v.dimension for v in values if isinstance(v, QuantityType)}
    if len(dims) > 1:
        names = ", ".join(sorted(d.name() for d in dims))
        raise SignatureError("E_DIMENSION_MISMATCH", f"arguments mix dimensions: {names}")
    return values[0]


def _first(bound: Bound) -> Type:
    value = bound["x"]
    assert not isinstance(value, tuple)
    return value


def _sqrt(bound: Bound) -> Type:
    value = bound["x"]
    assert isinstance(value, QuantityType)
    return QuantityType(value.dimension ** Fraction(1, 2))


def _scalar(_: Bound) -> Type:
    return QuantityType(DIMENSIONLESS)


def _angle(_: Bound) -> Type:
    return QuantityType(ANGLE)


def _atan2(bound: Bound) -> Type:
    y, x = bound["y"], bound["x"]
    assert isinstance(y, QuantityType)
    assert isinstance(x, QuantityType)
    if y.dimension != x.dimension:
        raise SignatureError(
            "E_DIMENSION_MISMATCH",
            f"both arguments must have the same dimension, got {y} and {x}",
        )
    return QuantityType(ANGLE)


_POINT2 = TupleType((QuantityType(LENGTH), QuantityType(LENGTH)))
_SOLIDS = ParamSpec("shapes", "Solid", _solid, variadic=True, min_count=1)

# Interface constructors (milestone 4). ``origin`` is in the part's local frame and
# ``axis`` is the interface's outward Z axis; a mate puts two frames face to face.
INTERFACE_KINDS = {
    "mount": "rigid attachment face",
    "shaft": "pin or passive shaft; rotation about its axis",
    "output": "motor output shaft: actuates the joint that uses it",
    "bore": "receives a shaft",
    "rail": "linear guide along its axis",
    "carriage": "rides on a rail",
}


def _interface(kind: str) -> Builtin:
    return Builtin(
        kind,
        (
            ParamSpec("origin", "(Length, Length, Length)", _vec3(LENGTH), default="ORIGIN"),
            ParamSpec("axis", "(Scalar, Scalar, Scalar)", _vec3(DIMENSIONLESS), default="Z"),
            ParamSpec("xaxis", "(Scalar, Scalar, Scalar)", _vec3(DIMENSIONLESS), optional=True),
        ),
        lambda _: InterfaceType(kind),
        f"Interface: {INTERFACE_KINDS[kind]}.",
    )


BUILTINS: dict[str, Builtin] = {
    b.name: b
    for b in (
        Builtin(
            "box",
            (_length("width"), _length("depth"), _length("height")),
            _solid_result,
            "Axis-aligned box centred on the origin.",
        ),
        Builtin(
            "cylinder",
            (_length("radius"), _length("height")),
            _solid_result,
            "Cylinder along +Z, centred on the origin.",
        ),
        Builtin(
            "cone",
            (_length("radius1"), _length("radius2"), _length("height")),
            _solid_result,
            "Truncated cone along +Z, centred on the origin; radius1 at the bottom.",
        ),
        Builtin("sphere", (_length("radius"),), _solid_result, "Sphere centred on the origin."),
        Builtin(
            "mesh",
            (ParamSpec("file", "Text", lambda t: t == TEXT),),
            _solid_result,
            "Closed triangle mesh read from an STL, OBJ or PLY file in millimetres (a scanned "
            "object), looked up in PTAHCAD_MESH_PATH, the reference library, then the current "
            "directory (ADR-030).",
        ),
        Builtin("union", (_SOLIDS,), _solid_result, "Set union of solids."),
        Builtin("intersection", (_SOLIDS,), _solid_result, "Set intersection of solids."),
        Builtin(
            "difference",
            (
                ParamSpec("base", "Solid", _solid),
                ParamSpec("tools", "Solid", _solid, variadic=True),
            ),
            _solid_result,
            "The base solid minus every tool solid.",
        ),
        Builtin(
            "translate",
            (
                ParamSpec("shape", "Solid", _solid),
                ParamSpec("offset", "(Length, Length, Length)", _vec3(LENGTH)),
            ),
            _solid_result,
            "Rigid translation; returns a new solid.",
        ),
        Builtin(
            "rotate",
            (
                ParamSpec("shape", "Solid", _solid),
                ParamSpec("angle", "Angle", _quantity(ANGLE), ANGLE),
                ParamSpec("axis", "(Scalar, Scalar, Scalar)", _vec3(DIMENSIONLESS), default="Z"),
            ),
            _solid_result,
            "Right-handed rotation about an axis through the origin; returns a new solid.",
        ),
        Builtin(
            "place",
            (
                ParamSpec("shape", "Solid", _solid),
                ParamSpec("origin", "(Length, Length, Length)", _vec3(LENGTH)),
                ParamSpec("x_axis", "(Scalar, Scalar, Scalar)", _vec3(DIMENSIONLESS)),
                ParamSpec("y_axis", "(Scalar, Scalar, Scalar)", _vec3(DIMENSIONLESS)),
            ),
            _solid_result,
            "Rigid placement in a frame: the shape's X goes along x_axis, its Y along y_axis "
            "(made orthogonal to x_axis), its Z along their cross product, and its origin to "
            "origin.",
        ),
        Builtin(
            "polygon",
            (
                ParamSpec(
                    "points",
                    "List[(Length, Length)] of at least 3 points",
                    lambda t: isinstance(t, ListType) and t.length >= 3 and t.element == _POINT2,
                ),
            ),
            lambda _: PROFILE,
            "Closed polygon through the points, in order (the last joins the first).",
        ),
        Builtin(
            "rect",
            (_length("width"), _length("depth")),
            lambda _: PROFILE,
            "Rectangle centred on the origin, width along x and depth along y.",
        ),
        Builtin(
            "circle",
            (_length("radius"),),
            lambda _: PROFILE,
            "Circle centred on the origin.",
        ),
        Builtin(
            "mod",
            (
                ParamSpec("a", "a quantity", _any_quantity),
                ParamSpec("b", "a quantity", _any_quantity),
            ),
            _same_dimension,
            "Remainder of a / b, with the sign of b (floored division).",
        ),
        Builtin(
            "floor",
            (ParamSpec("x", "Scalar", _quantity(DIMENSIONLESS), DIMENSIONLESS),),
            _scalar,
            "Largest integer not above x.",
        ),
        Builtin(
            "ceil",
            (ParamSpec("x", "Scalar", _quantity(DIMENSIONLESS), DIMENSIONLESS),),
            _scalar,
            "Smallest integer not below x.",
        ),
        Builtin(
            "round",
            (ParamSpec("x", "Scalar", _quantity(DIMENSIONLESS), DIMENSIONLESS),),
            _scalar,
            "Nearest integer (halves away from zero).",
        ),
        Builtin(
            "min",
            (ParamSpec("values", "a quantity", _any_quantity, variadic=True, min_count=2),),
            _same_dimension,
            "Smallest of several quantities of the same dimension.",
        ),
        Builtin(
            "max",
            (ParamSpec("values", "a quantity", _any_quantity, variadic=True, min_count=2),),
            _same_dimension,
            "Largest of several quantities of the same dimension.",
        ),
        Builtin("abs", (ParamSpec("x", "a quantity", _any_quantity),), _first, "Absolute value."),
        Builtin("sqrt", (ParamSpec("x", "a quantity", _any_quantity),), _sqrt, "Square root."),
        Builtin("sin", (ParamSpec("x", "Angle", _quantity(ANGLE), ANGLE),), _scalar, "Sine."),
        Builtin("cos", (ParamSpec("x", "Angle", _quantity(ANGLE), ANGLE),), _scalar, "Cosine."),
        Builtin("tan", (ParamSpec("x", "Angle", _quantity(ANGLE), ANGLE),), _scalar, "Tangent."),
        Builtin(
            "asin",
            (ParamSpec("x", "Scalar", _quantity(DIMENSIONLESS), DIMENSIONLESS),),
            _angle,
            "Arc sine of a ratio in [-1, 1], as an angle in [-90deg, 90deg].",
        ),
        Builtin(
            "acos",
            (ParamSpec("x", "Scalar", _quantity(DIMENSIONLESS), DIMENSIONLESS),),
            _angle,
            "Arc cosine of a ratio in [-1, 1], as an angle in [0deg, 180deg].",
        ),
        Builtin(
            "atan2",
            (
                ParamSpec("y", "a quantity", _any_quantity),
                ParamSpec("x", "a quantity", _any_quantity),
            ),
            _atan2,
            "Angle of the vector (x, y).",
        ),
        *(_interface(kind) for kind in INTERFACE_KINDS),
        Builtin(
            "revolve",
            (
                ParamSpec("profile", "a sketch or a Profile", _profile),
                ParamSpec("angle", "Angle", _quantity(ANGLE), ANGLE),
            ),
            _solid_result,
            "Revolve a sketch about the part's Z axis (sketch x -> X, sketch y -> Z).",
        ),
        Builtin(
            "extrude",
            (
                ParamSpec("profile", "a sketch or a Profile", _profile),
                _length("height"),
                ParamSpec(
                    "scale", "Scalar", _quantity(DIMENSIONLESS), DIMENSIONLESS, optional=True
                ),
            ),
            _solid_result,
            "Extrude a sketch drawn in the XY plane along +Z; the top is scaled by "
            "scale about the origin (1 by default).",
        ),
        Builtin(
            "text",
            (
                ParamSpec("content", "Text", lambda t: isinstance(t, TextType)),
                _length("size"),
                _length("height"),
            ),
            _solid_result,
            "One line of raised letters on the XY plane, from z = 0 to height; size is the "
            "height of a capital. The ink is centred along x, the capitals along y.",
        ),
        Builtin(
            "density",
            (ParamSpec("value", "Density", _quantity(DENSITY), DENSITY),),
            lambda _: MATERIAL,
            "Homogeneous solid material of the given density (no infill model).",
        ),
        Builtin(
            "lumped",
            (ParamSpec("mass", "Mass", _quantity(MASS), MASS),),
            lambda _: MATERIAL,
            "Total mass of a purchased component, spread uniformly over its envelope.",
        ),
    )
}

# Sketch entities and constraints (milestone 6, ADR-016). They are contextual:
# only visible inside a ``sketch`` block, so they reserve no name elsewhere.


def _point(name: str) -> ParamSpec:
    return ParamSpec(name, "Point", lambda t: isinstance(t, PointType))


def _edge(name: str, kind: str | None = None) -> ParamSpec:
    expected = f"Edge[{kind}]" if kind else "an edge"
    return ParamSpec(
        name, expected, lambda t: isinstance(t, EdgeType) and (kind is None or t.kind == kind)
    )


def _bool(_: Bound) -> Type:
    return BOOL


def _length_result(_: Bound) -> Type:
    return QuantityType(LENGTH)


SKETCH_BUILTINS: dict[str, Builtin] = {
    b.name: b
    for b in (
        Builtin("line", (_point("start"), _point("end")), lambda _: EdgeType("line"),
                "Straight edge from start to end."),
        Builtin("arc", (_point("center"), _point("start"), _point("end")),
                lambda _: EdgeType("arc"),
                "Circular arc around center, counter-clockwise from start to end."),
        Builtin("horizontal", (_edge("edge", "line"),), _bool, "The line is parallel to x."),
        Builtin("vertical", (_edge("edge", "line"),), _bool, "The line is parallel to y."),
        Builtin("parallel", (_edge("a", "line"), _edge("b", "line")), _bool,
                "Two lines are parallel."),
        Builtin("perpendicular", (_edge("a", "line"), _edge("b", "line")), _bool,
                "Two lines are perpendicular."),
        Builtin("tangent", (_edge("a"), _edge("b")), _bool,
                "Two edges sharing an end point are tangent there."),
        Builtin("equal", (_edge("a"), _edge("b")), _bool,
                "Two lines have the same length, or two arcs the same radius."),
        Builtin("on", (_point("point"), _edge("edge")), _bool,
                "The point lies on the line or on the arc's circle."),
        Builtin("distance", (_point("a"), _point("b")), _length_result,
                "Distance between two points (only in '==' constraints)."),
        Builtin("length", (_edge("edge", "line"),), _length_result,
                "Length of a line (only in '==' constraints)."),
        Builtin("radius", (_edge("edge", "arc"),), _length_result,
                "Radius of an arc (only in '==' constraints)."),
    )
}  # fmt: skip

# Joint constructors: only valid on the right of ``joint name = ...`` in an assembly,
# where the checker binds them itself (their arguments are interface references).
JOINT_KINDS = {
    "fixed": "rigid connection of two mount interfaces",
    "revolute": "rotation about a shaft/output axis; limits are angles",
    "prismatic": "translation along a rail; limits are lengths",
}

_VEC = TupleType((QuantityType(DIMENSIONLESS),) * 3)
_ZERO, _ONE = Fraction(0), Fraction(1)

CONSTANTS: dict[str, Constant] = {
    c.name: c
    for c in (
        Constant("pi", QuantityType(DIMENSIONLESS), 3.141592653589793, "The circle constant."),
        Constant("X", _VEC, (_ONE, _ZERO, _ZERO), "Unit vector along X."),
        Constant("Y", _VEC, (_ZERO, _ONE, _ZERO), "Unit vector along Y."),
        Constant("Z", _VEC, (_ZERO, _ZERO, _ONE), "Unit vector along Z."),
        # Nominal densities of common printing filaments and of aluminium (kg/m^3).
        Constant("PLA", MATERIAL, Fraction(1240), "PLA, 1.24 g/cm^3 (nominal, solid)."),
        Constant("PETG", MATERIAL, Fraction(1270), "PETG, 1.27 g/cm^3 (nominal, solid)."),
        Constant("ABS", MATERIAL, Fraction(1040), "ABS, 1.04 g/cm^3 (nominal, solid)."),
        Constant("ALUMINIUM", MATERIAL, Fraction(2700), "Aluminium, 2.70 g/cm^3 (nominal)."),
        Constant(
            "ORIGIN",
            TupleType((QuantityType(LENGTH),) * 3),
            (_ZERO, _ZERO, _ZERO),
            "The origin of a part's frame.",
        ),
    )
}

# List built-ins: evaluated by the checker itself, at compile time (ADR-022).
LIST_BUILTINS: dict[str, str] = {
    "range": "range(n) or range(start, stop): the integers start, start + 1, ..., stop - 1.",
    "len": "len(xs): number of elements of a list.",
    "concat": "concat(xs, ys, ...): the lists one after the other.",
    "flatten": "flatten(xss): a list of lists, joined into one list.",
    "reverse": "reverse(xs): the list in reverse order.",
    "sum": "sum(xs): sum of a non-empty list of quantities of one dimension.",
}

RESERVED_NAMES = (
    frozenset(BUILTINS)
    | frozenset(LIST_BUILTINS)
    | frozenset(CONSTANTS)
    | frozenset(JOINT_KINDS)
    | {"Bool"}
)

__all__ = [
    "BOOL",
    "BUILTINS",
    "CONSTANTS",
    "INTERFACE_KINDS",
    "JOINT_KINDS",
    "LIST_BUILTINS",
    "RESERVED_NAMES",
    "SKETCH_BUILTINS",
    "Builtin",
    "Constant",
]
