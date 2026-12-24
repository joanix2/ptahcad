"""The simulation of one board's circuit, as a report (ADR-025).

Operating point: each net's voltage, each element's current and power, what
each source delivers, and the run time on a battery whose capacity is given.
Transient (when the board sets ``simulate``): the nets over time. Checks:
a regulator in dropout, a node joined to nothing. When ngspice is installed,
the operating point is solved again by it and the two are compared.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from ptahcad import diagnostics as diag
from ptahcad.circuit.solve import CircuitError, Solution, operating_point, transient
from ptahcad.circuit.spice import compare, netlist, ngspice_operating_point
from ptahcad.diagnostics import Diagnostic, SourceSpan
from ptahcad.pcb.electric import Circuit

SPICE_TOLERANCE_V = 2e-3
SPICE_SHARE = 1e-3  # of the highest voltage: where ngspice itself stops
DROPOUT_MARGIN_V = 0.02


def _r(x: float, digits: int = 6) -> float:
    value = round(x, digits)
    return 0.0 if value == 0 else value


def _mean(times: tuple[float, ...], values: tuple[float, ...]) -> float:
    """Time average by the trapezoid rule."""
    if len(times) < 2:
        return values[0] if values else 0.0
    area = sum(
        (t1 - t0) * (a + b) / 2
        for t0, t1, a, b in zip(times, times[1:], values, values[1:], strict=False)
    )
    return area / (times[-1] - times[0])


def simulate(
    circuit: Circuit, *, run_transient: bool = True, spice: bool = True
) -> tuple[dict[str, Any], list[Diagnostic]]:
    problems: list[Diagnostic] = []
    span = next((e.span for e in circuit.elements if e.span is not None), None)
    report: dict[str, Any] = {
        "name": circuit.name,
        "ground": circuit.ground,
        "elements": len(circuit.elements),
        "spice": netlist(circuit),
    }
    lonely = _floating(circuit, span, problems)
    report["floating"] = lonely
    try:
        dc = operating_point(circuit)
    except CircuitError as exc:
        problems.append(diag.error(exc.code, exc.message, span))
        return report, problems
    elements: list[dict[str, Any]] = []
    for (name, current), e in zip(dc.currents.items(), circuit.elements, strict=True):
        elements.append(
            {
                "name": name,
                "kind": e.kind,
                "owner": e.owner,
                "nodes": list(e.nodes),
                "current_mA": _r(current * 1e3),
                "power_mW": _r(dc.powers[name] * 1e3),
            }
        )
    sources = _sources(circuit, dc, elements, problems)
    report["dc"] = {
        "voltages_V": {n: _r(v) for n, v in dc.voltages.items()},
        "elements": elements,
        "sources": sources,
        "dissipated_mW": _r(
            sum(max(float(i["power_mW"]), 0.0) for i in elements if i["kind"] != "V")
        ),
    }
    if spice:
        theirs = ngspice_operating_point(circuit)
        if theirs is None:
            report["ngspice"] = {"available": False}
        else:
            gap = compare(dc, theirs)
            highest = max((abs(v) for v in dc.voltages.values()), default=0.0)
            agrees = gap <= max(SPICE_TOLERANCE_V, SPICE_SHARE * highest)
            told = {"max_difference_mV": _r(gap * 1e3, 4), "agrees": agrees}
            report["ngspice"] = {"available": True, **told}
            if not agrees:
                problems.append(
                    diag.warning(
                        "W_CIRCUIT_SPICE_MISMATCH",
                        f"circuit '{circuit.name}': ngspice differs by {gap * 1e3:.2f} mV",
                        span,
                    )
                )
    if run_transient and circuit.stop and circuit.step:
        try:
            run = transient(circuit, circuit.stop, circuit.step)
        except CircuitError as exc:
            problems.append(diag.error(exc.code, exc.message, span))
            return report, problems
        nets = [n for n in run.voltages if "~" not in n and "." not in n]
        # Mean current of each source over the run, and the battery's run time at it.
        for source, e in zip(
            (x for x in sources), (e for e in circuit.elements if e.kind == "V"), strict=True
        ):
            drawn = -_mean(run.times, run.currents[source["name"]])
            source["mean_current_mA"] = _r(drawn * 1e3)
            capacity = e.values[5] if len(e.values) > 5 else 0.0
            if capacity > 0 and drawn > 0:
                source["run_time_h"] = _r(capacity / drawn / 3600, 3)
                source["run_time_from"] = "transient"
        report["transient"] = {
            "stop_s": circuit.stop,
            "step_s": circuit.step,
            "times_s": [_r(t, 9) for t in run.times],
            "voltages_V": {n: [_r(v, 5) for v in run.voltages[n]] for n in nets},
            "currents_mA": {
                name: [_r(c * 1e3, 5) for c in values]
                for (name, values), e in zip(run.currents.items(), circuit.elements, strict=True)
                if e.kind in {"V", "L", "LDO", "CHG"}
            },
        }
    return report, problems


def _floating(circuit: Circuit, span: SourceSpan | None, problems: list[Diagnostic]) -> list[str]:
    """Nodes joined to one element only: a pin forgotten in the schematic."""
    uses = Counter(n for e in circuit.elements for n in e.nodes)
    lonely = sorted(n for n, k in uses.items() if k == 1 and n != circuit.ground)
    if lonely:
        problems.append(
            diag.warning(
                "W_CIRCUIT_FLOATING",
                f"circuit '{circuit.name}': {len(lonely)} node(s) joined to one element only: "
                + ", ".join(lonely[:10])
                + (" ..." if len(lonely) > 10 else ""),
                span,
            )
        )
    return lonely


def _sources(
    circuit: Circuit, dc: Solution, elements: list[dict[str, Any]], problems: list[Diagnostic]
) -> list[dict[str, Any]]:
    """Each voltage source with its battery life, and regulators that drop out."""
    sources = []
    for item, e in zip(elements, circuit.elements, strict=True):
        if e.kind != "V":
            continue
        drawn = -float(item["current_mA"])
        source: dict[str, Any] = {
            "name": item["name"],
            "voltage_V": _r(dc.voltages[e.nodes[0]] - dc.voltages[e.nodes[1]]),
            "current_mA": _r(drawn),
            "power_mW": _r(-float(item["power_mW"])),
        }
        capacity = e.values[5] if len(e.values) > 5 else 0.0
        if capacity > 0 and drawn > 0:
            hours = capacity / (drawn * 1e-3) / 3600
            source["capacity_mAh"] = _r(capacity / 3.6, 3)
            source["run_time_h"] = _r(hours, 3)
        sources.append(source)
    for e, item in zip(circuit.elements, elements, strict=True):
        if e.kind != "LDO":
            continue
        vin = dc.voltages[e.nodes[0]] - dc.voltages[e.nodes[2]]
        if vin - e.values[1] < e.values[0] - DROPOUT_MARGIN_V:
            problems.append(
                diag.warning(
                    "W_CIRCUIT_DROPOUT",
                    f"{item['name']}: input {vin:.3f} V is too low to hold {e.values[0]:.3f} V "
                    f"(dropout {e.values[1]:.3f} V)",
                    e.span,
                )
            )
    return sources
