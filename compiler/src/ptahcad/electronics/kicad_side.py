"""The part of the chain that runs inside KiCad's Python (``pcbnew``), on files only (ADR-033).

Run as a separate process, never imported by the compiler (KiCad is GPL and optional)::

    python3 kicad_side.py prepare BOARD.kicad_pcb ORDER.json OUT.kicad_pcb OUT.dsn
    python3 kicad_side.py finish  BOARD.kicad_pcb ORDER.json OUT.kicad_pcb
    python3 kicad_side.py measure BOARD.kicad_pcb
    python3 kicad_side.py solid   BOARD.kicad_pcb OUT.wrl

``prepare`` sets the use of the layers, adds the ground planes, writes the file of the
router and prints the copper there is before routing. ``finish`` adds tracks, vias and
copper areas, fills them, runs KiCad's design rules and prints the copper there is at the
end. ``measure`` only prints the copper. ``solid`` writes the board and its parts in three
dimensions, and prints the parts that have a solid, in the order of the file.

Everything is in millimetres, in KiCad's frame (y down). The report is the JSON text after
the line ``@@``: KiCad prints notices too.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

ERROR = 0.005  # mm, how close polygons follow circles


def _load(path: str) -> tuple[Any, Any]:
    import pcbnew  # type: ignore[import-not-found]  # noqa: PLC0415 - KiCad's Python only

    return pcbnew, pcbnew.LoadBoard(path)


def _points(pcbnew: Any, chain: Any) -> list[list[float]]:
    return [
        [round(pcbnew.ToMM(chain.CPoint(i).x), 4), round(pcbnew.ToMM(chain.CPoint(i).y), 4)]
        for i in range(chain.PointCount())
    ]


def _polygons(pcbnew: Any, shape: Any) -> list[dict[str, Any]]:
    """A set of polygons as outlines with their holes."""
    out = []
    for i in range(shape.OutlineCount()):
        holes = [_points(pcbnew, shape.Hole(i, k)) for k in range(shape.HoleCount(i))]
        out.append({"outline": _points(pcbnew, shape.Outline(i)), "holes": holes})
    return out


def _item_shape(pcbnew: Any, item: Any, layer: int) -> list[dict[str, Any]]:
    shape = pcbnew.SHAPE_POLY_SET()
    item.TransformShapeToPolygon(shape, layer, 0, pcbnew.FromMM(ERROR))
    return _polygons(pcbnew, shape)


def copper(pcbnew: Any, board: Any) -> dict[str, Any]:
    """Every pad, track, via and filled area, with its net and layers."""
    layers = list(board.GetEnabledLayers().CuStack())
    names = {i: board.GetLayerName(i) for i in layers}
    pads = []
    for f in board.GetFootprints():
        for p in f.Pads():
            on = [i for i in layers if p.IsOnLayer(i)]
            if not on:
                continue
            at, hole = p.GetPosition(), p.GetDrillSize()
            pads.append(
                {
                    "ref": f.GetReference(),
                    "number": p.GetNumber(),
                    "net": p.GetNetname(),
                    "x": pcbnew.ToMM(at.x),
                    "y": pcbnew.ToMM(at.y),
                    "hole": [pcbnew.ToMM(hole.x), pcbnew.ToMM(hole.y)],
                    "plated": p.GetAttribute() != pcbnew.PAD_ATTRIB_NPTH,
                    "layers": [names[i] for i in on],
                    "shape": _item_shape(pcbnew, p, on[0]),
                }
            )
    tracks, vias = [], []
    for t in board.GetTracks():
        if t.GetClass() == "PCB_VIA":
            at = t.GetPosition()
            vias.append(
                {
                    "net": t.GetNetname(),
                    "x": pcbnew.ToMM(at.x),
                    "y": pcbnew.ToMM(at.y),
                    "diameter": pcbnew.ToMM(t.GetWidth()),
                    "drill": pcbnew.ToMM(t.GetDrillValue()),
                }
            )
        else:
            a, b = t.GetStart(), t.GetEnd()
            tracks.append(
                {
                    "net": t.GetNetname(),
                    "layer": names[t.GetLayer()],
                    "width": pcbnew.ToMM(t.GetWidth()),
                    "a": [pcbnew.ToMM(a.x), pcbnew.ToMM(a.y)],
                    "b": [pcbnew.ToMM(b.x), pcbnew.ToMM(b.y)],
                }
            )
    areas = [
        {
            "net": z.GetNetname(),
            "layer": names[i],
            "shape": _polygons(pcbnew, z.GetFilledPolysList(i)),
        }
        for z in board.Zones()
        for i in layers
        if z.IsOnLayer(i) and z.IsFilled()
    ]
    edge = pcbnew.SHAPE_POLY_SET()
    board.GetBoardPolygonOutlines(edge)
    return {
        "layers": [names[i] for i in layers],
        "pads": pads,
        "tracks": tracks,
        "vias": vias,
        "areas": areas,
        "edge": _polygons(pcbnew, edge),
    }


def _area(pcbnew: Any, board: Any, order: dict[str, Any]) -> None:
    """One copper area: net, layer, outlines in mm, gap, rank and how it meets the pads."""
    mm = pcbnew.FromMM
    zone = pcbnew.ZONE(board)
    zone.SetLayer(board.GetLayerID(order["layer"]))
    zone.SetNet(board.FindNet(order["net"]))
    outline = zone.Outline()
    for polygon in order["outlines"]:
        outline.NewOutline()
        for x, y in polygon:
            outline.Append(int(mm(x)), int(mm(y)))
    zone.SetAssignedPriority(int(order["rank"]))
    zone.SetLocalClearance(mm(order["gap"]))
    zone.SetMinThickness(mm(order["thinnest"]))
    zone.SetThermalReliefGap(mm(order["relief_gap"]))
    zone.SetThermalReliefSpokeWidth(mm(order["spoke"]))
    zone.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
    zone.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
    board.Add(zone)


def _rules(path: str) -> dict[str, int]:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    counts: dict[str, int] = {}
    for kind in re.findall(r"^\[(\w+)\]", text, re.M):
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def _details(path: str, kinds: set[str]) -> list[str]:
    """The text of the findings that matter, on one line each."""
    with open(path, encoding="utf-8") as f:
        blocks = re.split(r"^(?=\[)", f.read(), flags=re.M)
    return [
        " ".join(b.split())[:400]
        for b in blocks
        if (m := re.match(r"\[(\w+)\]", b)) and m.group(1) in kinds
    ]


def prepare(board_path: str, order_path: str, out: str, dsn: str) -> dict[str, Any]:
    pcbnew, board = _load(board_path)
    with open(order_path, encoding="utf-8") as f:
        order = json.load(f)
    settings = board.GetDesignSettings()
    settings.m_SolderMaskExpansion = int(pcbnew.FromMM(order["mask"]))
    x, y = order["origin"]  # of the Gerbers, the holes and the placement of the parts
    settings.SetAuxOrigin(pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y)))
    for name in order["plane_layers"]:
        board.SetLayerType(board.GetLayerID(name), pcbnew.LT_POWER)
    for area in order["areas"]:
        _area(pcbnew, board, area)
    for f_print in board.GetFootprints():
        f_print.Reference().SetVisible(f_print.GetReference() in order["labels"])
    board.Save(out)
    done = bool(pcbnew.ExportSpecctraDSN(board, dsn))
    return {"exported": done, "copper": copper(pcbnew, board)}


def finish(board_path: str, order_path: str, out: str) -> dict[str, Any]:
    pcbnew, board = _load(board_path)
    mm = pcbnew.FromMM
    with open(order_path, encoding="utf-8") as f:
        order = json.load(f)
    for t in order["tracks"]:
        track = pcbnew.PCB_TRACK(board)
        track.SetStart(pcbnew.VECTOR2I(mm(t["a"][0]), mm(t["a"][1])))
        track.SetEnd(pcbnew.VECTOR2I(mm(t["b"][0]), mm(t["b"][1])))
        track.SetWidth(mm(t["width"]))
        track.SetLayer(board.GetLayerID(t["layer"]))
        track.SetNet(board.FindNet(t["net"]))
        board.Add(track)
    for v in order["vias"]:
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(pcbnew.VECTOR2I(mm(v["x"]), mm(v["y"])))
        via.SetWidth(mm(v["diameter"]))
        via.SetDrill(mm(v["drill"]))
        via.SetNet(board.FindNet(v["net"]))
        board.Add(via)
    joined = {(p["ref"], p["number"]): p for p in order["pads"]}
    for f_print in board.GetFootprints():
        for pad in f_print.Pads():
            wish = joined.get((f_print.GetReference(), pad.GetNumber()))
            if wish is None:
                continue
            if wish["spoke"] is None:
                pad.SetZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
            else:
                pad.SetThermalSpokeWidth(mm(wish["spoke"]))
    for area in order["areas"]:
        _area(pcbnew, board, area)
    for text in order["texts"]:
        item = pcbnew.PCB_TEXT(board)
        item.SetText(text["text"])
        item.SetPosition(pcbnew.VECTOR2I(mm(text["x"]), mm(text["y"])))
        item.SetLayer(board.GetLayerID(text["layer"]))
        item.SetTextSize(pcbnew.VECTOR2I(mm(text["size"]), mm(text["size"])))
        item.SetTextThickness(mm(text["size"] * 0.15))
        item.SetMirrored(text["layer"].startswith("B."))
        item.SetTextAngle(pcbnew.EDA_ANGLE(text["angle"], pcbnew.DEGREES_T))
        board.Add(item)
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    board.Save(out)
    return measure(out)


def measure(board_path: str) -> dict[str, Any]:
    pcbnew, board = _load(board_path)
    board.BuildConnectivity()
    report = board_path + ".drc.rpt"
    pcbnew.WriteDRCReport(board, report, pcbnew.EDA_UNITS_MILLIMETRES, True)
    counts = _rules(report)
    return {
        "unconnected": int(board.GetConnectivity().GetUnconnectedCount(False)),
        "rules": counts,
        "details": _details(report, {k for k in counts if not k.startswith(("silk", "lib_"))}),
        "copper": copper(pcbnew, board),
    }


def solid(board_path: str, out: str) -> dict[str, Any]:
    pcbnew, board = _load(board_path)
    folder = os.path.join(os.path.dirname(out), "shapes")  # one file for each kind of part
    os.makedirs(folder, exist_ok=True)
    writer, project = pcbnew.EXPORTER_VRML(board), board.GetProject()
    try:
        done = writer.ExportVRML_File(project, "", out, 1.0, True, True, folder, 0.0, 0.0)
    except TypeError:  # KiCad 8 and 9 ask what to do of the parts that are not mounted
        both = (True, True)
        done = writer.ExportVRML_File(project, "", out, 1.0, *both, True, True, folder, 0.0, 0.0)
    parts = [
        [f.GetReference(), os.path.splitext(os.path.basename(m.m_Filename))[0]]
        for f in board.GetFootprints()
        for m in f.Models()
        if m.m_Show
    ]
    return {"done": bool(done), "parts": parts}


def main(arguments: list[str]) -> int:
    action, *paths = arguments
    if action == "prepare":
        report = prepare(*paths)
    elif action == "finish":
        report = finish(*paths)
    elif action == "solid":
        report = solid(*paths)
    else:
        report = measure(*paths)
    print("\n@@" + json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
