"""A board's circuit as a SPICE netlist, and a check of the operating point with
ngspice when it is installed (ADR-025).

Linear elements, sources and diodes are SPICE elements; the regulator, the
charger and the switches are behavioural sources (``B``) with the same smooth
laws as the built-in solver, so that both should agree to a fraction of a
millivolt.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ptahcad.circuit.solve import POWERED, R_OFF, SMOOTH, VT, Solution, softness
from ptahcad.pcb.electric import Circuit, Element

TIMEOUT_S = 60


def _node(name: str, ground: str | None) -> str:
    if name == ground:
        return "0"
    return "n_" + re.sub(r"[^A-Za-z0-9]", "_", name)


def _g(x: str) -> str:
    """Sigmoid of a voltage expression, as in the built-in solver."""
    return f"(0.5*(1+tanh(({x})/{SMOOTH})))"


def _source(e: Element) -> str:
    v = e.values
    shape = int(v[4]) if len(v) > 4 else 0
    if shape == 1:
        low, high, period, duty = v[0], v[1], v[2], v[3]
        edge = period * 1e-6
        return (
            f"PULSE({low:g} {high:g} {period * (1 - duty):g} {edge:g} {edge:g} "
            f"{period * duty - edge:g} {period:g})"
        )
    if shape == 2:
        low, high, at = v[0], v[1], v[2]
        return f"PWL(0 {low:g} {at:g} {low:g} {at + 1e-9:g} {high:g})"
    return f"DC {v[0]:g}"


def _taken(i: int, v: tuple[float, ...], vin: str, vout: str, gnd: str) -> str:
    """The input current of a regulator: its output current, or the power over the voltage."""
    if len(v) < 4 or v[3] <= 0:
        return f"F{i} {vin} {gnd} V{i}s 1"
    lost = f"+{v[5]:g}*I(V{i}s)^2" if len(v) > 5 and v[5] > 0 else ""
    power = f"I(V{i}s)*V({vout},{gnd})/{v[3]:g}{lost}"
    return f"B{i}i {vin} {gnd} I=({power})/max(V({vin},{gnd}),{POWERED:g})"


def netlist(circuit: Circuit) -> str:
    """The circuit as a SPICE deck, with a ``.op`` and, if set, a ``.tran``."""
    g = circuit.ground
    lines = [f"* PtahCAD board {circuit.name} (ADR-025)"]
    models: list[str] = []
    for i, e in enumerate(circuit.elements, start=1):
        n = [_node(x, g) for x in e.nodes]
        v = e.values
        match e.kind:
            case "R":
                lines.append(f"R{i} {n[0]} {n[1]} {v[0]:g}")
            case "C":
                lines.append(f"C{i} {n[0]} {n[1]} {v[0]:g}")
            case "L":
                lines.append(f"L{i} {n[0]} {n[1]} {v[0]:g}")
            case "V":
                lines.append(f"V{i} {n[0]} {n[1]} {_source(e)}")
            case "I":
                lines.append(f"I{i} {n[0]} {n[1]} DC {v[0]:g}")
            case "G":
                lines.append(f"G{i} {n[0]} {n[1]} {n[2]} {n[3]} {v[0]:g}")
            case "D":
                saturation = v[1] / (pow(2.718281828459045, v[0] / (v[2] * VT)) - 1)
                models.append(f".model D{i} D(IS={saturation:.6g} N={v[2]:g})")
                lines.append(f"D{i} {n[0]} {n[1]} D{i}")
            case "LDO":
                vin, vout, gnd = n
                below = f"max(V({vin},{gnd})-{v[1]:g},0)"
                target = f"0.5*({v[0]:g}+{below}-sqrt(({v[0]:g}-{below})^2+{SMOOTH**2:g}))"
                lines += [
                    f"B{i} x{i} {gnd} V={target}",
                    f"V{i}s x{i} y{i} DC 0",
                    f"R{i}o y{i} {vout} {softness(v):g}",
                    _taken(i, v, vin, vout, gnd),
                    f"B{i}q {vin} {gnd} I={v[2]:g}*{_g(f'V({vin},{gnd})-{POWERED:g}')}",
                ]
            case "CHG":
                vin, bat, gnd = n
                on = _g(f"V({vin})-V({bat})-0.1")
                taper = _g(f"({v[1]:g}-V({bat}))*5")
                lines += [
                    f"B{i} {vin} {bat} I={v[0]:g}*{on}*{taper}",
                    f"B{i}q {vin} {gnd} I={v[2]:g}*{_g(f'V({vin},{gnd})-{POWERED:g}')}",
                ]
            case "SW":
                a, b, ctrl, ref = n
                closed = _g(f"V({ctrl},{ref})-{v[0]:g}")
                if v[2] > 0.5:
                    closed = f"(1-{closed})"
                lines.append(
                    f"B{i} {a} {b} I=({closed}/{v[1]:g}+(1-{closed})/{R_OFF:g})*V({a},{b})"
                )
            case "LIM":
                a, b, ctrl, ref = n
                closed = _g(f"V({ctrl},{ref})-{v[0]:g}")
                lines.append(
                    f"B{i} {a} {b} I={closed}*{v[2]:g}*tanh(V({a},{b})/{v[1] * v[2]:g})"
                    f"+V({a},{b})/{R_OFF:g}"
                )
            case _:  # pragma: no cover - the checker only lets known kinds through
                raise ValueError(e.kind)
    lines += models
    lines.append(".options gmin=1e-12")
    if circuit.stop and circuit.step:
        lines.append(f".tran {circuit.step:g} {circuit.stop:g}")
    lines.append(".end")
    return "\n".join(lines) + "\n"


def ngspice_available() -> bool:
    return shutil.which("ngspice") is not None


def ngspice_operating_point(circuit: Circuit) -> dict[str, float] | None:
    """Node voltages of the operating point by ngspice, or None if it is missing or fails."""
    if not ngspice_available():
        return None
    deck = netlist(circuit).replace(".end\n", "")
    deck = "\n".join(line for line in deck.splitlines() if not line.startswith(".tran"))
    deck += "\n.control\nop\nprint all\n.endc\n.end\n"
    with tempfile.TemporaryDirectory(prefix="ptahcad-spice-") as tmp:
        path = Path(tmp) / "circuit.cir"
        path.write_text(deck, encoding="utf-8")
        try:
            run = subprocess.run(
                ["ngspice", "-b", str(path)],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
    found: dict[str, float] = {}
    for match in re.finditer(r"^\s*(\S+)\s*=\s*([-+0-9.eE]+)", run.stdout, re.MULTILINE):
        name, value = match.group(1).lower(), match.group(2)
        if name.startswith(("v(", "n_")):
            key = name[2:-1] if name.startswith("v(") else name
            try:
                found[key] = float(value)
            except ValueError:  # pragma: no cover - the regex only takes numbers
                continue
    by_node = {}
    for node in circuit.nodes:
        key = _node(node, circuit.ground).lower()
        if key == "0":
            by_node[node] = 0.0
        elif key in found:
            by_node[node] = found[key]
    return by_node or None


def compare(solution: Solution, spice: dict[str, float]) -> float:
    """The largest difference between two sets of node voltages, V."""
    common = [n for n in spice if n in solution.voltages]
    return max((abs(solution.voltages[n] - spice[n]) for n in common), default=0.0)
