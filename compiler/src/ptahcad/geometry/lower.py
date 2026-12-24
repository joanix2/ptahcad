"""Lowering of a part's typed geometry expression to the Geometry IR.

Every parameter and let is evaluated in SI; unknowns take their values from
``assignment`` (a solver solution, or values supplied by the caller). Nothing
is executed: the typed tree is interpreted by pattern matching, never with
``eval``/``exec``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic, SourceSpan
from ptahcad.geometry import font, meshfile
from ptahcad.geometry.ir import (
    ArcSeg,
    Box,
    Cone,
    Cylinder,
    Difference,
    Extrude,
    Intersection,
    LineSeg,
    MeshFile,
    Profile,
    Real,
    Revolve,
    Rotate,
    Shape,
    Sphere,
    Translate,
    Union,
)
from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.builtins import CONSTANTS
from ptahcad.semantic.typed import (
    SymbolKind,
    TCall,
    TExpr,
    TLet,
    TParameter,
    TPart,
    TRef,
    TText,
    TUnknown,
    TypedProgram,
)
from ptahcad.semantic.types import SolidType


class _LoweringError(Exception):
    def __init__(self, diagnostic: Diagnostic) -> None:
        super().__init__(diagnostic.message)
        self.diagnostic = diagnostic


@dataclass(frozen=True, slots=True)
class LoweredPart:
    name: str
    shape: Shape | None
    diagnostics: tuple[Diagnostic, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return self.shape is not None and not diag.has_errors(self.diagnostics)


class _Lowerer:
    def __init__(
        self,
        program: TypedProgram,
        assignment: Mapping[str, ev.Value],
        profiles: Mapping[str, Profile],
    ) -> None:
        self.program = program
        self.assignment = assignment
        self.profiles = profiles
        self.values: dict[str, ev.Value | None] = {}
        self.shapes: dict[str, Shape] = {}
        self.visiting: set[str] = set()

    # ---- numeric values ---------------------------------------------------

    def lookup(self, qualified: str) -> ev.Value | None:
        if qualified in self.values:
            return self.values[qualified]
        definition = self.program.definitions.get(qualified)
        value: ev.Value | None
        if isinstance(definition, TUnknown):
            value = self.assignment.get(qualified)
        elif isinstance(definition, TParameter | TLet):
            if qualified in self.visiting:  # pragma: no cover - cycles are rejected by the checker
                return None
            self.visiting.add(qualified)
            try:
                value = ev.evaluate_with(definition.value, self.lookup)
            finally:
                self.visiting.discard(qualified)
        else:
            value = None
        self.values[qualified] = value
        return value

    def number(self, expr: TExpr, what: str) -> Real:
        missing = sorted(u for u in expr.unknowns if u not in self.assignment)
        if missing:
            raise _LoweringError(
                diag.error(
                    "E_GEOM_UNRESOLVED_UNKNOWN",
                    f"{what} depends on unknown(s) without a value: {', '.join(missing)}",
                    expr.span,
                    hint="solve the constraints first (ptahcad solve) or give values with --set",
                )
            )
        try:
            value = ev.evaluate_with(expr, self.lookup)
        except ev.EvalError as exc:
            raise _LoweringError(diag.error(exc.code, exc.message, exc.span)) from None
        if not isinstance(value, Fraction | float) or isinstance(value, bool):
            raise _LoweringError(  # pragma: no cover - the checker guarantees numeric types
                diag.error("E_GEOM_NOT_CONSTANT", f"{what} is not a number", expr.span)
            )
        if isinstance(value, float) and not math.isfinite(value):
            raise _LoweringError(
                diag.error("E_NUMERIC_OVERFLOW", f"{what} is not finite", expr.span)
            )
        return value

    def positive(self, expr: TExpr, what: str) -> Real:
        value = self.number(expr, what)
        if value <= 0:
            raise _LoweringError(
                diag.error(
                    "E_GEOM_NON_POSITIVE",
                    f"{what} must be positive, got {float(value):g} (SI)",
                    expr.span,
                )
            )
        return value

    def vector(self, expr: TExpr, what: str) -> tuple[Real, Real, Real]:
        items = getattr(expr, "items", None)
        if items is not None and len(items) == 3:
            x, y, z = (self.number(i, f"{what} component") for i in items)
            return (x, y, z)
        value = ev.evaluate_with(expr, self.lookup)  # a reference to a vector let or X/Y/Z
        if isinstance(value, tuple) and len(value) == 3:
            out = tuple(v for v in value if isinstance(v, Fraction | float))
            if len(out) == 3:
                return (out[0], out[1], out[2])
        raise _LoweringError(  # pragma: no cover - the checker guarantees 3-vectors
            diag.error("E_GEOM_NOT_CONSTANT", f"{what} is not a constant 3-vector", expr.span)
        )

    # ---- solids -------------------------------------------------------------

    def solid(self, expr: TExpr) -> Shape:
        if isinstance(expr, TRef):
            return self.solid_ref(expr)
        if not isinstance(expr, TCall):  # pragma: no cover - the checker types solids
            raise _LoweringError(diag.error("E_GEOM_UNSUPPORTED", "not a solid", expr.span))
        return self.call(expr)

    def solid_ref(self, ref: TRef) -> Shape:
        q = ref.symbol.qualified
        if q in self.shapes:
            return self.shapes[q]
        definition = self.program.definitions.get(q)
        if ref.symbol.kind is not SymbolKind.LET or not isinstance(definition, TLet):
            raise _LoweringError(  # pragma: no cover - only lets can hold solids
                diag.error("E_GEOM_UNSUPPORTED", f"'{q}' is not a solid", ref.span)
            )
        shape = self.solid(definition.value)
        self.shapes[q] = shape
        return shape

    def mesh(self, expr: TExpr, span: SourceSpan) -> MeshFile:
        text = self._follow(expr)
        if not isinstance(text, TText):
            raise _LoweringError(  # pragma: no cover - the checker types the argument
                diag.error("E_GEOM_NOT_CONSTANT", "the mesh file must be a text", expr.span)
            )
        try:
            path = meshfile.resolve(text.value)
            data = meshfile.load(path)
        except meshfile.MeshFileError as exc:
            raise _LoweringError(diag.error(exc.code, exc.message, expr.span)) from None
        if data.open_edges():
            raise _LoweringError(
                diag.error(
                    "E_MESH_NOT_CLOSED",
                    f"mesh '{text.value}' is not closed ({data.open_edges()} open edges): "
                    "it does not bound a solid",
                    expr.span,
                    hint="repair it first (the studio's Scan tab closes and simplifies scans)",
                )
            )
        volume = data.volume()
        if volume <= 0:
            raise _LoweringError(
                diag.error(
                    "E_MESH_INVALID",
                    f"mesh '{text.value}' has its triangles facing inwards (volume {volume:g})",
                    expr.span,
                )
            )
        low, high = data.bounds()
        return MeshFile(
            text.value,
            str(path),
            meshfile.digest(path),
            (low[0] / 1000, low[1] / 1000, low[2] / 1000),
            (high[0] / 1000, high[1] / 1000, high[2] / 1000),
            volume * 1e-9,  # mm^3 -> m^3
            span,
        )

    def _follow(self, expr: TExpr) -> TExpr:
        """The value of a ``let`` reference, such as the points of ``polygon(outline)``."""
        while isinstance(expr, TRef):
            definition = self.program.definitions.get(expr.symbol.qualified)
            if not isinstance(definition, TLet):
                break
            expr = definition.value
        return expr

    def profile(self, expr: TExpr) -> Profile:
        """A sketch's solved profile, or a profile built by ``polygon``, ``rect``, ``circle``."""
        if isinstance(expr, TRef) and expr.symbol.kind is SymbolKind.SKETCH:
            profile = self.profiles.get(expr.symbol.qualified)
            if profile is None:
                raise _LoweringError(
                    diag.error(
                        "E_SKETCH_NOT_SOLVED",
                        f"sketch '{expr.symbol.name}' has no solved profile",
                        expr.span,
                        hint="see the sketch's own diagnostics",
                    )
                )
            return profile
        if isinstance(expr, TRef):
            definition = self.program.definitions.get(expr.symbol.qualified)
            if isinstance(definition, TLet):
                return self.profile(definition.value)
        if not isinstance(expr, TCall):  # pragma: no cover - the checker types profiles
            raise _LoweringError(diag.error("E_GEOM_UNSUPPORTED", "not a profile", expr.span))
        arg = expr.argument
        match expr.function:
            case "polygon":
                points = getattr(self._follow(_one(arg("points"))), "items", None)
                if points is None:  # pragma: no cover - the checker builds lists eagerly
                    raise _LoweringError(
                        diag.error("E_GEOM_NOT_CONSTANT", "polygon points", expr.span)
                    )
                vertices = [self.point2(p) for p in points]
                return _polygon(vertices, expr.span)
            case "rect":
                w = self.positive(_one(arg("width")), "rectangle width") / 2
                d = self.positive(_one(arg("depth")), "rectangle depth") / 2
                return _polygon([(-w, -d), (w, -d), (w, d), (-w, d)], expr.span)
            case "circle":
                r = self.positive(_one(arg("radius")), "circle radius")
                zero = Fraction(0)
                return Profile(
                    "circle",
                    (
                        ArcSeg((zero, zero), (r, zero), (-r, zero)),
                        ArcSeg((zero, zero), (-r, zero), (r, zero)),
                    ),
                )
        raise _LoweringError(  # pragma: no cover - every profile built-in is handled above
            diag.error("E_GEOM_UNSUPPORTED", f"'{expr.function}' is not a profile", expr.span)
        )

    def point2(self, expr: TExpr) -> tuple[Real, Real]:
        items = getattr(expr, "items", None)
        if items is not None and len(items) == 2:
            return (self.number(items[0], "point x"), self.number(items[1], "point y"))
        value = ev.evaluate_with(expr, self.lookup)
        if isinstance(value, tuple) and len(value) == 2:
            x, y = value
            if isinstance(x, Fraction | float) and isinstance(y, Fraction | float):
                return (x, y)
        raise _LoweringError(  # pragma: no cover - the checker types points
            diag.error("E_GEOM_NOT_CONSTANT", "a polygon point is not constant", expr.span)
        )

    def place(self, c: TCall) -> Shape:
        """``place(shape, origin, x_axis, y_axis)`` as a rotation then a translation."""
        shape = self.solid(_one(c.argument("shape")))
        origin = self.vector(_one(c.argument("origin")), "placement origin")
        u = [float(v) for v in self.vector(_one(c.argument("x_axis")), "placement x axis")]
        v = [float(v) for v in self.vector(_one(c.argument("y_axis")), "placement y axis")]
        nu = math.sqrt(sum(a * a for a in u))
        if nu < 1e-12:
            raise _LoweringError(
                diag.error("E_GEOM_ZERO_AXIS", "placement x axis must be non-zero", c.span)
            )
        u = [a / nu for a in u]
        dot = sum(a * b for a, b in zip(u, v, strict=True))
        v = [b - dot * a for a, b in zip(u, v, strict=True)]
        nv = math.sqrt(sum(a * a for a in v))
        if nv < 1e-12:
            raise _LoweringError(
                diag.error("E_GEOM_ZERO_AXIS", "placement y axis must not be parallel to x", c.span)
            )
        v = [a / nv for a in v]
        w = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        angle, axis = _axis_angle(u, v, w)
        if angle > 1e-12:
            shape = Rotate(shape, angle, axis, c.span)
        if any(o != 0 for o in origin):
            shape = Translate(shape, origin, c.span)
        return shape

    def text(self, c: TCall) -> Shape:
        """``text(content, size, height)``: each stroke extruded, minus its holes."""
        expr = _one(c.argument("content"))
        content = ev.evaluate_with(expr, self.lookup)
        if not isinstance(content, str):  # pragma: no cover - the checker types texts
            raise _LoweringError(diag.error("E_GEOM_NOT_CONSTANT", "text content", expr.span))
        size = self.positive(_one(c.argument("size")), "text size")
        height = self.positive(_one(c.argument("height")), "text height")
        missing = sorted(set(content) - font.glyphs().keys())
        if missing:
            raise _LoweringError(
                diag.error(
                    "E_GEOM_GLYPH",
                    f"the font has no character {', '.join(repr(m) for m in missing)}",
                    expr.span,
                    hint="write one text per line; only Latin letters, digits and signs are drawn",
                )
            )
        below = (Fraction(0), Fraction(0), -height)

        def raised(outline: font.Outline, height: Real) -> Shape:
            profile = _polygon([(x * size, y * size) for x, y in outline], c.span)
            return Extrude(profile, height, c.span)

        strokes: list[Shape] = []
        for solid, holes in font.layout(content):
            stroke = raised(solid, height)
            cuts = tuple(Translate(raised(hole, 3 * height), below, c.span) for hole in holes)
            strokes.append(Difference(stroke, cuts, c.span) if cuts else stroke)
        if not strokes:
            raise _LoweringError(
                diag.error("E_GEOM_DEGENERATE", "the text has no visible character", expr.span)
            )
        return strokes[0] if len(strokes) == 1 else Union(tuple(strokes), c.span)

    def call(self, c: TCall) -> Shape:
        span: SourceSpan = c.span
        arg = c.argument
        match c.function:
            case "box":
                return Box(
                    self.positive(_one(arg("width")), "box width"),
                    self.positive(_one(arg("depth")), "box depth"),
                    self.positive(_one(arg("height")), "box height"),
                    span,
                )
            case "cylinder":
                return Cylinder(
                    self.positive(_one(arg("radius")), "cylinder radius"),
                    self.positive(_one(arg("height")), "cylinder height"),
                    span,
                )
            case "cone":
                r1 = self.number(_one(arg("radius1")), "cone radius1")
                r2 = self.number(_one(arg("radius2")), "cone radius2")
                if r1 < 0 or r2 < 0 or (r1 == 0 and r2 == 0):
                    raise _LoweringError(
                        diag.error(
                            "E_GEOM_NON_POSITIVE",
                            "cone radii must be positive or zero, and not both zero",
                            c.span,
                        )
                    )
                return Cone(r1, r2, self.positive(_one(arg("height")), "cone height"), span)
            case "sphere":
                return Sphere(self.positive(_one(arg("radius")), "sphere radius"), span)
            case "mesh":
                return self.mesh(_one(arg("file")), span)
            case "union":
                shapes = tuple(self.solid(s) for s in _many(arg("shapes")))
                return shapes[0] if len(shapes) == 1 else Union(shapes, span)
            case "intersection":
                shapes = tuple(self.solid(s) for s in _many(arg("shapes")))
                return shapes[0] if len(shapes) == 1 else Intersection(shapes, span)
            case "difference":
                if not _many(arg("tools")):
                    return self.solid(_one(arg("base")))
                return Difference(
                    self.solid(_one(arg("base"))),
                    tuple(self.solid(s) for s in _many(arg("tools"))),
                    span,
                )
            case "translate":
                return Translate(
                    self.solid(_one(arg("shape"))),
                    self.vector(_one(arg("offset")), "translation offset"),
                    span,
                )
            case "revolve" | "extrude":
                ref = _one(arg("profile"))
                profile = self.profile(ref)
                if c.function == "extrude":
                    height = self.positive(_one(arg("height")), "extrusion height")
                    try:
                        scale_expr = _one(arg("scale"))
                    except KeyError:
                        return Extrude(profile, height, span)
                    return Extrude(
                        profile, height, span, self.positive(scale_expr, "extrusion scale")
                    )
                angle = self.number(_one(arg("angle")), "revolution angle")
                if not 0 < angle <= 2 * math.pi + 1e-12:
                    raise _LoweringError(
                        diag.error(
                            "E_GEOM_NON_POSITIVE",
                            "revolution angle must be in (0, 360deg]",
                            span,
                        )
                    )
                if profile.extent()[0] < -1e-9:
                    raise _LoweringError(
                        diag.error(
                            "E_SKETCH_CROSSES_AXIS",
                            f"profile '{profile.name}' has points with x < 0: a revolved "
                            "profile must stay on one side of the axis",
                            ref.span,
                        )
                    )
                return Revolve(profile, angle, span)
            case "place":
                return self.place(c)
            case "text":
                return self.text(c)
            case "rotate":
                axis_expr = _axis(c)
                axis = (
                    self.vector(axis_expr, "rotation axis")
                    if axis_expr is not None
                    else _constant_axis("Z")
                )
                if all(v == 0 for v in axis):
                    raise _LoweringError(
                        diag.error("E_GEOM_ZERO_AXIS", "rotation axis must be non-zero", span)
                    )
                return Rotate(
                    self.solid(_one(arg("shape"))),
                    self.number(_one(arg("angle")), "rotation angle"),
                    axis,
                    span,
                )
        raise _LoweringError(  # pragma: no cover - every solid built-in is handled above
            diag.error("E_GEOM_UNSUPPORTED", f"'{c.function}' has no geometry lowering", span)
        )


def _axis_angle(
    u: list[float], v: list[float], w: list[float]
) -> tuple[float, tuple[float, float, float]]:
    """Axis and angle of the rotation whose matrix has columns u, v, w."""
    m = [[u[0], v[0], w[0]], [u[1], v[1], w[1]], [u[2], v[2], w[2]]]
    cos = max(-1.0, min(1.0, (m[0][0] + m[1][1] + m[2][2] - 1) / 2))
    angle = math.acos(cos)
    if angle < 1e-12:
        return 0.0, (0.0, 0.0, 1.0)
    if math.pi - angle > 1e-6:
        axis = (m[2][1] - m[1][2], m[0][2] - m[2][0], m[1][0] - m[0][1])
    else:  # a half turn: the axis is the column of (M + I) / 2 with the largest norm
        b = [[(m[i][j] + (1 if i == j else 0)) / 2 for j in range(3)] for i in range(3)]
        k = max(range(3), key=lambda i: b[i][i])
        axis = (b[0][k], b[1][k], b[2][k])
    n = math.sqrt(sum(a * a for a in axis))
    return angle, (axis[0] / n, axis[1] / n, axis[2] / n)


def _polygon(vertices: list[tuple[Real, Real]], span: SourceSpan) -> Profile:
    """A closed polygon, counter-clockwise, without repeated vertices."""
    clean: list[tuple[Real, Real]] = []
    for v in vertices:
        if not clean or not _same_point(clean[-1], v):
            clean.append(v)
    while len(clean) > 1 and _same_point(clean[0], clean[-1]):
        clean.pop()
    if len(clean) < 3:
        raise _LoweringError(
            diag.error("E_GEOM_DEGENERATE", "a polygon needs 3 distinct vertices", span)
        )
    area = sum(
        float(a[0]) * float(b[1]) - float(b[0]) * float(a[1])
        for a, b in zip(clean, clean[1:] + clean[:1], strict=True)
    )
    if area == 0:
        raise _LoweringError(diag.error("E_GEOM_DEGENERATE", "the polygon has no area", span))
    if area < 0:
        clean.reverse()
    return Profile(
        "polygon",
        tuple(LineSeg(a, b) for a, b in zip(clean, clean[1:] + clean[:1], strict=True)),
    )


def _same_point(a: tuple[Real, Real], b: tuple[Real, Real]) -> bool:
    return abs(float(a[0]) - float(b[0])) < 1e-12 and abs(float(a[1]) - float(b[1])) < 1e-12


def _one(value: TExpr | tuple[TExpr, ...]) -> TExpr:
    assert not isinstance(value, tuple)
    return value


def _many(value: TExpr | tuple[TExpr, ...]) -> tuple[TExpr, ...]:
    return value if isinstance(value, tuple) else (value,)


def _axis(c: TCall) -> TExpr | None:
    try:
        return _one(c.argument("axis"))
    except KeyError:
        return None


def _constant_axis(name: str) -> tuple[Real, Real, Real]:
    value = CONSTANTS[name].value
    assert isinstance(value, tuple)
    return (value[0], value[1], value[2])


def lower_part(
    program: TypedProgram,
    part: TPart,
    assignment: Mapping[str, ev.Value] | None = None,
    profiles: Mapping[str, Profile] | None = None,
) -> LoweredPart:
    name = part.symbol.name
    if part.geometry is None:
        return LoweredPart(
            name,
            None,
            (diag.error("E_GEOM_NO_GEOMETRY", f"part '{name}' has no geometry", part.span),),
        )
    if not isinstance(part.geometry.type, SolidType):  # pragma: no cover - checker enforces
        return LoweredPart(
            name, None, (diag.error("E_GEOM_UNSUPPORTED", "not a solid", part.span),)
        )
    lowerer = _Lowerer(program, assignment or {}, profiles or {})
    try:
        return LoweredPart(name, lowerer.solid(part.geometry))
    except _LoweringError as exc:
        return LoweredPart(name, None, (exc.diagnostic,))


def lower_solid(
    program: TypedProgram,
    expr: TExpr,
    name: str,
    assignment: Mapping[str, ev.Value] | None = None,
    profiles: Mapping[str, Profile] | None = None,
) -> LoweredPart:
    """Lower any Solid expression, such as a region of a ``generate`` block."""
    lowerer = _Lowerer(program, assignment or {}, profiles or {})
    try:
        return LoweredPart(name, lowerer.solid(expr))
    except _LoweringError as exc:
        return LoweredPart(name, None, (exc.diagnostic,))


def lower_program(
    program: TypedProgram,
    assignment: Mapping[str, ev.Value] | None = None,
    profiles: Mapping[str, Profile] | None = None,
) -> tuple[LoweredPart, ...]:
    return tuple(lower_part(program, p, assignment, profiles) for p in program.parts)
