"""Static types of DSL values (ADR-003, ADR-009)."""

from __future__ import annotations

from dataclasses import dataclass

from ptahcad.units import DIMENSION_TYPES, Dimension


@dataclass(frozen=True, slots=True)
class QuantityType:
    """A real number with a physical dimension (``Scalar`` when dimensionless)."""

    dimension: Dimension

    def __str__(self) -> str:
        return self.dimension.name()


@dataclass(frozen=True, slots=True)
class BoolType:
    def __str__(self) -> str:
        return "Bool"


@dataclass(frozen=True, slots=True)
class TextType:
    """A text: names of footprints, parts, pins and nets (ADR-024)."""

    def __str__(self) -> str:
        return "Text"


@dataclass(frozen=True, slots=True)
class SolidType:
    """A logical solid: a Geometry IR expression, not a backend object."""

    def __str__(self) -> str:
        return "Solid"


@dataclass(frozen=True, slots=True)
class TupleType:
    items: tuple[Type, ...]

    def __str__(self) -> str:
        return "(" + ", ".join(str(t) for t in self.items) + ")"


@dataclass(frozen=True, slots=True)
class ListType:
    element: Type | None  # None for the empty list
    length: int  # ANY_LENGTH in a declared parameter type ``List[T]``

    def __str__(self) -> str:
        element = self.element if self.element is not None else "?"
        if self.length == ANY_LENGTH:
            return f"List[{element}]"
        return f"List[{element}; {self.length}]"


ANY_LENGTH = -1


@dataclass(frozen=True, slots=True)
class RecordType:
    """Named fields, in order: ``{front: Solid, back: Solid}``."""

    fields: tuple[tuple[str, Type], ...]

    def __str__(self) -> str:
        return "{" + ", ".join(f"{n}: {t}" for n, t in self.fields) + "}"


@dataclass(frozen=True, slots=True)
class ProfileType:
    """A closed planar outline built by expressions (``polygon``, ``rect``, ``circle``)."""

    def __str__(self) -> str:
        return "Profile"


@dataclass(frozen=True, slots=True)
class FunctionType:
    name: str

    def __str__(self) -> str:
        return f"function {self.name}"


@dataclass(frozen=True, slots=True)
class PartType:
    name: str

    def __str__(self) -> str:
        return f"part {self.name}"


@dataclass(frozen=True, slots=True)
class InterfaceType:
    """A typed mechanical interface of a part: mount, shaft, output, bore, rail, carriage."""

    kind: str

    def __str__(self) -> str:
        return f"Interface[{self.kind}]"


@dataclass(frozen=True, slots=True)
class MaterialType:
    """Mass model of a part: a density, or a lumped mass spread over the envelope."""

    def __str__(self) -> str:
        return "Material"


@dataclass(frozen=True, slots=True)
class PointType:
    """A point of a sketch (milestone 6): two lengths in the sketch plane."""

    def __str__(self) -> str:
        return "Point"


@dataclass(frozen=True, slots=True)
class EdgeType:
    """An edge of a sketch: ``line`` or ``arc``."""

    kind: str

    def __str__(self) -> str:
        return f"Edge[{self.kind}]"


@dataclass(frozen=True, slots=True)
class SketchType:
    """A constrained planar profile, usable by ``revolve`` and ``extrude``."""

    name: str

    def __str__(self) -> str:
        return f"sketch {self.name}"


@dataclass(frozen=True, slots=True)
class ErrorType:
    """Type of an expression that already produced an error; suppresses cascades."""

    def __str__(self) -> str:
        return "<error>"


Type = (
    QuantityType
    | BoolType
    | TextType
    | SolidType
    | TupleType
    | ListType
    | FunctionType
    | PartType
    | InterfaceType
    | MaterialType
    | PointType
    | EdgeType
    | SketchType
    | ProfileType
    | RecordType
    | ErrorType
)

BOOL = BoolType()
TEXT = TextType()
SOLID = SolidType()
ERROR = ErrorType()
MATERIAL = MaterialType()
POINT = PointType()
PROFILE = ProfileType()

# Types that may annotate a ``let``; params and unknowns accept dimension types only.
NAMED_TYPES: dict[str, Type] = {
    **{name: QuantityType(dim) for name, dim in DIMENSION_TYPES.items()},
    "Bool": BOOL,
    "Text": TEXT,
    "Solid": SOLID,
    "Profile": PROFILE,
}


def join(a: Type, b: Type) -> Type | None:
    """The common type of two list elements: lists of different lengths join."""
    if a == b:
        return a
    if isinstance(a, ListType) and isinstance(b, ListType):
        if a.element is None or b.element is None:
            element = a.element if b.element is None else b.element
        else:
            element = join(a.element, b.element)
            if element is None:
                return None
        return ListType(element, a.length if a.length == b.length else ANY_LENGTH)
    if isinstance(a, TupleType) and isinstance(b, TupleType) and len(a.items) == len(b.items):
        items = [join(x, y) for x, y in zip(a.items, b.items, strict=True)]
        if any(i is None for i in items):
            return None
        return TupleType(tuple(i for i in items if i is not None))
    if (
        isinstance(a, RecordType)
        and isinstance(b, RecordType)
        and [n for n, _ in a.fields] == [n for n, _ in b.fields]
    ):
        joined = [join(x, y) for (_, x), (_, y) in zip(a.fields, b.fields, strict=True)]
        if any(j is None for j in joined):
            return None
        return RecordType(
            tuple((n, j) for (n, _), j in zip(a.fields, joined, strict=True) if j is not None)
        )
    return None


def conforms(actual: Type, declared: Type) -> bool:
    """Whether a value of type ``actual`` may be passed where ``declared`` is expected."""
    if actual == declared:
        return True
    if isinstance(declared, ListType) and isinstance(actual, ListType):
        if declared.length not in (ANY_LENGTH, actual.length):
            return False
        return (
            actual.element is None
            or declared.element is None
            or conforms(actual.element, declared.element)
        )
    if isinstance(declared, TupleType) and isinstance(actual, TupleType):
        return len(declared.items) == len(actual.items) and all(
            conforms(a, d) for a, d in zip(actual.items, declared.items, strict=True)
        )
    if isinstance(declared, RecordType) and isinstance(actual, RecordType):
        return [n for n, _ in declared.fields] == [n for n, _ in actual.fields] and all(
            conforms(a, d) for (_, a), (_, d) in zip(actual.fields, declared.fields, strict=True)
        )
    return False


def is_error(t: Type) -> bool:
    if isinstance(t, ErrorType):
        return True
    if isinstance(t, TupleType):
        return any(is_error(i) for i in t.items)
    if isinstance(t, ListType):
        return t.element is not None and is_error(t.element)
    if isinstance(t, RecordType):
        return any(is_error(f) for _, f in t.fields)
    return False
