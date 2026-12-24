"""Fill a PtahCAD board with KiCad's own footprints, then connect the pads.

Run by the Python that ships with KiCad (it imports ``pcbnew``), never by the
compiler itself (KiCad is GPL and optional, ADR-024)::

    python3 kicad_fill.py BOARD.kicad_pcb BOARD.net OUT.kicad_pcb FOOTPRINT_DIR

For each footprint of the board, the library footprint replaces the empty one at
the same place, rotation and side; each pad then receives the net that the
netlist gives to its (reference, pad number). Prints a JSON report: footprints
not found, netlist pads missing from their footprint, pads left without a net,
and the counts of KiCad's design-rule findings (courtyards, clearances, edge,
connections still to route).
"""

from __future__ import annotations

import json
import os
import re
import sys


def _netlist(path: str) -> dict[tuple[str, str], str]:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    out: dict[tuple[str, str], str] = {}
    for block in re.finditer(
        r'\(net \(code "\d+"\) \(name "((?:[^"\\]|\\.)*)"\)(.*?)\n    \)', text, re.S
    ):
        name = block.group(1)
        for ref, pad in re.findall(r'\(node \(ref "([^"]+)"\) \(pin "([^"]+)"\)', block.group(2)):
            out[(ref, pad)] = name
    return out


DRC_KINDS = {
    "courtyards_overlap": "courtyard overlaps",
    "clearance": "pad clearance violations",
    "copper_edge_clearance": "copper too close to the edge",
    "unconnected_items": "connections to route",
}


def _drc(pcbnew: object, path: str) -> dict[str, int]:
    """Counts of the KiCad DRC findings that matter before routing."""
    report = path + ".drc.rpt"
    board = pcbnew.LoadBoard(path)  # type: ignore[attr-defined]
    if not pcbnew.WriteDRCReport(board, report, pcbnew.EDA_UNITS_MILLIMETRES, False):  # type: ignore[attr-defined]
        return {}
    counts = dict.fromkeys(DRC_KINDS, 0)
    with open(report, encoding="utf-8") as f:
        for line in f:
            match = re.match(r"\[(\w+)\]", line)
            if match and match.group(1) in counts:
                counts[match.group(1)] += 1
    return counts


def main(board_path: str, net_path: str, out_path: str, footprint_dir: str) -> int:
    import pcbnew  # type: ignore[import-not-found]  # noqa: PLC0415 - KiCad's Python only

    board = pcbnew.LoadBoard(board_path)
    nets = _netlist(net_path)
    report: dict[str, object] = {}
    missing_footprints: list[str] = []
    without_net: list[str] = []
    seen: set[tuple[str, str]] = set()
    for old in list(board.GetFootprints()):
        lib_id = old.GetFPIDAsString()
        lib, _, name = lib_id.partition(":")
        library = os.path.join(footprint_dir, lib + ".pretty")
        new = pcbnew.FootprintLoad(library, name) if os.path.isdir(library) else None
        ref = old.GetReference()
        if new is None:
            missing_footprints.append(f"{ref}: {lib_id}")
            continue
        new.SetReference(ref)
        new.SetValue(old.GetValue())
        new.SetFPIDAsString(lib_id)
        board.Add(new)
        new.SetPosition(old.GetPosition())
        new.SetOrientation(old.GetOrientation())
        if old.IsFlipped():
            new.Flip(new.GetPosition(), False)
            new.SetOrientation(old.GetOrientation())
        board.Remove(old)
        for pad in new.Pads():
            number = pad.GetNumber()
            if not number:
                continue
            key = (ref, number)
            if key in nets:
                net = board.FindNet(nets[key])
                if net is None:
                    net = pcbnew.NETINFO_ITEM(board, nets[key])
                    board.Add(net)
                pad.SetNet(net)
                seen.add(key)
            else:
                without_net.append(f"{ref}.{number}")
    absent = {m.split(":", 1)[0] for m in missing_footprints}
    missing_pads = sorted(f"{r}.{p}" for r, p in nets if (r, p) not in seen and r not in absent)
    report["missing_footprints"] = missing_footprints
    report["missing_pads"] = missing_pads
    report["pads_without_net"] = without_net
    board.Save(out_path)
    report["drc"] = _drc(pcbnew, out_path)
    print(json.dumps(report, indent=2))
    return 1 if missing_footprints or missing_pads else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:5]))
