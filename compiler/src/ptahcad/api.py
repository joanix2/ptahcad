"""Public library entry points. The CLI, a future API server, the MCP server
and the desktop application all go through these functions."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ptahcad import diagnostics as diag
from ptahcad.assembly import LoweredAssembly, lower_assemblies, lower_assembly
from ptahcad.constraints.solve import SolveReport, solve_program
from ptahcad.diagnostics import Diagnostic
from ptahcad.geometry.ir import Profile
from ptahcad.geometry.ir import to_json as geometry_json
from ptahcad.geometry.lower import lower_part, lower_solid
from ptahcad.ir.model import InterfaceRef, SystemModel
from ptahcad.ir.quantity import Quantity
from ptahcad.pcb import bom_csv, cpl_csv, kicad_pcb, make_board, netlist
from ptahcad.pcb.kicad_run import fill as kicad_fill
from ptahcad.semantic.checker import check
from ptahcad.semantic.evaluate import evaluate_with, program_lookup
from ptahcad.semantic.typed import (
    TBoard,
    TExpr,
    TLet,
    TList,
    TParameter,
    TPart,
    TRecord,
    TRef,
    TTuple,
    TypedProgram,
)
from ptahcad.semantic.types import QuantityType, RecordType
from ptahcad.semantic.wiring import CableRun, table
from ptahcad.sketch import solve_sketches
from ptahcad.syntax.ast import Program
from ptahcad.syntax.parser import parse
from ptahcad.units import ANGLE, DIMENSIONLESS, LENGTH, Dimension, UnknownUnitError

if TYPE_CHECKING:  # extra 'pcb'
    from ptahcad.electronics.program import Program as BoardProgram
    from ptahcad.electronics.virtual import Virtual

REPORT_FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True)
class CompileResult:
    source: str
    filename: str
    ast: Program | None
    typed: TypedProgram | None
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)

    def report(self) -> dict[str, Any]:
        """Versioned, deterministic JSON report for tools and LLM agents."""
        errors = sum(1 for d in self.diagnostics if d.severity is diag.Severity.ERROR)
        warnings = sum(1 for d in self.diagnostics if d.severity is diag.Severity.WARNING)
        return {
            "format_version": REPORT_FORMAT_VERSION,
            "file": self.filename,
            "ok": self.ok,
            "errors": errors,
            "warnings": warnings,
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }

    def render(self) -> str:
        return "\n".join(d.render(self.source) for d in self.diagnostics)


def check_source(source: str, filename: str = "<input>") -> CompileResult:
    """Parse and semantically analyse a program. Never executes geometry."""
    parsed = parse(source, filename)
    if parsed.program is None:
        return CompileResult(source, filename, None, None, parsed.diagnostics)
    try:
        checked = check(parsed.program)
    except RecursionError:  # pragma: no cover - safety net behind the explicit depth limits
        nested = diag.error(
            "E_LIMIT_NESTING", "program is nested too deeply to analyse", parsed.program.span
        )
        return CompileResult(source, filename, parsed.program, None, (nested,))
    return CompileResult(
        source,
        filename,
        parsed.program,
        checked.program,
        tuple(sorted((*parsed.diagnostics, *checked.diagnostics), key=diag.sort_key)),
    )


def check_file(path: str | Path) -> CompileResult:
    p = Path(path)
    text = p.read_text(encoding="utf-8")  # UnicodeDecodeError is a ValueError for callers
    return check_source(text.removeprefix("\ufeff"), str(p))


# ---- solve (milestone 3) -----------------------------------------------------


def solve(result: CompileResult) -> SolveReport:
    """Solve the program's constraints. Unknown-free programs give an empty report."""
    if not result.ok or result.typed is None:
        return SolveReport(None, None, diagnostics=result.diagnostics)
    report = solve_program(result.typed)
    lines = result.source.splitlines()

    def with_source(reason: str) -> str:
        # "active: require minimum_margin (line 16)" -> append that source line.
        marker = reason.rfind("(line ")
        if marker < 0:
            return reason
        number = int(reason[marker + 6 : -1])
        text = lines[number - 1].strip() if 0 < number <= len(lines) else ""
        return f"{reason}: {text}" if text else reason

    explanation = {k: tuple(with_source(r) for r in v) for k, v in report.explanation.items()}
    return replace(report, explanation=explanation)


def display(value: Fraction | float, dimension: Dimension) -> str:
    """A value in the unit a designer reads: mm for lengths, deg for angles, SI otherwise."""
    if dimension == LENGTH:
        return f"{float(value) * 1000:.12g} mm"
    if dimension == ANGLE:
        return f"{math.degrees(float(value)):.12g} deg"
    formula = dimension.formula()
    if dimension == DIMENSIONLESS:
        return f"{float(value):.12g}"
    return f"{float(value):.12g} (SI, {formula})"


# The unit in which a value of each dimension is shown to a designer.
_SHOWN = {
    "Length": ("mm", 1000.0),
    "Mass": ("g", 1000.0),
    "Torque": ("N·m", 1.0),
    "Time": ("s", 1.0),
    "Force": ("N", 1.0),
    "Power": ("W", 1.0),
    "Current": ("A", 1.0),
    "Voltage": ("V", 1.0),
    "Charge": ("mAh", 1 / 3.6),
    "Volume": ("cm^3", 1e6),
}


_FIELDS = {**_SHOWN, "Angle": ("deg", 180 / math.pi)}


class _Shown:
    """A ``let`` or a ``param`` found by name, with what it takes to read its fields."""

    def __init__(self, result: CompileResult, name: str) -> None:
        self.definitions = result.typed.definitions if result.typed is not None else {}
        self.lookup = program_lookup(self.definitions, {})
        first, *path = name.split(".")
        root = self.definitions.get(first)
        self.expr: TExpr | None = None
        if not isinstance(root, TLet | TParameter):
            return
        found = self.named(root.value)
        for step in path:
            fields = self.fields(found)
            if fields is None or step not in fields:
                return
            found = self.named(fields[step])
        self.expr = found

    def named(self, expr: TExpr) -> TExpr:
        while isinstance(expr, TRef):
            target = self.definitions.get(expr.symbol.qualified)
            if not isinstance(target, TLet | TParameter):
                break
            expr = target.value
        return expr

    @staticmethod
    def fields(expr: TExpr) -> dict[str, TExpr] | None:
        if not isinstance(expr, TRecord) or not isinstance(expr.type, RecordType):
            return None
        return {field: item for (field, _), item in zip(expr.type.fields, expr.items, strict=True)}


def show(result: CompileResult, name: str) -> str | None:
    """The value of a ``let`` or ``param`` as text, records field by field.

    ``name`` may go on with a path of fields, as in ``design.printed``.
    """
    root = _Shown(result, name)

    def text(expr: TExpr, depth: int) -> str:
        expr = root.named(expr)
        fields = root.fields(expr)
        if fields is not None:
            pad = "\n" + "  " * (depth + 1)
            return "".join(f"{pad}{f} = {text(item, depth + 1)}" for f, item in fields.items())
        if isinstance(expr, TList | TTuple):
            return "[" + ", ".join(text(i, depth) for i in expr.items) + "]"
        value = evaluate_with(expr, root.lookup)
        if isinstance(value, Fraction | float) and isinstance(expr.type, QuantityType):
            dimension = expr.type.dimension
            unit = _SHOWN.get(dimension.name())
            if unit is None:
                return display(value, dimension)
            return f"{float(value) * unit[1]:.4g} {unit[0]}"
        return f"<{expr.type}>" if value is None else str(value)

    if root.expr is None:
        return None
    return name + " =" + (" " if root.fields(root.expr) is None else "") + text(root.expr, 0)


def data(result: CompileResult, name: str) -> Any:
    """The value of a ``let`` or ``param`` for another program: records as dictionaries,
    lists as lists, numbers as plain numbers in mm, g, deg, s, N, N.m, W, A, V, SI otherwise.

    ``name`` may go on with a path of fields. Raises ``KeyError`` when there is no such name;
    a solid, or a value that depends on an unknown, reads as ``None``.
    """
    root = _Shown(result, name)

    def read(expr: TExpr) -> Any:
        expr = root.named(expr)
        fields = root.fields(expr)
        if fields is not None:
            return {field: read(item) for field, item in fields.items()}
        if isinstance(expr, TList | TTuple):
            return [read(item) for item in expr.items]
        value = evaluate_with(expr, root.lookup)
        if isinstance(value, Fraction | float) and isinstance(expr.type, QuantityType):
            number = float(value) * _FIELDS.get(expr.type.dimension.name(), ("", 1.0))[1]
            number = float(f"{number:.12g}")  # 5, not 4.999999999999999
            return int(number) if number.is_integer() else number
        return value if isinstance(value, bool | str) else None

    if root.expr is None:
        raise KeyError(name)
    return read(root.expr)


# ---- kinematics (milestone 4) ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class KinematicsResult:
    check: CompileResult
    assemblies: tuple[dict[str, Any], ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)

    def report(self) -> dict[str, Any]:
        return {
            "format_version": REPORT_FORMAT_VERSION,
            "file": self.check.filename,
            "ok": self.ok,
            "assemblies": list(self.assemblies),
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }

    def render(self) -> str:
        return "\n".join(d.render(self.check.source) for d in self.diagnostics)


def kinematics(
    result: CompileResult, *, assembly: str | None = None, pose: list[str] | None = None
) -> KinematicsResult:
    """Kinematic graph of each assembly, with world frames at rest or at ``pose``."""
    problems: list[Diagnostic] = list(result.diagnostics)
    if not result.ok or result.typed is None:
        return KinematicsResult(result, (), tuple(problems))
    program = result.typed
    selected = [a for a in program.assemblies if assembly is None or a.symbol.name == assembly]
    if assembly is not None and not selected:
        names = ", ".join(a.symbol.name for a in program.assemblies) or "none"
        problems.append(
            diag.error("E_UNKNOWN_ASSEMBLY", f"no assembly '{assembly}' (assemblies: {names})")
        )
        return KinematicsResult(result, (), tuple(problems))
    values: dict[str, Any] = {}
    if program.unknowns:
        solved = solve_program(program)
        problems.extend(solved.diagnostics)
        if not solved.ok:
            return KinematicsResult(result, (), tuple(problems))
        values = dict(solved.values)
    coordinates: dict[str, Quantity] = {}
    for item in pose or []:
        name, sep, text = item.partition("=")
        try:
            if not sep:
                raise ValueError("expected NAME=VALUE")
            coordinates[name.strip()] = Quantity.parse(text)
        except (ValueError, UnknownUnitError) as exc:
            problems.append(diag.error("E_SET_INVALID", f"--pose '{item}': {exc}"))
    if diag.has_errors(problems):
        return KinematicsResult(result, (), tuple(problems))
    out: list[dict[str, Any]] = []
    for a in selected:
        lowered = lower_assembly(program, a, values)
        problems.extend(lowered.diagnostics)
        if not lowered.ok or lowered.model is None:
            continue
        model = lowered.model
        posed = model.pose(coordinates)
        joint_spans = {j.name: j.span for j in a.joints}
        problems.extend(
            replace(d, span=next((joint_spans[x] for x in d.subjects if x in joint_spans), a.span))
            for d in posed.diagnostics
        )
        frames = {}
        if posed.ok:
            for inst in model.instances:
                for i in inst.definition.interfaces:
                    t = model.interface_frame(InterfaceRef(inst.id, i.name), posed.placements)
                    frames[f"{inst.id}.{i.name}"] = {
                        "origin_mm": [round(v * 1000, 9) for v in t.translation],
                        "z_axis": [round(v, 12) for v in t.z_axis],
                    }
        out.append(
            {
                "name": a.symbol.name,
                "pose": {k: str(v) for k, v in sorted(coordinates.items())},
                "graph": model.to_json(),
                "interfaces": frames,
            }
        )
    return KinematicsResult(result, tuple(out), tuple(problems))


def wiring(result: CompileResult) -> dict[str, tuple[CableRun, ...]]:
    """The cables of each assembly, with the address of each chained device (ADR-028)."""
    if not result.ok or result.typed is None:
        return {}
    parts = {p.symbol.name: p for p in result.typed.parts}
    return {
        a.symbol.name: table(a, parts, result.typed.boards)
        for a in result.typed.assemblies
        if a.cables
    }


# ---- build (milestone 2) -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class PartBuild:
    name: str
    geometry: dict[str, Any] | None  # Geometry IR as JSON
    solid: dict[str, Any] | None  # measured validity report
    exports: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class BuildResult:
    check: CompileResult
    parts: tuple[PartBuild, ...]
    diagnostics: tuple[Diagnostic, ...]  # check diagnostics followed by build ones
    solution: SolveReport | None = None  # when unknowns were solved before building
    assemblies: tuple[dict[str, Any], ...] = ()
    laser_cuts: tuple[dict[str, Any], ...] = ()  # summary and exported SVG files
    boards: tuple[dict[str, Any], ...] = ()  # summary and exported KiCad/JLCPCB files

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)

    def report(self) -> dict[str, Any]:
        return {
            "format_version": REPORT_FORMAT_VERSION,
            "file": self.check.filename,
            "ok": self.ok,
            "solution": self.solution.to_json() if self.solution else None,
            "assemblies": list(self.assemblies),
            "laser_cuts": list(self.laser_cuts),
            "boards": list(self.boards),
            "parts": [
                {
                    "name": p.name,
                    "geometry": p.geometry,
                    "solid": p.solid,
                    "exports": list(p.exports),
                }
                for p in self.parts
            ],
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }

    def render(self) -> str:
        return "\n".join(d.render(self.check.source) for d in self.diagnostics)


def parse_assignment(
    program: TypedProgram, items: list[str]
) -> tuple[dict[str, Any], list[Diagnostic]]:
    """Parse ``name=40mm`` items into SI values for the program's unknowns."""
    unknowns = {u.symbol.qualified: u for u in program.unknowns}
    values: dict[str, Any] = {}
    problems: list[Diagnostic] = []
    for item in items:
        name, sep, text = item.partition("=")
        name = name.strip()
        if not sep or name not in unknowns:
            problems.append(
                diag.error(
                    "E_SET_UNKNOWN",
                    f"--set '{item}': no unknown named '{name}'"
                    + (f" (unknowns: {', '.join(sorted(unknowns))})" if unknowns else ""),
                )
            )
            continue
        try:
            q = Quantity.parse(text)
        except (ValueError, UnknownUnitError) as exc:
            problems.append(diag.error("E_SET_INVALID", f"--set '{item}': {exc}"))
            continue
        declared = unknowns[name].type
        if isinstance(declared, QuantityType) and declared.dimension != q.dimension:
            problems.append(
                diag.error(
                    "E_SET_INVALID",
                    f"--set '{item}': '{name}' is {declared.dimension.name()}, "
                    f"got {q.dimension.name()}",
                )
            )
            continue
        values[name] = q.si
    return values, problems


def build(
    result: CompileResult,
    out_dir: str | Path | None,
    *,
    part: str | None = None,
    assignment: dict[str, Any] | None = None,
    formats: tuple[str, ...] = ("step", "stl", "svg", "pcb"),
) -> BuildResult:
    """Lower each part to the Geometry IR, realise it with build123d, validate and export.

    Laser cuts are sliced into panels, nested on sheets and exported as SVG. With
    ``"view"`` in ``formats``, each laser report also carries ``view3d``: a mesh
    of the plates laid flat. Boards are checked and, with ``"pcb"``, exported for
    KiCad and JLCPCB (ADR-024).
    """
    problems: list[Diagnostic] = list(result.diagnostics)
    if not result.ok or result.typed is None:
        return BuildResult(result, (), tuple(problems))
    program = result.typed
    selected = [p for p in program.parts if part is None or p.symbol.name == part]
    cuts = [c for c in program.laser_cuts if part is None or c.symbol.name == part]
    boards = [b for b in program.boards if part is None or b.symbol.name == part]
    if part is not None and not selected and not cuts and not boards:
        names = (
            ", ".join(
                [p.symbol.name for p in program.parts]
                + [c.symbol.name for c in program.laser_cuts]
                + [b.symbol.name for b in program.boards]
            )
            or "none"
        )
        problems.append(diag.error("E_UNKNOWN_PART", f"no part '{part}' (parts: {names})"))
        return BuildResult(result, (), tuple(problems))
    try:
        # Imported lazily: the CAD backend is an optional extra.
        import ptahcad.backends.build123d  # noqa: F401, PLC0415
    except ImportError:  # pragma: no cover - the cad extra is installed in CI
        problems.append(
            diag.error(
                "E_BACKEND_MISSING",
                "the build123d backend is not installed",
                hint="install the 'cad' extra: uv sync --extra cad",
            )
        )
        return BuildResult(result, (), tuple(problems))

    values = dict(assignment or {})
    missing = [u for u in program.unknowns if u.symbol.qualified not in values]
    solved: SolveReport | None = None
    if missing:
        solved = solve_program(program)
        problems.extend(solved.diagnostics)
        if not solved.ok:
            return BuildResult(result, (), tuple(problems), solved)
        values = {**solved.values, **values}

    profiles = _profiles(program, values, problems)
    laser_reports: list[dict[str, Any]] = []
    if "svg" in formats:
        for cut in cuts:
            from ptahcad.backends.build123d import realise  # noqa: PLC0415 - optional backend
            from ptahcad.laser.cut import make_laser_cut  # noqa: PLC0415 - needs cad + topo

            cut_made = make_laser_cut(program, cut, values, profiles, realise=realise)
            problems.extend(cut_made.diagnostics)
            laser_reports.append(_export_laser(cut_made, out_dir))
            if "view" in formats and cut_made.ok:
                from ptahcad.laser.view3d import plates_view  # noqa: PLC0415 - topo extra

                laser_reports[-1]["view3d"] = plates_view(list(cut_made.panels), cut_made.thickness)

    board_reports = [
        _export_board(
            program, board, values, out_dir=out_dir, source=result.filename, problems=problems
        )
        for board in (boards if "pcb" in formats else ())
    ]

    built: list[PartBuild] = []
    solids: dict[str, Any] = {}
    clear = {} if part is not None else _keep_clear_zones(program, values, problems, profiles)
    for p in selected:
        if p.geometry is None and p.category == "component":
            continue  # a purchased component without a modelled envelope
        part_build, solid = _build_part(program, p, values, out_dir, formats, problems, profiles)
        built.append(part_build)
        if solid is not None:
            solids[p.symbol.name] = solid
    assemblies: list[dict[str, Any]] = []
    if part is None:
        for lowered_asm in lower_assemblies(program, values):
            problems.extend(lowered_asm.diagnostics)
            if lowered_asm.ok:
                checked, found = _check_assembly(lowered_asm, solids, out_dir, clear)
                problems.extend(found)
                assemblies.append(checked)
    return BuildResult(
        result,
        tuple(built),
        tuple(problems),
        solved,
        tuple(assemblies),
        tuple(laser_reports),
        tuple(board_reports),
    )


def _export_board(
    program: TypedProgram,
    board: TBoard,
    values: dict[str, Any],
    *,
    out_dir: str | Path | None,
    source: str,
    problems: list[Diagnostic],
) -> dict[str, Any]:
    """KiCad netlist and board, JLCPCB BOM and placement, JSON summary (ADR-024)."""
    made = make_board(program, board, values)
    problems.extend(made.diagnostics)
    report = made.summary()
    exports: list[dict[str, Any]] = []
    if out_dir is not None and made.model is not None and made.ok:
        directory = Path(out_dir)
        directory.mkdir(parents=True, exist_ok=True)
        files = {
            f"{made.name}.net": netlist(made.model, Path(source).name),
            f"{made.name}.kicad_pcb": kicad_pcb(made.model),
            f"{made.name}-bom.csv": bom_csv(made.model),
            f"{made.name}-cpl.csv": cpl_csv(made.model),
            f"{made.name}-pcb.json": json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        }
        for filename, text in files.items():
            path = directory / filename
            path.write_text(text, encoding="utf-8")
            exports.append({"format": path.suffix.lstrip("."), "path": str(path)})
        filled, found = kicad_fill(
            directory / f"{made.name}.kicad_pcb", directory / f"{made.name}.net", made.span
        )
        report["kicad"] = filled
        problems.extend(found)
        if "path" in filled:
            exports.append({"format": "kicad_pcb", "path": filled["path"]})
    return {**report, "exports": exports}


def _export_laser(made: Any, out_dir: str | Path | None) -> dict[str, Any]:
    """Write one SVG per sheet and a JSON summary; return the summary with the paths."""
    report = made.summary()
    exports: list[dict[str, Any]] = []
    if out_dir is not None and made.ok:
        directory = Path(out_dir)
        directory.mkdir(parents=True, exist_ok=True)
        many = len(made.svgs) > 1
        for i, svg in enumerate(made.svgs, start=1):
            path = directory / (f"{made.name}-sheet{i}.svg" if many else f"{made.name}.svg")
            path.write_text(svg, encoding="utf-8")
            exports.append({"format": "svg", "path": str(path)})
        path = directory / f"{made.name}.json"
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        exports.append({"format": "json", "path": str(path)})
    return {**report, "exports": exports}


def _profiles(
    program: TypedProgram, values: dict[str, Any], problems: list[Diagnostic]
) -> dict[str, Profile]:
    """Solve every sketch once; their diagnostics join ``problems``."""
    profiles: dict[str, Profile] = {}
    for sketch in solve_sketches(program, values) if program.sketches else ():
        problems.extend(sketch.diagnostics)
        if sketch.profile is not None:
            profiles[sketch.name] = sketch.profile
    return profiles


def _build_part(  # noqa: PLR0917 - internal helper of build()
    program: TypedProgram,
    p: TPart,
    values: dict[str, Any],
    out_dir: str | Path | None,
    formats: tuple[str, ...],
    problems: list[Diagnostic],
    profiles: dict[str, Profile] | None = None,
) -> tuple[PartBuild, Any]:
    from ptahcad.backends.build123d import (  # noqa: PLC0415 - optional backend
        export_3mf,
        export_step,
        export_stl,
        realise,
        validate,
    )

    if profiles is None:
        profiles = _profiles(program, values, problems)
    lowered = lower_part(program, p, values, profiles)
    problems.extend(lowered.diagnostics)
    if lowered.shape is None:
        return PartBuild(p.symbol.name, None, None, ()), None
    realised = realise(lowered.shape)
    problems.extend(realised.diagnostics)
    if realised.part is None:
        return PartBuild(p.symbol.name, geometry_json(lowered.shape), None, ()), None
    report = validate(realised.part, f"part '{p.symbol.name}'")
    problems.extend(report.diagnostics)
    exports: list[dict[str, Any]] = []
    if out_dir is not None and not diag.has_errors(report.diagnostics):
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        for fmt in formats:
            writer = {"step": export_step, "stl": export_stl, "3mf": export_3mf}.get(fmt)
            if writer is None:
                continue  # svg is for laser cuts, pcb for boards
            path = target / f"{p.symbol.name}.{fmt}"
            exported = writer(realised.part, path)
            problems.extend(exported.diagnostics)
            exports.append(exported.to_json())
    part_build = PartBuild(
        p.symbol.name, geometry_json(lowered.shape), report.to_json(), tuple(exports)
    )
    return part_build, realised.part


def _keep_clear_zones(
    program: TypedProgram,
    values: dict[str, Any],
    problems: list[Diagnostic],
    profiles: dict[str, Profile] | None,
) -> dict[str, Any]:
    zones: dict[str, Any] = {}
    for p in program.parts:
        if p.keep_clear is not None:
            zone = _build_keep_clear(program, p, values, problems, profiles)
            if zone is not None:
                zones[p.symbol.name] = zone
    return zones


def _build_keep_clear(
    program: TypedProgram,
    p: TPart,
    values: dict[str, Any],
    problems: list[Diagnostic],
    profiles: dict[str, Profile] | None,
) -> Any:
    """The realised ``keep_clear`` solid of a part, in its own frame (ADR-030)."""
    from ptahcad.backends.build123d import realise  # noqa: PLC0415 - optional backend

    assert p.keep_clear is not None
    lowered = lower_solid(program, p.keep_clear, f"{p.symbol.name}.keep_clear", values, profiles)
    problems.extend(lowered.diagnostics)
    if lowered.shape is None:
        return None
    realised = realise(lowered.shape)
    problems.extend(realised.diagnostics)
    return realised.part


def _keep_clear_warnings(checks: list[dict[str, Any]], poses: int) -> list[Diagnostic]:
    """One warning per body inside a keep-clear zone, at its worst pose."""
    found: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for c in checks:
        if c["inside_mm3"] > 1e-3:
            found.setdefault((c["zone"], c["body"]), []).append(c)
    out: list[Diagnostic] = []
    for (zone, body), hits in found.items():
        worst = max(hits, key=lambda c: c["inside_mm3"])
        where = ", ".join(f"{k} = {v}" for k, v in worst["pose"].items())
        when = "at every checked pose" if len(hits) == poses else f"at {len(hits)} of {poses} poses"
        out.append(
            diag.warning(
                "W_ASM_KEEP_CLEAR",
                f"'{body}' enters the space '{zone}' must keep clear, {when} "
                f"(at most {worst['inside_mm3']:.1f} mm^3, at {where})",
                subjects=(zone, body),
                hint="move it, or the mount of the object (keep_clear: connectors, airflow, "
                "cables)",
            )
        )
    return out


def _poses(model: SystemModel) -> list[dict[str, Quantity]]:
    """Rest, then each free joint alone at each of its limits (coupled ones follow)."""
    poses: list[dict[str, Quantity]] = [{}]
    for joint in model.free_joints:
        assert joint.limits is not None
        for bound in joint.limits:
            if bound.si != 0:
                poses.append({joint.id: bound})
    return poses


def _check_assembly(
    lowered: LoweredAssembly,
    solids: dict[str, Any],
    out_dir: str | Path | None,
    clear: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[Diagnostic]]:
    """Place the part solids, look for interference on a pose grid, export a STEP."""
    import build123d as bd  # noqa: PLC0415

    from ptahcad.backends.build123d.assembly import (  # noqa: PLC0415 - optional backend
        apart,
        compound,
        interference_mm3,
        place,
    )

    model = lowered.model
    assert model is not None
    problems: list[Diagnostic] = []
    placed = [i.id for i in model.instances if lowered.parts[i.id].symbol.name in solids]
    pairs = [
        (a, b)
        for k, a in enumerate(placed)
        for b in placed[k + 1 :]
        if model.body_of(a).id != model.body_of(b).id
    ]
    clear = clear or {}
    zones = [i.id for i in model.instances if lowered.parts[i.id].symbol.name in clear]
    checks: list[dict[str, Any]] = []
    clear_checks: list[dict[str, Any]] = []
    for pose in _poses(model):
        result = model.pose(pose)
        where = {
            i: place(solids[lowered.parts[i].symbol.name], t.rotation, t.translation)
            for i, t in result.placements.items()
            if i in placed
        }
        boxes = {i: solid.bounding_box() for i, solid in where.items()}
        shown = {k: str(v) for k, v in pose.items()} or {"rest": "all joints at 0"}
        for a, b in pairs:
            volume = 0.0 if apart(boxes[a], boxes[b]) else interference_mm3(where[a], where[b])
            checks.append({"pose": shown, "pair": [a, b], "interference_mm3": round(volume, 6)})
            if volume > 1e-6:
                problems.append(
                    diag.warning(
                        "W_ASM_INTERFERENCE",
                        f"'{a}' and '{b}' overlap by {volume:.3f} mm^3 at "
                        + ", ".join(f"{k} = {v}" for k, v in shown.items()),
                        subjects=(a, b),
                    )
                )
        for z in zones:
            t = result.placements[z]
            zone = place(clear[lowered.parts[z].symbol.name], t.rotation, t.translation)
            zone_box = zone.bounding_box()
            for b in placed:
                if b == z:
                    continue
                volume = 0.0 if apart(zone_box, boxes[b]) else interference_mm3(zone, where[b])
                clear_checks.append({"pose": shown, "zone": z, "body": b, "inside_mm3": volume})
    problems.extend(_keep_clear_warnings(clear_checks, len(_poses(model))))
    exported = None
    if out_dir is not None and placed:
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"{lowered.name}.step"
        rest = [
            place(solids[lowered.parts[i].symbol.name], t.rotation, t.translation)
            for i, t in model.rest.items()
            if i in placed
        ]
        bd.export_step(compound(rest), str(path))
        back = bd.import_step(str(path))
        exported = {"path": str(path), "solids": len(back.solids())}
        # A part may hold several solids (three electrodes, two pads): count solids.
        written = sum(len(s.solids()) for s in rest)
        if len(back.solids()) != written:
            problems.append(
                diag.error(
                    "E_EXPORT_MISMATCH",
                    f"{path.name}: {len(back.solids())} solids re-imported, {written} written",
                )
            )
    return {
        "name": lowered.name,
        "kinematics": model.to_json(),
        "interference": checks,
        "keep_clear": [dict(c, inside_mm3=round(c["inside_mm3"], 3)) for c in clear_checks],
        "export": exported,
    }, problems


# ---- simulation (milestone 5) --------------------------------------------------


@dataclass(frozen=True, slots=True)
class SimResult:
    check: CompileResult
    assemblies: tuple[dict[str, Any], ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)

    def report(self) -> dict[str, Any]:
        return {
            "format_version": REPORT_FORMAT_VERSION,
            "file": self.check.filename,
            "ok": self.ok,
            "assemblies": list(self.assemblies),
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }

    def render(self) -> str:
        return "\n".join(d.render(self.check.source) for d in self.diagnostics)


def simulate(
    result: CompileResult,
    out_dir: str | Path,
    *,
    assembly: str | None = None,
    steps: int = 2000,
    kp: float | None = None,
    kv: float | None = None,
) -> SimResult:
    """Export each assembly to MJCF (with STL meshes) and check it in MuJoCo."""
    # Imported lazily: the CAD backend and MuJoCo are optional extras.
    from ptahcad.sim import mjcf  # noqa: PLC0415
    from ptahcad.sim.mass import part_masses  # noqa: PLC0415
    from ptahcad.sim.run import available, run  # noqa: PLC0415

    problems: list[Diagnostic] = list(result.diagnostics)
    if not result.ok or result.typed is None:
        return SimResult(result, (), tuple(problems))
    program = result.typed
    selected = [a for a in program.assemblies if assembly is None or a.symbol.name == assembly]
    if not selected:
        names = ", ".join(a.symbol.name for a in program.assemblies) or "none"
        what = f"no assembly '{assembly}'" if assembly else "nothing to simulate"
        problems.append(diag.error("E_UNKNOWN_ASSEMBLY", f"{what} (assemblies: {names})"))
        return SimResult(result, (), tuple(problems))
    if not available():  # pragma: no cover - the sim extra is installed in CI
        problems.append(
            diag.error(
                "E_SIM_MISSING",
                "MuJoCo is not installed",
                hint="install the 'sim' extra: uv sync --extra sim",
            )
        )
        return SimResult(result, (), tuple(problems))
    values: dict[str, Any] = {}
    if program.unknowns:
        solved = solve_program(program)
        problems.extend(solved.diagnostics)
        if not solved.ok:
            return SimResult(result, (), tuple(problems))
        values = dict(solved.values)

    target = Path(out_dir)
    mesh_dir = target / "meshes"
    out: list[dict[str, Any]] = []
    for a in selected:
        lowered = lower_assembly(program, a, values)
        problems.extend(lowered.diagnostics)
        if not lowered.ok or lowered.model is None:
            continue
        parts = {p.symbol.name: p for p in lowered.parts.values()}
        solids: dict[str, Any] = {}
        found: list[Diagnostic] = []
        for name, p in sorted(parts.items()):
            if p.geometry is None:
                continue
            _, solid = _build_part(program, p, values, mesh_dir, ("stl",), found)
            if solid is not None:
                solids[name] = solid
        masses, mass_problems = part_masses(program, parts, solids)
        found.extend(mass_problems)
        problems.extend(found)
        if diag.has_errors(found):
            continue
        meshes = {name: f"{name}.stl" for name in solids}
        model, export_problems = mjcf.to_mjcf(
            lowered,
            masses,
            meshes,
            kp=mjcf.DEFAULT_KP if kp is None else kp,
            kv=mjcf.DEFAULT_KV if kv is None else kv,
        )
        problems.extend(export_problems)
        if model is None:
            continue
        path = target / f"{a.symbol.name}.xml"
        path.write_text(model.xml, encoding="utf-8")
        checked, run_problems = run(path, model, lowered.model, _poses(lowered.model), steps)
        problems.extend(run_problems)
        out.append(
            {
                "name": a.symbol.name,
                "mjcf": str(path),
                "meshes": [str(mesh_dir / meshes[m]) for m in model.meshes],
                "parts": {k: v.to_json() for k, v in sorted(masses.items())},
                "joints": [
                    {"name": j.name, "type": j.kind, "body": j.body, "actuated": j.actuated}
                    for j in model.joints
                ],
                "checks": checked.to_json() if checked else None,
            }
        )
    return SimResult(result, tuple(out), tuple(problems))


def generate(
    result: CompileResult,
    name: str,
    *,
    assignment: dict[str, Any] | None = None,
    progress: Any = None,
    dry_run: bool = False,
    backend: str = "auto",
    verify: bool = False,
) -> Any:
    """Run the generative design of the ``generate`` block ``name`` (ADR-020, ADR-023).

    Returns a ``ptahcad.topology.GenerateResult``. ``progress(step, voxels, result)``
    is called after each iteration; returning False stops the run. ``backend``
    is numpy, torch or auto (torch on a GPU when there is one); ``verify``
    checks the final design with CalculiX when ``ccx`` is installed.
    """
    try:
        from ptahcad.topology import GenerateResult, make_generate  # noqa: PLC0415
    except ImportError:  # pragma: no cover - the topo extra is installed in CI
        raise RuntimeError(
            "generative design needs the 'topo' extra: uv sync --extra topo"
        ) from None
    problems: list[Diagnostic] = list(result.diagnostics)
    if not result.ok or result.typed is None:
        return GenerateResult(name, diagnostics=tuple(problems))
    program = result.typed
    block = next((g for g in program.generates if g.symbol.name == name), None)
    if block is None:
        names = ", ".join(g.symbol.name for g in program.generates) or "none"
        problems.append(
            diag.error("E_UNKNOWN_PART", f"no generate block '{name}' (blocks: {names})")
        )
        return GenerateResult(name, diagnostics=tuple(problems))
    values = dict(assignment or {})
    if program.unknowns and any(u.symbol.qualified not in values for u in program.unknowns):
        solved = solve_program(program)
        problems.extend(solved.diagnostics)
        if not solved.ok:
            return GenerateResult(name, diagnostics=tuple(problems))
        values = {**solved.values, **values}
    profiles = _profiles(program, values, problems)
    made = make_generate(
        program, block, values, profiles, progress, dry_run=dry_run, backend=backend, verify=verify
    )
    made.diagnostics = tuple(problems) + made.diagnostics
    return made


# ---- circuit simulation (ADR-025) ------------------------------------------------


@dataclass(frozen=True, slots=True)
class CircuitResult:
    check: CompileResult
    boards: tuple[dict[str, Any], ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)

    def report(self) -> dict[str, Any]:
        return {
            "format_version": REPORT_FORMAT_VERSION,
            "file": self.check.filename,
            "ok": self.ok,
            "boards": list(self.boards),
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }

    def render(self) -> str:
        return "\n".join(d.render(self.check.source) for d in self.diagnostics)


def circuits(
    result: CompileResult,
    *,
    board: str | None = None,
    run_transient: bool = True,
    spice: bool = True,
) -> CircuitResult:
    """Simulate the circuit of each board that has electrical models (ADR-025):
    operating point, transient if the board sets ``simulate``, ngspice check."""
    from ptahcad.circuit.report import simulate  # noqa: PLC0415 - numpy only when simulating

    problems: list[Diagnostic] = list(result.diagnostics)
    chosen = _chosen_boards(result, board, problems)
    if chosen is None:
        return CircuitResult(result, (), tuple(problems))
    program, selected, values = chosen
    reports: list[dict[str, Any]] = []
    for b in selected:
        made = make_board(program, b, values)
        if made.model is None or made.model.circuit is None:
            problems.extend(d for d in made.diagnostics if d.severity is diag.Severity.ERROR)
            reports.append({"name": b.symbol.name, "simulated": False})
            continue
        report, found = simulate(made.model.circuit, run_transient=run_transient, spice=spice)
        problems.extend(found)
        reports.append({**report, "simulated": True})
    return CircuitResult(result, tuple(reports), tuple(problems))


def _chosen_boards(
    result: CompileResult, board: str | None, problems: list[Diagnostic]
) -> tuple[TypedProgram, list[TBoard], dict[str, Any]] | None:
    """The boards to work on, and the solved unknowns, or None after an error."""
    if not result.ok or result.typed is None:
        return None
    program = result.typed
    selected = [b for b in program.boards if board is None or b.symbol.name == board]
    if board is not None and not selected:
        names = ", ".join(b.symbol.name for b in program.boards) or "none"
        problems.append(diag.error("E_UNKNOWN_BOARD", f"no board '{board}' (boards: {names})"))
        return None
    values: dict[str, Any] = {}
    if program.unknowns:
        solved = solve_program(program)
        problems.extend(solved.diagnostics)
        if not solved.ok:
            return None
        values = dict(solved.values)
    return program, selected, values


# ---- a board from its program to its order (ADR-033) --------------------------------------


@dataclass(frozen=True)
class OrderResult:
    check: CompileResult
    boards: tuple[dict[str, Any], ...]  # ptahcad.electronics.order.Order, as JSON
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        """Every board asked for can be ordered."""
        done = bool(self.boards) and all(b["ok"] for b in self.boards)
        return done and not diag.has_errors(self.diagnostics)

    def report(self) -> dict[str, Any]:
        return {
            "format_version": REPORT_FORMAT_VERSION,
            "file": self.check.filename,
            "ok": self.ok,
            "boards": list(self.boards),
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }


def _missing_libraries() -> Diagnostic | None:
    """What to install before a board can be placed or ordered."""
    from ptahcad.electronics import tools  # noqa: PLC0415 - only for boards

    names = ", ".join(tools.missing_libraries())
    text = f"the electronics need Python libraries that are not installed: {names}"
    hint = "install the 'pcb' extra: uv sync --extra pcb"
    return diag.error("E_ELECTRONICS_TOOL", text, hint=hint) if names else None


def orders(
    result: CompileResult,
    out_dir: str | Path,
    *,
    board: str | None = None,
    language: str = "en",
    online: bool = True,
    seconds: int = 240,
    say: Callable[[str, str], None] = lambda _board, _step: None,
) -> OrderResult:
    """Draw, check and export each board for its house; one folder per board."""
    if missing := _missing_libraries():
        return OrderResult(result, (), (*result.diagnostics, missing))
    from ptahcad.electronics import order, stock, tools  # noqa: PLC0415 - numerical stack
    from ptahcad.electronics.job import job_of  # noqa: PLC0415
    from ptahcad.electronics.route import RouteError  # noqa: PLC0415
    from ptahcad.electronics.rules import RuleError  # noqa: PLC0415
    from ptahcad.electronics.words import Words  # noqa: PLC0415
    from ptahcad.pcb.footprints import board_pads  # noqa: PLC0415
    from ptahcad.pcb.kicad_run import footprint_dirs  # noqa: PLC0415

    problems: list[Diagnostic] = list(result.diagnostics)
    chosen = _chosen_boards(result, board, problems)
    if chosen is None:
        return OrderResult(result, (), tuple(problems))
    program, selected, values = chosen
    if not selected:
        problems.append(diag.error("E_UNKNOWN_BOARD", "no board in this program"))
        return OrderResult(result, (), tuple(problems))
    for tool in tools.missing_for_order():
        text = f"{tool.name} is not installed: {tool.role}"
        problems.append(diag.error("E_ELECTRONICS_TOOL", text, hint=tool.install))
    if diag.has_errors(problems):
        return OrderResult(result, (), tuple(problems))
    known = stock.load()
    done: list[dict[str, Any]] = []
    for b in selected:
        name = b.symbol.name
        folder = Path(out_dir) / name
        exported = _export_board(
            program,
            b,
            values,
            out_dir=folder / "work",
            source=result.filename,
            problems=problems,
        )
        # Said again, and better, once the tracks are drawn and checked by the house's rules.
        problems[:] = [
            d for d in problems if d.code not in ("W_PCB_KICAD_DRC", "W_PCB_UNCONNECTED")
        ]
        model = make_board(program, b, values).model
        path = exported.get("kicad", {}).get("path")
        if model is None or path is None:
            continue
        try:
            job = job_of(model)
            if online:
                numbers = [n for n in stock.wanted(model) if stock.is_old(known.get(n))]
                lost = stock.refresh(numbers, known) if numbers else []
                if lost:
                    text = f"stock not read for {', '.join(lost)}"
                    problems.append(diag.warning("W_STOCK_UNREAD", text, b.span))
            made = order.order(
                job,
                Path(path),
                board_pads(model, footprint_dirs()),
                folder,
                known=known,
                words=Words(language),
                seconds=seconds,
                say=lambda step, name=name: say(name, step),  # type: ignore[misc]
            )
        except RuleError as exc:
            hint = "import pcb.fab as fab; in the board: fab = fab.jlcpcb(4)"
            problems.append(diag.error("E_PCB_NO_RULES", str(exc), b.span, hint=hint))
            continue
        except RouteError as exc:
            problems.append(diag.error("E_ELECTRONICS_TOOL", str(exc), b.span))
            continue
        done.append({**made.to_json(Words(language)), "folder": str(folder)})
    return OrderResult(result, tuple(done), tuple(problems))


@dataclass(frozen=True)
class FirmwareResult:
    check: CompileResult
    boards: tuple[dict[str, Any], ...]  # ptahcad.electronics.program.Program, as JSON
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        """Every board asked for has a program that fits it, and does what it must."""
        done = bool(self.boards) and all(b["ok"] for b in self.boards)
        return done and not diag.has_errors(self.diagnostics)

    def report(self) -> dict[str, Any]:
        return {
            "format_version": REPORT_FORMAT_VERSION,
            "file": self.check.filename,
            "ok": self.ok,
            "boards": list(self.boards),
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }


def firmwares(
    result: CompileResult,
    out_dir: str | Path,
    *,
    board: str | None = None,
    language: str = "en",
    attempt: bool = True,
    say: Callable[[str], None] = lambda _board: None,
) -> FirmwareResult:
    """Write the file that goes into the chip of each board, once tried on a simulated one."""
    if missing := _missing_libraries():
        return FirmwareResult(result, (), (*result.diagnostics, missing))
    from ptahcad.electronics.words import Words  # noqa: PLC0415 - extra 'pcb'

    problems: list[Diagnostic] = list(result.diagnostics)
    words, done = Words(language), list[dict[str, Any]]()
    for name, told in _programs(result, board, problems):
        if attempt:
            say(name)
        program = told.attempt() if attempt else told
        path = program.write(Path(out_dir))
        found = [f.to_json(words) for f in program.problems(words)]
        done.append({"board": name, **program.to_json(words), "findings": found, "path": str(path)})
    return FirmwareResult(result, tuple(done), tuple(problems))


def virtual_board(
    result: CompileResult, board: str | None = None
) -> tuple[Virtual | None, tuple[Diagnostic, ...]]:
    """A board that runs in this computer: its very program, on a simulated chip."""
    if missing := _missing_libraries():
        return None, (*result.diagnostics, missing)
    from ptahcad.electronics.virtual import Virtual  # noqa: PLC0415 - extra 'pcb'

    problems: list[Diagnostic] = list(result.diagnostics)
    programs = [p for _, p in _programs(result, board, problems)]
    if programs and programs[0].fits:
        return Virtual(programs[0]), tuple(problems)
    if programs:
        text = "the program does not fit this board: ptahcad firmware says why"
        problems.append(diag.error("E_PCB_NO_PROGRAM", text))
    return None, tuple(problems)


def _programs(
    result: CompileResult, board: str | None, problems: list[Diagnostic]
) -> list[tuple[str, BoardProgram]]:
    """The boards that tell their chip what to do, each with its program."""
    from ptahcad.electronics.program import program_of  # noqa: PLC0415 - extra 'pcb'

    chosen = _chosen_boards(result, board, problems)
    if chosen is None:
        return []
    checked, selected, values = chosen
    out = []
    for b in selected:
        made = make_board(checked, b, values)
        problems.extend(made.diagnostics)
        if made.model and (program := program_of(made.model)):
            out.append((b.symbol.name, program))
    if not out and not diag.has_errors(problems):
        names = ", ".join(b.symbol.name for b in selected) or "none"
        text = f"no board tells what its chip has to do (boards: {names})"
        hint = "import pcb.program as run; in the board: program = run.program(...)"
        problems.append(diag.error("E_PCB_NO_PROGRAM", text, hint=hint))
    return out


# ---- automatic placement (ADR-026) ------------------------------------------------------


@dataclass(frozen=True)
class PlacementResult:
    check: CompileResult
    boards: tuple[Any, ...]  # ptahcad.pcb.place.Placement and the board's outline
    diagnostics: tuple[Diagnostic, ...]
    source: str | None = None  # the program with the new positions written in

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)

    def report(self) -> dict[str, Any]:
        return {
            "format_version": REPORT_FORMAT_VERSION,
            "file": self.check.filename,
            "ok": self.ok,
            "boards": [_placement_json(p, m) for p, m in self.boards],
            "source": self.source,
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }


def _rect(r: tuple[float, float, float, float] | None) -> list[float] | None:
    return None if r is None else [round(v, 4) for v in r]


def _placement_json(placement: Any, model: Any) -> dict[str, Any]:
    values = {c.ref: c.value for c in model.chips}
    return {
        "name": placement.board,
        "legal": placement.legal,
        "better": placement.better,
        "before": placement.before.to_json(),
        "after": placement.after.to_json(),
        "outline": [[round(x, 4), round(y, 4)] for x, y in model.outline],
        "cutouts": [[[round(x, 4), round(y, 4)] for x, y in c] for c in model.cutouts],
        "holes": [[round(v, 4) for v in h] for h in model.holes],
        "parts": [
            {
                "ref": m.ref,
                "value": values[m.ref],
                "side": m.side,
                "fixed": m.fixed,
                "before": dict(zip(("x_mm", "y_mm", "rotation_deg"), m.before, strict=True)),
                "after": dict(zip(("x_mm", "y_mm", "rotation_deg"), m.after, strict=True)),
                "before_rect": _rect(m.before_rect),
                "after_rect": _rect(m.after_rect),
            }
            for m in placement.moves
        ],
        "nets": [{"name": n, "refs": list(refs)} for n, refs in placement.nets],
        "pins": [c.to_json() for c in placement.pins],
        "links_before": _links_json(placement.links_before),
        "links_after": _links_json(placement.links_after),
    }


def _links_json(links: Any) -> list[dict[str, Any]]:
    """The connections still to draw, pad to pad."""
    return [
        {
            "net": k.net,
            "a": [round(v, 3) for v in k.a],
            "b": [round(v, 3) for v in k.b],
            "refs": list(k.ends),
        }
        for k in links
    ]


def placements(
    result: CompileResult,
    *,
    board: str | None = None,
    clearance_mm: float = 0.25,
    seed: int = 1,
    heat: float = 1.0,
    effort: float = 1.0,
) -> PlacementResult:
    """Place the movable components of each board (ADR-026) and write the new
    positions into the program's ``pcb.put`` calls. The pads come from KiCad's
    footprints when they are found."""
    if missing := _missing_libraries():
        return PlacementResult(result, (), (*result.diagnostics, missing))
    from ptahcad.electronics.job import job_of  # noqa: PLC0415 - only when placing
    from ptahcad.electronics.legend import reserved  # noqa: PLC0415
    from ptahcad.electronics.pour import flows  # noqa: PLC0415
    from ptahcad.pcb.footprints import board_pads  # noqa: PLC0415
    from ptahcad.pcb.kicad_run import footprint_dirs  # noqa: PLC0415
    from ptahcad.pcb.place import place  # noqa: PLC0415

    problems: list[Diagnostic] = list(result.diagnostics)
    chosen = _chosen_boards(result, board, problems)
    if chosen is None:
        return PlacementResult(result, (), tuple(problems))
    program, selected, values = chosen
    done: list[tuple[Any, Any]] = []
    for b in selected:
        made = make_board(program, b, values)
        if made.model is None:
            problems.extend(d for d in made.diagnostics if d.severity is diag.Severity.ERROR)
            continue
        pads = board_pads(made.model, footprint_dirs())
        kept = reserved(made.model, pads)
        job = job_of(made.model) if made.model.fab else None
        placed = place(
            made.model,
            clearance=clearance_mm,
            seed=seed,
            pads=pads,
            kept=kept,
            flows=flows(job) if job else (),
            spacing=job.fab.spacing if job else (),
            heat=heat,
            effort=effort,
        )
        done.append((placed, made.model))
    moves = {m.ref: m.after for p, _ in done for m in p.moves if not m.fixed}
    pins = {c.net: (c.before, c.after, c.function) for p, _ in done for c in p.pins}
    text, skipped = placed_source(result.source, moves, result.filename, pins)
    if skipped:
        problems.append(
            diag.warning(
                "W_PCB_PLACEMENT_NOT_WRITTEN",
                "no pcb.put call with a written designator and position, or no written "
                '("NET", "PIN", "FUNCTION"), for '
                + ", ".join(skipped)
                + ": what is new for them is in the report only",
            )
        )
    return PlacementResult(result, tuple(done), tuple(problems), text)


def _mm(v: float) -> str:
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0mm" if text in ("-0", "0", "") else f"{text}mm"


def _deg(v: float) -> str:
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return f"{text or 0}deg"


def placed_source(
    source: str,
    moves: dict[str, tuple[float, float, float]],
    filename: str = "<input>",
    pins: dict[str, tuple[str, str, str]] | None = None,
) -> tuple[str, list[str]]:
    """Write positions into the ``put(chip, "REF", (x, y), rotation = ...)`` calls
    of the source, and pins into its ``("NET", "PIN", "FUNCTION")`` tuples (``pins``: old
    pin, new pin, function, by net); return the new text and what was found nowhere."""
    from ptahcad.syntax import ast  # noqa: PLC0415

    parsed = parse(source, filename)
    if parsed.program is None:
        return source, sorted(moves)
    wanted = {n: p for n, p in (pins or {}).items() if p[0] != p[1]}
    edits: list[tuple[int, int, str]] = []
    found: set[str] = set()

    def visit(node: object) -> None:
        if isinstance(node, ast.Call):
            _edit_put(node, moves, edits, found)
        if isinstance(node, ast.TupleExpr):
            _edit_pin(node, pins or {}, edits, found)
        if isinstance(node, tuple | list):
            for item in node:
                visit(item)
        elif hasattr(node, "__dataclass_fields__"):
            for name in node.__dataclass_fields__:
                visit(getattr(node, name))

    visit(parsed.program)
    text = source
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text, sorted((set(moves) | set(wanted)) - found)


def _literal(expr: Any) -> bool:
    from ptahcad.syntax import ast  # noqa: PLC0415

    if isinstance(expr, ast.Unary):
        return _literal(expr.operand)
    return isinstance(expr, ast.Quantity | ast.Number)


def _edit_pin(
    node: Any,
    pins: dict[str, tuple[str, str, str]],
    edits: list[tuple[int, int, str]],
    found: set[str],
) -> None:
    from ptahcad.syntax import ast  # noqa: PLC0415

    texts = [t.value if isinstance(t, ast.Text) else None for t in node.items]
    if len(texts) not in {2, 3} or None in texts or texts[0] not in pins:
        return
    before, after, function = pins[texts[0]]
    if texts[1] != before:
        return
    found.add(texts[0])
    for item, new in zip(node.items[1:], (after, function), strict=False):
        edits.append((item.span.start, item.span.end, f'"{new}"'))


def _edit_put(
    call: Any,
    moves: dict[str, tuple[float, float, float]],
    edits: list[tuple[int, int, str]],
    found: set[str],
) -> None:
    from ptahcad.syntax import ast  # noqa: PLC0415

    callee = call.callee
    name = callee.name if isinstance(callee, ast.Name | ast.Member) else None
    if name != "put":
        return
    positional = [a for a in call.arguments if a.name is None]
    named = {a.name: a for a in call.arguments if a.name is not None}
    ref_arg = named.get("ref") or (positional[1] if len(positional) > 1 else None)
    at_arg = named.get("at") or (positional[2] if len(positional) > 2 else None)
    if ref_arg is None or at_arg is None or not isinstance(ref_arg.value, ast.Text):
        return
    ref = ref_arg.value.value
    if ref not in moves or ref in found:
        return
    rot_arg = named.get("rotation") or (positional[3] if len(positional) > 3 else None)
    # Only written numbers are replaced: a position computed from parameters
    # or inside a function is the designer's, and stays.
    if not isinstance(at_arg.value, ast.TupleExpr) or not all(
        _literal(v) for v in at_arg.value.items
    ):
        return
    if rot_arg is not None and not _literal(rot_arg.value):
        return
    found.add(ref)
    x, y, rotation = moves[ref]
    at = at_arg.value.span
    edits.append((at.start, at.end, f"({_mm(x)}, {_mm(y)})"))
    if rot_arg is not None:
        edits.append((rot_arg.value.span.start, rot_arg.value.span.end, _deg(rotation)))
    elif abs(rotation) > 1e-9:
        edits.append((at.end, at.end, f", rotation = {_deg(rotation)}"))
