"""Circuit simulation of boards (ADR-025): units, models, solver, SPICE."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest
from threadpoolctl import threadpool_info, threadpool_limits

from ptahcad.api import circuits
from ptahcad.circuit import CircuitError, operating_point, report, transient
from ptahcad.circuit.spice import compare, netlist, ngspice_available, ngspice_operating_point
from ptahcad.pcb.electric import Circuit, Element
from tests.support import codes, compile_ok


def found(result: object) -> list[str]:
    return [d.code for d in getattr(result, "diagnostics", ())]


HEAD = """import pcb.layout as pcb
import pcb.parts as pp
import pcb.circuit as circuit
"""


def e(kind: str, nodes: str, *values: float) -> Element:
    return Element(kind, tuple(nodes.split()), values, "t")


def c(*elements: Element, stop: float | None = None, step: float | None = None) -> Circuit:
    nodes = tuple(n for x in elements for n in x.nodes)
    return Circuit("t", elements, "GND" if "GND" in nodes else None, stop, step)


# ---- units -------------------------------------------------------------------------


def test_electrical_units_check_dimensions() -> None:
    compile_ok(
        "let v: Voltage = 3.3V\nlet i: Current = 20mA\nlet r: Resistance = v / i\n"
        "let p: Power = v * i\nlet q: Charge = 35mAh\nlet t: Time = q / i\n"
        "let tau: Time = 1kohm * 1uF\nlet f: Frequency = 1 / tau\nlet l: Inductance = 50uH"
    )
    assert codes("let v: Voltage = 3mA")
    assert codes("let x = 1V + 1A")


# ---- solver ------------------------------------------------------------------------


def test_divider_diode_and_regulator_match_the_hand_values() -> None:
    sol = operating_point(
        c(
            e("V", "VIN GND", 5, 0, 0, 0, 0),
            e("R", "VIN MID", 1000),
            e("R", "MID GND", 1000),
            e("LDO", "VIN OUT GND", 3.3, 0.25, 0),
            e("R", "OUT GND", 330),
        )
    )
    assert sol.voltages["MID"] == pytest.approx(2.5, abs=1e-8)
    assert sol.voltages["OUT"] == pytest.approx(3.3, abs=2e-3)
    # The regulator takes its output current from its input.
    assert sol.currents["t.V(VIN,GND)"] == pytest.approx(-(2.5e-3 + 3.3 / 330), rel=1e-3)


def test_regulator_drops_out_when_its_input_is_low() -> None:
    sol = operating_point(
        c(
            e("V", "VIN GND", 3.4, 0, 0, 0, 0),
            e("LDO", "VIN OUT GND", 3.3, 0.25, 0),
            e("R", "OUT GND", 1000),
        )
    )
    assert sol.voltages["OUT"] == pytest.approx(3.15, abs=0.02)


def test_converter_takes_the_power_of_its_output() -> None:
    sol = operating_point(
        c(
            e("V", "VIN GND", 12, 0, 0, 0, 0),
            e("LDO", "VIN OUT GND", 3.3, 0.5, 0, 0.9),
            e("R", "OUT GND", 33),
        )
    )
    out = sol.voltages["OUT"]
    drawn = -sol.currents["t.V(VIN,GND)"]
    assert out == pytest.approx(3.3, abs=6e-3)
    assert drawn * 12 == pytest.approx(out**2 / 33 / 0.9, rel=1e-6)
    lost = sol.powers["t.LDO(VIN,OUT,GND)"]
    assert lost == pytest.approx(out**2 / 33 * (1 / 0.9 - 1), rel=1e-6)


def test_a_converter_loses_more_as_its_current_grows() -> None:
    """Its switches are a resistance: what they lose goes up with the square of the current."""

    def lost(load: float) -> tuple[float, float]:
        sol = operating_point(
            c(
                e("V", "VIN GND", 12, 0, 0, 0, 0),
                e("LDO", "VIN OUT GND", 5, 0.5, 0, 0.97, 0.001, 0.05),
                e("R", "OUT GND", load),
            )
        )
        out = sol.voltages["OUT"]
        assert -sol.currents["t.V(VIN,GND)"] * 12 == pytest.approx(
            out**2 / load + sol.powers["t.LDO(VIN,OUT,GND)"], rel=1e-6
        )
        return out / load, sol.powers["t.LDO(VIN,OUT,GND)"]

    for load in (5.0, 1.0):
        amps, watts = lost(load)
        assert watts == pytest.approx(amps**2 * load * (1 / 0.97 - 1) + 0.05 * amps**2, rel=1e-6)


def test_electronic_fuse_passes_a_load_and_holds_a_short() -> None:
    def through(load: float, ctrl: float) -> tuple[float, float]:
        sol = operating_point(
            c(
                e("V", "IN GND", 12, 0, 0, 0, 0),
                e("V", "ON GND", ctrl, 0, 0, 0, 0),
                e("LIM", "IN OUT ON GND", 1.2, 0.031, 3),
                e("R", "OUT GND", load),
            )
        )
        return sol.currents["t.LIM(IN,OUT,ON,GND)"], sol.voltages["OUT"]

    current, out = through(12, 3.3)  # 1 A: almost its resistance alone
    assert current == pytest.approx(1, rel=0.01)
    assert out == pytest.approx(12, abs=0.05)
    current, out = through(0.05, 3.3)  # a short: the limit
    assert current == pytest.approx(3, rel=1e-3)
    assert out < 0.2
    assert through(12, 0)[0] < 1e-6  # off


def test_a_transistor_that_carries_its_own_gate_supply_converges() -> None:
    # A low-side switch driven by the battery it switches: Newton alone jumps from open to
    # closed; soft switches made sharp find the closed state.
    sol = operating_point(
        c(
            e("V", "P N", 12, 0, 0, 0, 0),
            e("R", "P G", 4700),
            e("R", "G N", 1e6),
            e("SW", "GND N G N", 2, 0.003, 0),
            e("V", "ON GND", 3, 0, 0, 0, 0),
            e("LIM", "P OUT ON GND", 1.2, 0.03, 3),
            e("R", "OUT GND", 6),
        )
    )
    assert sol.voltages["N"] == pytest.approx(-0.003 * 2, abs=1e-3)
    assert sol.voltages["OUT"] == pytest.approx(12, abs=0.1)


def test_a_supply_that_turns_over_at_once_is_followed() -> None:
    # Swapped wires put right in one step: a transistor held open closes, and its gate with
    # it. Newton jumps from one state to the other; slowed down, it settles in the right one.
    run = transient(
        c(
            e("V", "SWAPPED GND", -12, 0, 0, 0, 0),
            e("V", "RIGHT SWAPPED", 0, 24, 5e-3, 0, 2),
            e("V", "BATTERY RIGHT", 0, 4.8, 50e-3, 0, 2),
            e("R", "BATTERY POWER", 0.05),
            e("R", "POWER FUSED", 0.005),
            e("SW", "FUSED VIN VIN GATE", 1.3, 0.055, 0),
            e("V", "KNEE GATE", 7.5, 0, 0, 0, 0),
            e("R", "VIN AWAKE", 1e5),
            e("R", "AWAKE GND", 33e3),
            e("LDO", "VSYS V3V3 GND", 3.3, 0.5, 25e-6, 0.85, 0.05),
            e("LIM", "V3V3 GND V3V3 GND", 1, 5 / 3, 0.06),
        ),
        5.5e-3,
        50e-6,
    )
    assert run.voltages["VIN"][0] < 0.1
    assert run.voltages["VIN"][-1] == pytest.approx(12, abs=0.01)


def test_small_matrices_are_solved_by_one_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """The threads of the library wait for one another: on a busy computer, fifty times longer."""
    solve, seen = np.linalg.solve, set[int]()

    def watched(a: Any, b: Any) -> Any:
        seen.update(lib["num_threads"] for lib in threadpool_info() if lib["user_api"] == "blas")
        return solve(a, b)

    monkeypatch.setattr(np.linalg, "solve", watched)
    wires = c(e("V", "IN GND", 5, 0, 0, 0, 0), e("R", "IN OUT", 1000), e("C", "OUT GND", 1e-6))
    with threadpool_limits(4):
        transient(wires, 1e-6, 1e-7)
        operating_point(wires)
        assert seen == {1}
        assert {lib["num_threads"] for lib in threadpool_info() if lib["user_api"] == "blas"} != {1}


def test_led_follows_its_forward_voltage() -> None:
    sol = operating_point(
        c(e("V", "A GND", 3.3, 0, 0, 0, 0), e("R", "A K", 1000), e("D", "K GND", 2.0, 1e-3, 2))
    )
    vf = sol.voltages["K"]
    assert 1.9 < vf < 2.05
    assert sol.currents["t.R(A,K)"] == pytest.approx((3.3 - vf) / 1000)


def test_switch_follows_its_control_and_inversion() -> None:
    def out(ctrl: float, inverted: float) -> float:
        sol = operating_point(
            c(
                e("V", "VM GND", 4, 0, 0, 0, 0),
                e("V", "IN GND", ctrl, 0, 0, 0, 0),
                e("SW", "VM OUT IN GND", 1.6, 0.1, inverted),
                e("R", "OUT GND", 10),
            )
        )
        return sol.voltages["OUT"]

    assert out(3.3, 0) == pytest.approx(4 * 10 / 10.1, rel=1e-6)
    assert out(0.0, 0) < 1e-6
    assert out(0.0, 1) == pytest.approx(4 * 10 / 10.1, rel=1e-6)


def test_charger_stops_at_its_voltage() -> None:
    def charge(vbat: float) -> float:
        sol = operating_point(
            c(
                e("V", "VIN GND", 5, 0, 0, 0, 0),
                e("V", "CELL GND", vbat, 0, 0, 0, 0),
                e("R", "CELL BAT", 0.01),
                e("CHG", "VIN BAT GND", 0.033, 4.2, 0),
            )
        )
        return sol.currents["t.CHG(VIN,BAT,GND)"]

    assert charge(3.7) == pytest.approx(0.033, rel=1e-3)
    assert charge(4.3) < 1e-6


def test_rc_charges_with_its_time_constant() -> None:
    run = transient(
        c(e("V", "IN GND", 0, 1, 1e-6, 0, 2), e("R", "IN OUT", 1000), e("C", "OUT GND", 1e-6)),
        5e-3,
        1e-6,
        max_points=5000,
    )
    k = min(range(len(run.times)), key=lambda i: abs(run.times[i] - 1.001e-3))
    assert run.voltages["OUT"][k] == pytest.approx(1 - math.exp(-1), abs=2e-3)


def test_rl_current_rises_with_its_time_constant() -> None:
    run = transient(
        c(e("V", "IN GND", 0, 1, 1e-7, 0, 2), e("R", "IN M", 10), e("L", "M GND", 1e-3)),
        5e-4,
        1e-7,
        max_points=5000,
    )
    k = min(range(len(run.times)), key=lambda i: abs(run.times[i] - 1.001e-4))
    assert run.currents["t.L(M,GND)"][k] == pytest.approx(0.1 * (1 - math.exp(-1)), abs=2e-4)


def test_pulse_source_switches_at_its_duty() -> None:
    run = transient(
        c(e("V", "IN GND", 0, 3.3, 1e-4, 0.25, 1), e("R", "IN GND", 1000)), 1e-4, 1e-6, 1000
    )
    high = sum(1 for v in run.voltages["IN"][1:] if v > 1)
    assert high == pytest.approx(25, abs=1)


def test_circuit_without_ground_or_with_a_source_loop_is_refused() -> None:
    with pytest.raises(CircuitError) as missing:
        operating_point(Circuit("t", (e("R", "A B", 1),), None))
    assert missing.value.code == "E_CIRCUIT_NO_GROUND"
    with pytest.raises(CircuitError) as loop:
        operating_point(c(e("V", "A GND", 1, 0, 0, 0, 0), e("V", "A GND", 2, 0, 0, 0, 0)))
    assert loop.value.code == "E_CIRCUIT_SINGULAR"


# ---- SPICE -------------------------------------------------------------------------


def test_netlist_has_every_kind_of_element() -> None:
    deck = netlist(
        c(
            e("V", "IN GND", 0, 3.3, 5e-5, 0.5, 1),
            e("V", "ST GND", 0, 1, 1e-3, 0, 2),
            e("I", "IN GND", 1e-3),
            e("R", "IN A", 10),
            e("C", "A GND", 1e-6),
            e("L", "A B", 1e-6),
            e("D", "B GND", 0.7, 1e-3, 2),
            e("LDO", "IN O GND", 3.3, 0.2, 1e-5),
            e("CHG", "IN O GND", 0.03, 4.2, 1e-5),
            e("SW", "IN O ST GND", 1.6, 0.1, 1),
            e("LDO", "IN O GND", 3.3, 0.2, 1e-5, 0.9),
            e("LIM", "IN O ST GND", 1.2, 0.03, 3),
            e("LDO", "IN O GND", 3.3, 0.2, 1e-5, 0.9, 0.01, 0.05),
            stop=1e-3,
            step=1e-6,
        )
    )
    for token in ("PULSE(", "PWL(", "I3 ", "R4 ", "C5 ", "L6 ", ".model D7", "F8 ", "B9 ", "B10 "):
        assert token in deck
    assert "B11i " in deck  # a converter: the power, not the current
    assert "F11 " not in deck
    assert "B12 " in deck
    assert "+0.05*I(V13s)^2" in deck  # what its switches lose
    assert "tanh" in deck
    assert ".tran 1e-06 0.001" in deck
    assert " 0 " in deck  # the ground is node 0


@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_ngspice_agrees_with_the_solver() -> None:
    circuit = c(
        e("V", "VIN GND", 4, 0, 0, 0, 0),
        e("R", "VIN A", 1000),
        e("D", "A GND", 2, 1e-3, 2),
        e("LDO", "VIN O GND", 3.3, 0.25, 55e-6),
        e("R", "O GND", 100),
        e("V", "C GND", 3.3, 0, 0, 0, 0),
        e("SW", "VIN M C GND", 1.6, 0.2, 0),
        e("R", "M GND", 20),
        e("CHG", "VIN B GND", 0.03, 4.2, 5e-4),
        e("V", "CELL GND", 3.6, 0, 0, 0, 0),
        e("R", "CELL B", 1),
        e("LDO", "VIN P GND", 1.8, 0.5, 0, 0.9),
        e("R", "P GND", 10),
        e("LIM", "VIN Q C GND", 1.2, 0.03, 0.5),
        e("R", "Q GND", 1),
    )
    theirs = ngspice_operating_point(circuit)
    assert theirs is not None
    assert compare(operating_point(circuit), theirs) < 1e-3


# ---- from the language -------------------------------------------------------------

BOARD = (
    HEAD
    + """
let r = pcb.put(pp.resistor_0402(r = 1kohm), "R1", (0mm, 0mm), value = "1k")
let d = pcb.put(pp.led_0402(vf = 2V), "D1", (2mm, 0mm))
let p = pcb.put(pp.pad(), "P1", (-2mm, 0mm))
board b {
    outline = pcb.rectangle(8mm, 4mm)
    parts = [r, d, p]
    nets = [pcb.net("IN", [pcb.pin(r, "p1"), pcb.pin(p, "p")]),
            pcb.net("A", [pcb.pin(r, "p2"), pcb.pin(d, "A")]),
            pcb.net("GND", [pcb.pin(d, "K")])]
    circuit = concat(circuit.battery("IN", "GND", 3.3V, r = 0ohm + 0.01ohm, capacity = 10mAh),
                     [circuit.capacitor("IN", "GND", 1uF)])
    simulate = circuit.transient(stop = 1ms, step = 10us)
}
"""
)


@pytest.mark.parametrize(
    ("volts", "apart", "agree"),
    [(1, 0.001, True), (1, 0.003, False), (12, 0.003, True), (12, 0.02, False)],
)
def test_two_simulators_agree_to_a_thousandth(
    monkeypatch: pytest.MonkeyPatch, volts: float, apart: float, agree: bool
) -> None:
    """ngspice itself stops at 0.1 %: 3 mV are nothing on 12 V, and too much on 1 V."""
    divider = c(e("V", "A GND", volts), e("R", "A B", 1e3), e("R", "B GND", 1e3))
    theirs = {"A": volts, "B": volts / 2 + apart}
    monkeypatch.setattr(report, "ngspice_operating_point", lambda _: theirs)
    told, problems = report.simulate(divider)
    assert told["ngspice"]["agrees"] is agree
    assert told["ngspice"]["max_difference_mV"] == pytest.approx(apart * 1e3)
    assert ("W_CIRCUIT_SPICE_MISMATCH" in [p.code for p in problems]) is not agree


def test_board_models_and_circuit_are_simulated() -> None:
    result = circuits(compile_ok(BOARD), spice=False)
    assert result.ok, result.render()
    (board,) = result.boards
    assert board["simulated"]
    dc = board["dc"]
    led = dc["voltages_V"]["A"] - dc["voltages_V"]["GND"]
    assert 1.9 < led < 2.05
    (battery,) = [s for s in dc["sources"] if s.get("capacity_mAh")]
    assert battery["current_mA"] == pytest.approx((3.3 - led) / 1000 * 1000, rel=0.02)
    assert battery["run_time_h"] > 5
    assert board["transient"]["times_s"][-1] == pytest.approx(1e-3)
    assert "IN" in board["transient"]["voltages_V"]
    assert ".tran" in board["spice"]
    assert result.report()["boards"][0]["name"] == "b"


def test_board_without_models_is_not_simulated() -> None:
    source = (
        HEAD
        + """
let p = pcb.put(pp.pad(), "P1", (-2mm, 0mm))
let q = pcb.put(pp.pad(), "P2", (2mm, 0mm))
board b {
    outline = pcb.rectangle(8mm, 4mm)
    parts = [p, q]
    nets = [pcb.net("GND", [pcb.pin(p, "p"), pcb.pin(q, "p")])]
}
"""
    )
    result = circuits(compile_ok(source))
    assert [b["simulated"] for b in result.boards] == [False]


def test_unknown_board_is_reported() -> None:
    assert "E_UNKNOWN_BOARD" in found(circuits(compile_ok(BOARD), board="nope"))


def test_bad_elements_and_settings_are_reported() -> None:
    bad = BOARD.replace(
        '[circuit.capacitor("IN", "GND", 1uF)]',
        '[{kind = "Q", nodes = ["IN"], values = [1]}]',
    )
    assert "E_CIRCUIT_BAD_ELEMENT" in codes(bad)
    no_settings = BOARD.replace("circuit.transient(stop = 1ms, step = 10us)", "{stop = 1ms}")
    assert "E_CIRCUIT_BAD_ELEMENT" in codes(no_settings)
    wrong_unit = BOARD.replace(
        "circuit.transient(stop = 1ms, step = 10us)", "{stop = 1ms, step = 1mm}"
    )
    assert "E_TYPE_MISMATCH" in codes(wrong_unit)


def test_floating_node_and_dropout_are_warned() -> None:
    source = (
        HEAD
        + """
let u = pcb.put(pcb.chip("Package_TO_SOT_SMD:SOT-23-5",
    [("VIN", "1"), ("GND", "2"), ("VOUT", "5"), ("NC", "3")], box(1mm, 1mm, 1mm),
    model = [circuit.regulator("VIN", "VOUT", "GND", 3.3V), circuit.resistor("NC", "VOUT", 1ohm)]),
    "U1", (0mm, 0mm))
board b {
    outline = pcb.rectangle(8mm, 4mm)
    parts = [u]
    nets = [pcb.net("VBAT", [pcb.pin(u, "VIN")]), pcb.net("GND", [pcb.pin(u, "GND")]),
            pcb.net("V3", [pcb.pin(u, "VOUT")])]
    circuit = concat(circuit.battery("VBAT", "GND", 3V), [circuit.resistor("V3", "GND", 1kohm)])
}
"""
    )
    reported = found(circuits(compile_ok(source), spice=False))
    assert "W_CIRCUIT_DROPOUT" in reported
    assert "W_CIRCUIT_FLOATING" in reported
