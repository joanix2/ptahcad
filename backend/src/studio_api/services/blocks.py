"""Block projection of a PtahCAD program.

The text stays the single source of truth. Blocks are a *projection* of the
untyped AST: every editable field carries the character span it came from, so
an edit in the block view is a span replacement in the text, re-parsed at
once. Nothing is lost when switching between the code and the blocks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ptahcad.syntax import ast
from ptahcad.syntax.parser import parse

from studio_api.services.program import FILENAME, diagnostics_json

KIND_LABELS = {
    "param": "Paramètre",
    "let": "Valeur",
    "unknown": "Inconnue",
    "require": "Exiger",
    "prefer": "Préférer",
    "minimize": "Minimiser",
    "maximize": "Maximiser",
    "assert": "Vérifier",
    "part": "Pièce",
    "component": "Composant",
    "geometry": "Géométrie",
    "material": "Matériau",
    "keep_clear": "Espace à laisser libre",
    "interface": "Interface",
    "assembly": "Assemblage",
    "instance": "Instance",
    "ground": "Fixé au sol",
    "joint": "Liaison",
    "cable": "Câble",
    "sketch": "Esquisse",
    "point": "Point",
    "edge": "Arête",
    "constrain": "Contrainte",
    "fn": "Fonction",
    "import": "Bibliothèque",
    "type": "Type",
    "generate": "Design génératif",
    "laser_cut": "Découpe de plaques",
    "board": "Carte électronique",
    "field": "Champ",
}


@dataclass(frozen=True, slots=True)
class _Ctx:
    source: str

    def text(self, span: Any) -> str:
        return self.source[span.start : span.end]

    def span(self, span: Any) -> dict[str, int]:
        return {"start": span.start, "end": span.end, "line": span.line}


def _expr(ctx: _Ctx, e: Any) -> dict[str, Any]:
    """Expression tree: calls become nested blocks, everything else editable text."""
    if isinstance(e, ast.Call) and isinstance(e.callee, ast.Name):
        return {
            "kind": "call",
            "function": e.callee.name,
            "span": ctx.span(e.span),
            "args": [
                {"name": a.name, "value": _expr(ctx, a.value), "span": ctx.span(a.span)}
                for a in e.arguments
            ],
        }
    if isinstance(e, ast.TupleExpr):
        return {
            "kind": "tuple",
            "span": ctx.span(e.span),
            "items": [_expr(ctx, i) for i in e.items],
        }
    return {"kind": "text", "text": ctx.text(e.span), "span": ctx.span(e.span)}


def _field(ctx: _Ctx, key: str, label: str, node: Any) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "text": ctx.text(node.span),
        "span": ctx.span(node.span),
        "expr": _expr(ctx, node),
    }


def _number(e: Any) -> float:
    return float(e.magnitude if isinstance(e, ast.Quantity) else e.value)


def _slider(param: ast.Param) -> dict[str, Any] | None:
    """A numeric slider when value and domain are literals in the same unit."""
    d = param.domain
    if d is None:
        return None
    lits = (param.value, d.lower, d.upper)
    if not all(isinstance(x, ast.Quantity | ast.Number) for x in lits):
        return None
    units = {getattr(x, "unit", "") for x in lits}
    if len(units) != 1:
        return None
    return {
        "value": _number(param.value),
        "min": _number(d.lower),
        "max": _number(d.upper),
        "unit": units.pop(),
    }


def _block(ctx: _Ctx, node: Any) -> dict[str, Any]:
    b: dict[str, Any] = {
        "kind": "",
        "name": None,
        "span": ctx.span(node.span),
        "fields": [],
        "children": [],
    }
    match node:
        case ast.Param():
            b.update(kind="param", name=node.name)
            b["fields"].append(
                {"key": "type", "label": "type", "text": node.annotation.name, "span": None}
            )
            b["fields"].append(_field(ctx, "value", "valeur", node.value))
            if node.domain:
                b["fields"].append(_field(ctx, "min", "min", node.domain.lower))
                b["fields"].append(_field(ctx, "max", "max", node.domain.upper))
            b["slider"] = _slider(node)
        case ast.Let():
            b.update(kind="let", name=node.name)
            b["fields"].append(_field(ctx, "value", "valeur", node.value))
        case ast.Unknown():
            b.update(kind="unknown", name=node.name)
            b["fields"].append(
                {"key": "type", "label": "type", "text": node.annotation.name, "span": None}
            )
            if node.domain:
                b["fields"].append(_field(ctx, "min", "min", node.domain.lower))
                b["fields"].append(_field(ctx, "max", "max", node.domain.upper))
        case ast.Constraint():
            b.update(kind=str(node.kind.value), name=node.label)
            b["fields"].append(_field(ctx, "expr", "expression", node.expr))
            if node.weight is not None:
                b["fields"].append(_field(ctx, "weight", "poids", node.weight))
        case ast.Part():
            b.update(kind=node.category, name=node.name)
            b["children"] = [_block(ctx, i) for i in node.items]
        case ast.Geometry():
            b.update(kind="geometry")
            b["fields"].append(_field(ctx, "value", "forme", node.value))
        case ast.Material():
            b.update(kind="material")
            b["fields"].append(_field(ctx, "value", "matériau", node.value))
        case ast.KeepClear():
            b.update(kind="keep_clear")
            b["fields"].append(_field(ctx, "value", "zone", node.value))
        case ast.Interface():
            b.update(kind="interface", name=node.name)
            b["fields"].append(_field(ctx, "value", "repère", node.value))
        case ast.Assembly():
            b.update(kind="assembly", name=node.name)
            b["children"] = [_block(ctx, i) for i in node.items]
        case ast.Instance():
            b.update(kind="instance", name=node.name)
            b["fields"].append(
                {
                    "key": "part",
                    "label": "pièce",
                    "text": node.part,
                    "span": ctx.span(node.part_span),
                }
            )
        case ast.Ground():
            b.update(kind="ground")
            b["fields"].append(_field(ctx, "ref", "interface", node.ref))
        case ast.Joint():
            b.update(kind="joint", name=node.name)
            b["fields"].append(_field(ctx, "value", "liaison", node.value))
        case ast.Cable():
            b.update(kind="cable", name=node.name)
            b["fields"].append(_field(ctx, "value", "branchements", node.value))
        case ast.Sketch():
            b.update(kind="sketch", name=node.name)
            b["children"] = [_block(ctx, i) for i in node.items]
        case ast.SketchPoint():
            b.update(kind="point", name=node.name)
            b["fields"].append(_field(ctx, "value", "position initiale", node.value))
        case ast.SketchEdge():
            b.update(kind="edge", name=node.name)
            b["fields"].append(_field(ctx, "value", "arête", node.value))
        case ast.SketchConstraint():
            b.update(kind="constrain", name=node.label)
            b["fields"].append(_field(ctx, "expr", "prédicat", node.expr))
        case ast.Function():
            b.update(kind="fn", name=node.name)
            b["children"] = [_block(ctx, i) for i in node.lets]
            b["fields"].append(_field(ctx, "body", "résultat", node.body))
        case ast.Import():
            b.update(kind="import", name=node.alias)
            b["fields"].append({"key": "path", "label": "module", "text": node.path, "span": None})
        case ast.TypeAlias():
            b.update(kind="type", name=node.name)
        case ast.LaserCut():
            b.update(kind="laser_cut", name=node.name)
            b["fields"] = [_field(ctx, f.name, f.name, f.value) for f in node.fields]
        case ast.Board():
            b.update(kind="board", name=node.name)
            b["fields"] = [_field(ctx, f.name, f.name, f.value) for f in node.fields]
        case ast.Generate():
            b.update(kind="generate", name=node.name)
            b["fields"] = [_field(ctx, f.name, f.name, f.value) for f in node.fields]
        case _:
            b.update(kind=type(node).__name__.lower())
    b["label"] = KIND_LABELS.get(b["kind"], b["kind"])
    return b


def project(source: str) -> dict[str, Any]:
    """Blocks of the program, or the parse diagnostics when it does not parse."""
    parsed = parse(source, FILENAME)
    if parsed.program is None:
        return {
            "ok": False,
            "module": None,
            "blocks": [],
            "diagnostics": diagnostics_json(parsed.diagnostics),
        }
    ctx = _Ctx(source)
    return {
        "ok": True,
        "module": parsed.program.module,
        "blocks": [_block(ctx, i) for i in parsed.program.items],
        "diagnostics": diagnostics_json(parsed.diagnostics),
    }


def replace_span(source: str, start: int, end: int, text: str) -> str:
    if not 0 <= start <= end <= len(source):
        raise ValueError(f"span [{start}, {end}) is outside the source ({len(source)} chars)")
    return source[:start] + text + source[end:]


def delete_span(source: str, start: int, end: int) -> str:
    """Remove a declaration and the rest of its line when only blanks remain."""
    out = replace_span(source, start, end, "")
    line_start = out.rfind("\n", 0, start) + 1
    line_end = out.find("\n", start)
    line_end = len(out) if line_end < 0 else line_end
    if out[line_start:line_end].strip() == "":
        out = out[:line_start] + out[line_end + 1 :]
    return out


def insert_into(source: str, container_end: int | None, snippet: str) -> str:
    """Append a snippet at the end of the program, or before the closing brace
    of the block whose span ends at ``container_end``."""
    if container_end is None:
        sep = "" if source.endswith("\n") or not source else "\n"
        return f"{source}{sep}\n{snippet.rstrip()}\n"
    brace = container_end - 1
    if not 0 <= brace < len(source) or source[brace] != "}":
        raise ValueError("container_end does not point after a closing brace")
    line_start = source.rfind("\n", 0, brace) + 1
    indent = source[line_start:brace] if source[line_start:brace].strip() == "" else ""
    body = "\n".join(f"{indent}    {line}" if line else line for line in snippet.splitlines())
    head = source[:brace].rstrip(" ")
    if not head.endswith("\n"):
        head += "\n"
    return f"{head}{body}\n{indent}{source[brace:]}"


TEMPLATES: list[dict[str, str]] = [
    {
        "context": "program",
        "kind": "import",
        "label": "Boîte laser (bibliothèque)",
        "snippet": (
            "import laser.box\n"
            "\n"
            "// tray, living, metal, closed ou open : une fonction par couvercle\n"
            "let boite = box.living((140mm, 90mm, 55mm), t = 3mm, inside = true, notch = true)\n"
            "part boite_montee { geometry = boite.assembled }\n"
            "laser_cut boite_plaques {\n"
            "    parts = boite.plates\n"
            "    thickness = 3mm\n"
            "    sheet = (420mm, 297mm)\n"
            "}"
        ),
    },
    {
        "context": "program",
        "kind": "fn",
        "label": "Fonction",
        "snippet": (
            "// Pure, typée, développée là où elle est appelée.\n"
            "fn pastilles(n: Scalar, pas: Length, r: Length) -> Solid =\n"
            "    union([translate(cylinder(r, 2mm), (i * pas, 0mm, 0mm)) for i in range(n)])"
        ),
    },
    {
        "context": "program",
        "kind": "laser_cut",
        "label": "Découpe de plaques",
        "snippet": (
            "laser_cut plaques {\n"
            "    parts = [plaque]       // pièces plates ; listée deux fois = découpée deux fois\n"
            "    thickness = 3mm\n"
            "    kerf = 0.1mm\n"
            "    sheet = (300mm, 200mm)\n"
            "}"
        ),
    },
    {
        "context": "program",
        "kind": "generate",
        "label": "Design génératif",
        "snippet": (
            "generate support {\n"
            "    domain = box(80mm, 40mm, 40mm)\n"
            "    fixed = translate(box(4mm, 40mm, 40mm), (-38mm, 0mm, 0mm))\n"
            "    loads = (translate(box(4mm, 8mm, 4mm), (38mm, 0mm, -18mm)), (0N, 0N, -100N))\n"
            "    volume = 0.3\n"
            "}"
        ),
    },
    {
        "context": "program",
        "kind": "param",
        "label": "Paramètre",
        "snippet": "param largeur: Length = 40mm in [10mm, 200mm]",
    },
    {
        "context": "program",
        "kind": "unknown",
        "label": "Inconnue",
        "snippet": "unknown epaisseur: Length in [1mm, 10mm]",
    },
    {
        "context": "program",
        "kind": "require",
        "label": "Exigence",
        "snippet": "require marge: largeur >= 20mm",
    },
    {
        "context": "program",
        "kind": "minimize",
        "label": "Objectif",
        "snippet": "minimize epaisseur",
    },
    {
        "context": "program",
        "kind": "part",
        "label": "Pièce",
        "snippet": "part plaque {\n    material = PLA\n    geometry = box(40mm, 20mm, 3mm)\n}",
    },
    {
        "context": "program",
        "kind": "sketch",
        "label": "Esquisse",
        "snippet": (
            "sketch profil {\n"
            "    point a = (0mm, 0mm)\n    point b = (20mm, 0mm)\n    point c = (20mm, 10mm)\n"
            "    point d = (0mm, 10mm)\n"
            "    edge ab = line(a, b)\n    edge bc = line(b, c)\n    edge cd = line(c, d)\n"
            "    edge da = line(d, a)\n"
            "    constrain a.x == 0mm\n    constrain a.y == 0mm\n"
            "    constrain horizontal(ab)\n    constrain vertical(bc)\n"
            "    constrain horizontal(cd)\n    constrain vertical(da)\n"
            "    constrain length(ab) == 20mm\n    constrain length(bc) == 10mm\n"
            "}"
        ),
    },
    {
        "context": "program",
        "kind": "assembly",
        "label": "Assemblage",
        "snippet": "assembly ensemble {\n    instance p = plaque\n}",
    },
    {
        "context": "part",
        "kind": "geometry",
        "label": "Géométrie",
        "snippet": "geometry = cylinder(radius = 5mm, height = 10mm)",
    },
    {
        "context": "part",
        "kind": "interface",
        "label": "Interface",
        "snippet": "interface fixation = mount(origin = (0mm, 0mm, 0mm), axis = (0, 0, -1))",
    },
    {"context": "part", "kind": "let", "label": "Valeur", "snippet": "let rayon = 5mm"},
    {
        "context": "assembly",
        "kind": "instance",
        "label": "Instance",
        "snippet": "instance i = plaque",
    },
    {
        "context": "assembly",
        "kind": "joint",
        "label": "Liaison pivot",
        "snippet": "joint pivot = revolute(a.axe, b.alesage, (-90deg, 90deg))",
    },
    {"context": "sketch", "kind": "point", "label": "Point", "snippet": "point p = (0mm, 0mm)"},
    {
        "context": "sketch",
        "kind": "constrain",
        "label": "Contrainte",
        "snippet": "constrain horizontal(ab)",
    },
]
