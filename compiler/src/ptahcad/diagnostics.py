"""Structured, source-located diagnostics.

Every error the compiler can report is a :class:`Diagnostic` with a stable
``code``. Codes are part of the public contract: tools and LLM agents match on
them, so a code is never reused for a different meaning (see ADR-010).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    NOTE = "note"


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """A half-open character range ``[start, end)`` with 1-based line/column."""

    file: str
    start: int
    end: int
    line: int
    column: int
    end_line: int
    end_column: int

    def to_json(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "start": self.start,
            "end": self.end,
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "end_column": self.end_column,
        }

    def __str__(self) -> str:
        return f"{self.file}:{self.line}:{self.column}"


@dataclass(frozen=True, slots=True)
class Related:
    """A secondary location that explains a diagnostic (e.g. a prior definition)."""

    message: str
    span: SourceSpan

    def to_json(self) -> dict[str, Any]:
        return {"message": self.message, "span": self.span.to_json()}


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    severity: Severity
    message: str
    span: SourceSpan | None = None
    hint: str | None = None
    related: tuple[Related, ...] = field(default_factory=tuple)
    subjects: tuple[
        str, ...
    ] = ()  # model entities concerned (System IR ids), when there is no span

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
            "span": self.span.to_json() if self.span else None,
        }
        if self.hint:
            data["hint"] = self.hint
        if self.related:
            data["related"] = [r.to_json() for r in self.related]
        if self.subjects:
            data["subjects"] = list(self.subjects)
        return data

    def render(self, source: str | None = None) -> str:
        """Human-readable rendering, with a caret line when the source is known."""
        where = f"{self.span}: " if self.span else ""
        out = [f"{where}{self.severity.value}[{self.code}]: {self.message}"]
        if self.span and source is not None:
            lines = source.splitlines()
            if 0 < self.span.line <= len(lines):
                text = lines[self.span.line - 1]
                width = (
                    self.span.end_column - self.span.column
                    if self.span.end_line == self.span.line
                    else len(text) - self.span.column + 1
                )
                prefix = "".join(c if c == "\t" else " " for c in text[: self.span.column - 1])
                out.append(f"  | {text}")
                out.append("  | " + prefix + "^" * max(1, width))
        for rel in self.related:
            out.append(f"  note: {rel.span}: {rel.message}")
        if self.hint:
            out.append(f"  hint: {self.hint}")
        return "\n".join(out)


def error(
    code: str,
    message: str,
    span: SourceSpan | None = None,
    *,
    hint: str | None = None,
    related: tuple[Related, ...] = (),
    subjects: tuple[str, ...] = (),
) -> Diagnostic:
    return Diagnostic(code, Severity.ERROR, message, span, hint, related, subjects)


def warning(
    code: str,
    message: str,
    span: SourceSpan | None = None,
    *,
    hint: str | None = None,
    related: tuple[Related, ...] = (),
    subjects: tuple[str, ...] = (),
) -> Diagnostic:
    return Diagnostic(code, Severity.WARNING, message, span, hint, related, subjects)


def has_errors(diagnostics: list[Diagnostic] | tuple[Diagnostic, ...]) -> bool:
    return any(d.severity is Severity.ERROR for d in diagnostics)


def sort_key(d: Diagnostic) -> tuple[str, int, str]:
    """Deterministic ordering: by file, then position, then code."""
    if d.span is None:
        return ("", -1, d.code)
    return (d.span.file, d.span.start, d.code)


# Catalogue of every code the compiler emits. Tests assert each emitted code is listed.
CODES: dict[str, str] = {
    # Limits
    "E_LIMIT_SOURCE_SIZE": "Source exceeds the maximum accepted size",
    "E_LIMIT_NESTING": "Expression or definition nesting exceeds the maximum depth",
    "E_LIMIT_NODES": "Program exceeds the maximum number of syntax nodes",
    # Syntax
    "E_SYNTAX_UNEXPECTED_CHAR": "Character that cannot start any token",
    "E_SYNTAX_UNEXPECTED_TOKEN": "Token not allowed at this position",
    "E_SYNTAX_UNEXPECTED_EOF": "Source ended before the construct was complete",
    "E_SYNTAX_INVALID_NUMBER": "Malformed numeric literal",
    # Units
    "E_UNKNOWN_UNIT": "Unit suffix is not in the unit table",
    "E_UNKNOWN_TYPE": "Type name is not a known physical dimension or type",
    "E_DIMENSION_MISMATCH": "Operands have incompatible physical dimensions",
    "E_INVALID_EXPONENT": "Exponent must be a dimensionless constant",
    # Names
    "E_DUPLICATE_NAME": "Name defined more than once in the same scope",
    "E_UNDEFINED_NAME": "Reference to a name that is not defined",
    "E_RESERVED_NAME": "Declaration shadows a built-in name",
    "E_CYCLE": "Definitions depend on each other cyclically",
    # Types
    "E_TYPE_MISMATCH": "Value has the wrong type for this position",
    "E_NOT_CALLABLE": "Called value is not a function",
    "E_ARGUMENT_COUNT": "Wrong number of arguments",
    "E_UNKNOWN_ARGUMENT": "Named argument is not a parameter of the function",
    "E_DUPLICATE_ARGUMENT": "Argument given more than once",
    "E_MISSING_ARGUMENT": "Required argument not supplied",
    "E_POSITIONAL_AFTER_NAMED": "Positional argument after a named one",
    "E_COMPARISON_CHAIN": "Comparison chain mixes directions",
    # Declarations
    "E_PARAMETER_NOT_CONSTANT": "Parameter value depends on an unknown",
    "E_PARAMETER_OUT_OF_DOMAIN": "Parameter value lies outside its declared domain",
    "E_EMPTY_DOMAIN": "Domain lower bound exceeds its upper bound",
    "E_DOMAIN_NOT_CONSTANT": "Domain bounds must be constant",
    "E_MISSING_GEOMETRY": "Part declares no geometry",
    "E_DUPLICATE_GEOMETRY": "Part declares geometry more than once",
    "E_DIVISION_BY_ZERO": "Constant expression divides by zero",
    "E_MATH_DOMAIN": "Constant expression is outside a function's domain",
    "E_NUMERIC_OVERFLOW": "Constant expression exceeds the floating-point range",
    "E_DUPLICATE_LABEL": "Two constraints in the same scope share a label",
    "E_INVALID_WEIGHT": "Preference weight must be a positive dimensionless constant",
    "E_ASSERTION_FAILED": "Constant assertion evaluates to false",
    "E_CONSTANT_REQUIREMENT_FALSE": "Constant requirement can never be satisfied",
    "W_CONSTANT_REQUIREMENT": "Requirement does not depend on any unknown",
    "W_CONSTANT_PREFERENCE": "Preference does not depend on any unknown",
    "W_CONSTANT_OBJECTIVE": "Objective does not depend on any unknown",
    # Constraint solving (milestone 3)
    "E_SOLVER_UNSUPPORTED": "No available solver supports these constraints",
    "E_UNSAT_CONSTRAINTS": "The constraints cannot all hold (conflict listed)",
    "E_UNBOUNDED_OBJECTIVE": "An objective can be improved without limit",
    "E_OPTIMUM_NOT_ATTAINED": "The optimum lies on a strict inequality",
    "E_UNDERCONSTRAINED": "Some unknowns are not determined",
    # Geometry (milestone 2)
    "E_GEOM_UNRESOLVED_UNKNOWN": "Geometry depends on an unknown that has no value",
    "E_GEOM_NON_POSITIVE": "Primitive dimension is zero or negative",
    "E_DUPLICATE_KEEP_CLEAR": "A part declares keep_clear more than once",
    "W_ASM_KEEP_CLEAR": "A body enters the space another one must keep clear",
    "E_MESH_FORMAT": "Mesh file of an unknown format (STL, OBJ, PLY are read)",
    "E_MESH_NOT_FOUND": "Mesh file not found in the mesh search path",
    "E_MESH_INVALID": "Mesh file unreadable, empty, or with inward-facing triangles",
    "E_MESH_NOT_CLOSED": "Mesh is not a closed surface and does not bound a solid",
    "E_GEOM_ZERO_AXIS": "Rotation axis is the zero vector",
    "E_GEOM_GEAR": "Gear or rack parameters admit no valid tooth",
    "E_GEOM_POLYGON": "Prism polygon is degenerate or self-intersecting",
    # Laser-cut boxes (milestone 6)
    "E_LASER_UNKNOWN_FIELD": "laser_box field name is not known",
    "E_LASER_DUPLICATE_FIELD": "laser_box field is given twice",
    "E_LASER_MISSING_FIELD": "laser_box lacks a required field",
    "E_LASER_NOT_CONSTANT": "laser_box field depends on an unknown",
    "E_LASER_BAD_VALUE": "laser_box field value is out of range",
    "E_GENERATE_UNKNOWN_FIELD": "generate field name is not known",
    "E_GENERATE_DUPLICATE_FIELD": "generate field is given twice",
    "E_GENERATE_MISSING_FIELD": "generate lacks a required field",
    "E_GENERATE_NOT_CONSTANT": "generate field depends on an unknown",
    "E_GENERATE_BAD_VALUE": "generate field value is out of range",
    "E_GENERATE_FAILED": "generative design could not run (no support, no load, empty domain)",
    "W_GENERATE_NOTE": "note from the generative-design run (smoothing, booleans)",
    "W_LASER_LAYOUT": "Laser box design or sheet layout needs attention",
    "E_PCB_UNKNOWN_FIELD": "board field name is not known",
    "E_PCB_DUPLICATE": "pin, designator, net or board field is given twice",
    "E_PCB_MISSING_FIELD": "board or placed part lacks a required field",
    "E_PCB_BAD_VALUE": "board, part, pin or net has the wrong form or is out of range",
    "E_CIRCUIT_BAD_ELEMENT": "an element of a circuit model has the wrong form (ADR-025)",
    "E_CIRCUIT_NO_GROUND": "a simulated circuit has no ground net (GND)",
    "E_CIRCUIT_SINGULAR": "the circuit equations have no unique solution (loop of sources)",
    "E_CIRCUIT_NO_CONVERGENCE": "the circuit simulation did not converge",
    "W_PCB_PLACEMENT_NOT_WRITTEN": "a placed part has no pcb.put call to write its position into",
    "W_CIRCUIT_FLOATING": "a node of a circuit model is connected to nothing else",
    "W_CIRCUIT_DROPOUT": "a regulator cannot hold its output voltage: its input is too low",
    "W_CIRCUIT_SPICE_MISMATCH": "ngspice disagrees with the built-in circuit solver",
    "E_PCB_NOT_CONSTANT": "board position, rotation or size depends on an unknown",
    "E_PCB_UNKNOWN_REF": "net names a part that is not placed on this board",
    "E_PCB_UNKNOWN_PIN": "net names a pin that the part does not have",
    "E_PCB_PIN_IN_TWO_NETS": "one pin is connected to two nets",
    "E_PCB_OUTSIDE_OUTLINE": "a part body lies outside the board outline",
    "W_PCB_SINGLE_PIN_NET": "net connects a single pin",
    "W_PCB_OVERLAP": "two part bodies overlap on the same side of the board",
    "W_PCB_NO_LCSC": "part has no LCSC number: JLCPCB cannot assemble it",
    "W_PCB_UNCONNECTED": "part pins connected to no net",
    "W_PCB_KICAD": "KiCad was found but could not fill the board with its footprints",
    "W_PCB_KICAD_DRC": "KiCad's design rules find overlaps or clearance problems in the placement",
    "E_PCB_NO_RULES": "the board does not say what its house can make ('fab')",
    "E_PCB_NO_PROGRAM": "no board says what is wired to the chip that runs its program ('program')",
    "E_ELECTRONICS_TOOL": "an outside program of the electronics chain is missing or failed",
    "W_STOCK_UNREAD": "the stock of some parts could not be read",
    "E_PCB_FOOTPRINT_NOT_FOUND": "a part footprint is not in the KiCad libraries",
    "E_PCB_PAD_NOT_IN_FOOTPRINT": "a pin's pad number does not exist in the part footprint",
    # Sketches (milestone 6)
    "E_SKETCH_EMPTY": "Sketch declares no edge",
    "E_SKETCH_BAD_EDGE": "Edge is not line(a, b) or arc(center, start, end) of named points",
    "E_SKETCH_NOT_CONSTANT": "Sketch dimension or initial position depends on unknowns",
    "E_SKETCH_MEASURE_CONTEXT": "Sketch point, edge or measure used outside a constraint",
    "E_SKETCH_UNSUPPORTED_CONSTRAINT": "Sketch constraint has no solver translation",
    "E_SKETCH_SOLVER_MISSING": "The sketch solver (python-solvespace) is not installed",
    "E_SKETCH_INCONSISTENT": "Sketch constraints contradict each other",
    "E_SKETCH_NOT_CONVERGED": "Sketch solver did not converge",
    "W_SKETCH_UNDERCONSTRAINED": "Sketch keeps degrees of freedom; initial positions decide",
    "E_SKETCH_OPEN_PROFILE": "Sketch edges do not form one closed loop",
    "E_SKETCH_DEGENERATE": "Solved sketch has a zero-length edge or zero-radius arc",
    "E_SKETCH_CROSSES_AXIS": "Revolved profile crosses the revolution axis",
    # Functions, lists and libraries (ADR-022)
    "E_ARITY": "Wrong number of arguments to a function",
    "E_RECURSION": "A function calls itself, directly or through others",
    "E_LIMIT_EXPANSION": "Too many function calls and comprehension steps to expand",
    "E_LIMIT_LIST": "A list is too long",
    "E_NOT_CONSTANT": "A condition, range bound or index is not known at compile time",
    "E_NOT_INTEGER": "A range bound or index is not an integer",
    "E_INDEX_RANGE": "Index out of the list's range",
    "E_UNKNOWN_LIBRARY": "No such module in the standard library",
    "E_LIBRARY_ITEM": "A library holds only fn, type and import declarations",
    "E_GEOM_DEGENERATE": "Polygon with fewer than 3 distinct vertices or no area",
    "E_SKETCH_NOT_SOLVED": "Solid uses a sketch that has no solved profile",
    "E_GEOM_NO_GEOMETRY": "Part declares no geometry",
    "E_GEOM_NOT_CONSTANT": "Geometric argument is not a constant number",
    "E_GEOM_GLYPH": "The font of text() has no outline for a character",
    "E_GEOM_UNSUPPORTED": "Expression has no geometric meaning",
    "E_GEOM_INVALID_SOLID": "The CAD kernel reports an invalid shape",
    "E_GEOM_EMPTY": "The resulting solid has no volume",
    "E_GEOM_OPEN_SHELL": "A shell of the resulting solid is not closed",
    "W_GEOM_DISCONNECTED": "The part is made of several disjoint solids",
    "E_BACKEND_MISSING": "The CAD backend is not installed",
    "E_BACKEND_UNSUPPORTED": "The backend cannot realise this Geometry IR node",
    "E_BACKEND_FAILED": "The CAD kernel failed",
    "E_EXPORT_FAILED": "Writing the output file failed",
    "E_EXPORT_MISMATCH": "The re-imported file differs from the built solid",
    "E_EXPORT_NOT_WATERTIGHT": "The exported mesh is not watertight and manifold",
    "E_UNKNOWN_PART": "No part with this name",
    "E_UNKNOWN_BOARD": "No board with this name",
    "E_SET_UNKNOWN": "--set names no unknown of the program",
    "E_SET_INVALID": "--set value is not a quantity of the right dimension",
    # Assemblies in the DSL (milestone 4)
    "E_DUPLICATE_INTERFACE": "Interface name used twice in one part",
    "E_NOT_AN_INTERFACE": "Interface is not built with an interface constructor",
    "E_ZERO_AXIS": "Interface axis is the zero vector",
    "E_INTERFACE_XAXIS": "Interface X axis is zero or parallel to its axis",
    "E_UNKNOWN_PART_REF": "Instance of a part or component that does not exist",
    "E_ASM_NO_GROUND": "Assembly declares no ground",
    "E_ASM_MULTIPLE_GROUND": "Assembly declares more than one ground",
    "E_ASM_EXPECTED_INTERFACE": "Expected '<instance>.<interface>'",
    "E_ASM_UNKNOWN_INSTANCE": "No instance with this name in the assembly",
    "E_ASM_UNKNOWN_INTERFACE": "The instance's part has no such interface",
    "E_ASM_JOINT_KIND": "Joint is not fixed(...), revolute(...) or prismatic(...)",
    "E_ASM_JOINT_LIMITS": "Joint limits have the wrong dimension or depend on unknowns",
    "E_ASM_COUPLING": "Coupled joint (follows/ratio) is malformed",
    "E_ASM_CYCLE": "An assembly contains itself through its sub-assemblies",
    "E_ASM_JOINT_TURN": "The turn of a fixed joint is not a constant angle",
    # Wiring of an assembly (ADR-028)
    "E_PLUG_BAD_VALUE": "a plug has the wrong form: see pcb.plug",
    "E_PLUG_UNCONNECTED": "plugs of an assembly are on no cable",
    "E_PLUG_MISSING": "a motor drives a joint of a wired assembly and has no plug",
    "W_WIRING_MISSING": "the program has a board, and an assembly whose motors have no cable",
    "E_CABLE_BAD_VALUE": "a cable is not a list of two plugs or more",
    "E_CABLE_UNKNOWN_END": "a cable names an instance, a plug or a connector that does not exist",
    "E_CABLE_TWICE": "one plug or connector is on two cables",
    "E_CABLE_CONTACTS": "the two sides of a cable do not have the same contacts",
    "E_CABLE_NO_NET": "a contact used by a cable is connected to nothing on the board",
    "E_CABLE_CHAIN": "a cable goes through a plug that does not pass the wires on",
    "E_CABLE_CURRENT": "a cable draws more current than its connector carries",
    "W_CONNECTOR_FREE": "a connector made for a plug of the assembly has no cable",
    "E_MEMBER_OUTSIDE_ASSEMBLY": "'instance.interface' used outside an assembly",
    "E_UNKNOWN_ASSEMBLY": "No assembly with this name",
    "W_ASM_INTERFERENCE": "Two bodies overlap at a checked pose",
    # Simulation (milestone 5)
    "E_DUPLICATE_MATERIAL": "Part declares its material more than once",
    "E_MATERIAL_NOT_CONSTANT": "Material depends on an unknown",
    "E_SIM_NO_MATERIAL": "Part used in a simulated assembly has no material",
    "E_SIM_NO_GEOMETRY": "Part has a density but no geometry to integrate it over",
    "E_SIM_NO_MASS": "Non-positive mass, or a movable body without mass",
    "E_SIM_LOOP": "Closed kinematic loops cannot be exported to MJCF yet",
    "E_SIM_MISSING": "MuJoCo is not installed (sim extra)",
    "E_SIM_LOAD_FAILED": "MuJoCo rejected the generated MJCF",
    "E_SIM_POSE_MISMATCH": "MuJoCo body pose differs from the System IR",
    "E_SIM_MASS_MISMATCH": "MuJoCo total mass differs from the computed mass",
    "E_SIM_UNSTABLE": "Simulation produced non-finite values",
    "W_SIM_POINT_MASS": "Component without envelope modelled as a point mass",
    # System IR (assemblies of components)
    "E_IR_DUPLICATE_ID": "Instance or mate id used twice in one assembly",
    "E_IR_UNKNOWN_INSTANCE": "Reference to an instance that was not added",
    "E_IR_UNKNOWN_INTERFACE": "Component has no interface with this name",
    "E_IR_SELF_MATE": "Mate connects an instance to itself",
    "E_IR_INTERFACE_KIND": "Interface kinds are incompatible with the mate",
    "E_IR_JOINT_LIMITS": "Joint limits missing, of the wrong dimension, empty or excluding 0",
    "E_IR_INTERFACE_REUSED": "Interface used by more than one mate",
    "E_IR_NO_GROUND": "Assembly has no ground",
    "E_IR_MULTIPLE_GROUND": "Assembly is grounded more than once",
    "E_IR_SAME_BODY_JOINT": "Joint connects two instances of the same rigid body",
    "E_IR_NOT_ATTACHED": "Instance is not attached to the grounded assembly",
    "E_IR_LOOP_MISMATCH": "Mate closing a loop does not coincide",
    "W_IR_LOOP_NOT_ANALYSED": "Closed loops present; mobility not computed",
    "E_IR_POSE_UNKNOWN_JOINT": "Pose names a joint that does not exist",
    "E_IR_POSE_DIMENSION": "Joint coordinate has the wrong dimension",
    "E_IR_POSE_OUT_OF_LIMITS": "Joint coordinate outside its limits",
    "E_IR_POSE_COUPLED": "Pose sets a joint that follows another joint",
    "E_IR_COUPLING": "Coupled joint follows a missing or fixed joint, or a cycle",
    "W_UNUSED_UNKNOWN": "Unknown does not reach any constraint, objective or geometry",
    "W_UNBOUNDED_UNKNOWN": "Unknown has no domain",
    "W_ASSERT_NOT_CONSTANT": "Assertion depends on unknowns and is deferred",
}
