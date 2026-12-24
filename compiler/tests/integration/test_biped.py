"""The self-sizing biped: sizing, printed parts, electronics, shape problems."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
import pytest

pytest.importorskip("build123d", reason="the 'cad' extra is not installed")

from ptahcad.api import (
    CompileResult,
    check_file,
    check_source,
    circuits,
    generate,
    kinematics,
    show,
)
from ptahcad.assembly import lower_assembly
from ptahcad.backends.build123d.assembly import apart, interference_mm3, place
from ptahcad.backends.build123d.evaluate import realise
from ptahcad.geometry.lower import lower_solid
from ptahcad.pcb.make import make_board
from ptahcad.semantic.typed import TypedProgram

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "mini_bipede.ptah"
BOUGHT = {"motor", "computer", "camera", "pack", "power_board"}

SIZING = """
import catalog.servos
import catalog.computers
import catalog.batteries
import catalog.sensors
import robots.sizing
let need = sizing.needs(autonomy = 15min)
fn pick(c, need) = sizing.best(sizing.candidates(
    servos.all(), [c], batteries.all(), sensors.rpi_camera_v2(), need))
let orin = pick(computers.jetson_orin_nano(), need)
let zero = pick(computers.raspberry_pi_zero_2w(), need)
let weak = sizing.size(servos.sg90(), computers.jetson_orin_nano(), batteries.lipo_3s_1300(),
                       sensors.rpi_camera_v2(), need)
let names = [orin.servo.name, orin.battery.name]
let heavier = orin.mass > zero.mass
let orin_worst = orin.worst
let zero_worst = zero.worst
let weak_torque = weak.checks.torque
"""

COUNTING = """
import catalog.servos
import catalog.computers
import catalog.batteries
import catalog.sensors
import robots.sizing
fn pick(computer: Power, choices) = sizing.best(sizing.candidates([servos.sts3215_12v()],
    [computers.jetson_orin_nano(power = computer)], choices, sensors.rpi_camera_v2(),
    sizing.needs(autonomy = 15min, structure = 1.2, usable = 0.7)))
fn three() = [batteries.pack(batteries.li_ion_3000(), 3, 1)]
let calm = pick(15W, batteries.packs(batteries.li_ion_3000()))
let hungry = pick(25W, three())
let count = calm.battery.count
let calm_plug = calm.checks.plug
let hungry_plug = hungry.checks.plug
let hungry_worst = hungry.worst
"""

# Alternate functions of the STM32G474 pins used as serial ports (KiCad symbol, from DS12288).
SERIAL = {
    "PC1": "LPUART1_TX", "PC0": "LPUART1_RX", "PB1": "LPUART1_DE",
    "PA2": "USART2_TX", "PA3": "USART2_RX", "PA1": "USART2_DE",
    "PB10": "USART3_TX", "PB11": "USART3_RX", "PB14": "USART3_DE",
    "PC10": "UART4_TX", "PC11": "UART4_RX", "PA15": "UART4_DE",
    "PC12": "UART5_TX", "PD2": "UART5_RX", "PB4": "UART5_DE",
}  # fmt: skip
LIMBS = ("LEFT_LEG", "RIGHT_LEG", "LEFT_ARM", "RIGHT_ARM", "NECK")


@cache
def _program() -> tuple[CompileResult, TypedProgram]:
    result = check_file(EXAMPLE)
    assert result.ok, result.render()
    assert result.typed is not None
    return result, result.typed


@cache
def _solids() -> dict[str, Any]:
    _, program = _program()
    lowered = lower_assembly(program, program.assemblies[0], {})
    out: dict[str, Any] = {}
    for part in lowered.parts.values():
        name = part.symbol.name
        if name not in out:
            assert part.geometry is not None, name
            shape = lower_solid(program, part.geometry, name, {}, {}).shape
            assert shape is not None
            out[name] = realise(shape).part
            assert out[name] is not None, name
            assert out[name].is_valid, name
    return out


def _shown(result: CompileResult, name: str) -> str:
    text = show(result, name)
    assert text is not None, name
    return text.split(" = ")[1]


def test_the_example_passes_its_own_validators() -> None:
    result, _ = _program()
    assert result.diagnostics == ()
    report = kinematics(result)
    assert report.ok, report.render()
    (asm,) = report.report()["assemblies"]
    assert asm["graph"]["dof"] == 15


def test_sizing_picks_parts_that_pass_and_rejects_the_first_servos() -> None:
    result = check_source(SIZING, "sizing.ptah")
    assert result.ok, result.render()
    assert _shown(result, "names") == "[STS3215 12 V, LiPo 3S 1300 mAh]"
    assert _shown(result, "heavier").lower() == "true"
    value = {n: float(_shown(result, n)) for n in ("orin_worst", "zero_worst", "weak_torque")}
    assert value["orin_worst"] >= 1
    assert value["zero_worst"] >= 1
    assert value["weak_torque"] < 0.5  # the SG90 of the first robot


def test_printed_mass_is_estimated_before_drawing_the_parts() -> None:
    result, program = _program()
    solids = _solids()
    lowered = lower_assembly(program, program.assemblies[0], {})
    names = [p.symbol.name for p in lowered.parts.values()]
    grams = sum(solids[n].volume * 1.24e-3 for n in names if n not in BOUGHT)
    # The program allows for the generated parts, heavier than the ones it draws.
    drawn = float(_shown(result, "design.printed").split()[0]) / float(
        _shown(result, "need.structure")
    )
    assert drawn == pytest.approx(grams, rel=0.1)


def test_no_part_meets_another_at_rest() -> None:
    _, program = _program()
    solids = _solids()
    lowered = lower_assembly(program, program.assemblies[0], {})
    assert lowered.model is not None
    placed = {
        i: place(solids[lowered.parts[i].symbol.name], t.rotation, t.translation)
        for i, t in lowered.model.pose({}).placements.items()
    }
    boxes = {i: s.bounding_box() for i, s in placed.items()}
    ids = list(placed)
    for k, a in enumerate(ids):
        for b in ids[k + 1 :]:
            if not apart(boxes[a], boxes[b]):
                assert interference_mm3(placed[a], placed[b]) < 1e-3, (a, b)


def test_the_power_board_joins_every_pin_that_matters() -> None:
    _, program = _program()
    (board,) = program.boards
    made = make_board(program, board, {})
    assert made.ok, [d.message for d in made.diagnostics]
    summary = made.summary()
    free = {p for p in summary["unconnected_pins"] if not p.startswith("U7.")}
    # The servos' fuses latch off (MODE open); the rest of the free pins are spare ports.
    assert free == {"U2.MODE", "U3.MODE", "U4.MODE"}


def test_the_program_counts_the_batteries() -> None:
    result = check_source(COUNTING, "counting.ptah")
    assert result.ok, result.render()
    assert float(_shown(result, "count")) == 3
    assert float(_shown(result, "calm_plug")) > 1.2
    # At 25 W the mean current is over the 3 A of a plug: three batteries no longer do.
    assert float(_shown(result, "hungry_plug")) < 1
    assert float(_shown(result, "hungry_worst")) < 1


def test_each_limb_has_its_own_serial_port_with_a_hardware_driver_enable() -> None:
    _, program = _program()
    (board,) = program.boards
    model = make_board(program, board, {}).model
    assert model is not None
    pins = {name: set(ends) for name, ends in model.nets}
    ports = set()
    for limb in LIMBS:
        functions = {}
        for function in ("TX", "RX", "DE"):
            (pin,) = (p for ref, p in pins[f"{limb}_{function}"] if ref == "U7")
            functions[function] = SERIAL[pin]
        (port,) = {f.split("_")[0] for f in functions.values()}  # the three on one port
        assert functions == {f: f"{port}_{f}" for f in ("TX", "RX", "DE")}
        ports.add(port)
        connectors = [ref for ref, _ in pins[f"{limb}_DATA"] if ref.startswith("J")]
        assert len(connectors) == 1
    assert len(ports) == 5


def test_the_drive_board_holds_a_short_and_an_emergency_stop() -> None:
    result, _ = _program()
    simulated = circuits(result)
    errors = [d.message for d in simulated.diagnostics if d.code.startswith("E_")]
    assert not errors
    run = simulated.boards[0]["transient"]
    times, volts = run["times_s"], run["voltages_V"]

    def at(net: str, ms: float) -> float:
        return float(volts[net][min(range(len(times)), key=lambda i: abs(times[i] - ms / 1e3))])

    # Walking on batteries almost empty: the computer keeps the 9 V it asks for.
    assert min(v for t, v in zip(times, volts["VCOMPUTER"], strict=True) if t < 0.0199) > 9
    # A leg in short circuit: its own rail falls; the computer stays far above the 5.5 V
    # where it switches off, the logic keeps its 3.3 V and the other limbs their power.
    assert at("VLEFT", 25) < 0.5
    assert at("VCOMPUTER", 25) > 8
    assert at("V3V3", 25) == pytest.approx(3.3, abs=0.02)
    assert at("VRIGHT", 25) > 8
    # Emergency stop: the fuses of the servos open, the computer runs on.
    assert at("SERVOS_ON", 39) < 0.8
    assert at("VRIGHT", 39) < 6
    assert at("VCOMPUTER", 39) > 9


@pytest.mark.parametrize(
    "name", ["limb_shape", "hip_shape", "ankle_shape", "foot_shape", "pelvis_shape"]
)
def test_shape_problems_hold_their_supports_and_loads(name: str) -> None:
    pytest.importorskip("scipy", reason="the 'topo' extra is not installed")
    result, _ = _program()
    made = generate(result, name, dry_run=True)
    assert not made.diagnostics
    stats = made.stats
    assert stats["fixed_voxels"] > 50
    assert min(stats["load_voxels"]) >= 3
    assert stats["keep_voxels"] < 0.2 * stats["design_voxels"]


def test_the_delivered_results_fit_the_program() -> None:
    """examples/mini_bipede: one optimised shape for each `generate` block, and a whole network."""
    folder = ROOT / "examples" / "mini_bipede"
    blocks = set(re.findall(r"^generate (\w+)", EXAMPLE.read_text(encoding="utf-8"), re.M))
    assert blocks == {f.stem for f in (folder / "formes").glob("*.stl")}
    for block in blocks:
        made = json.loads((folder / "formes" / f"{block}.json").read_text(encoding="utf-8"))
        assert made["ok"], block
        assert made["converged"], block
    steps = (folder / "marche" / "etapes").glob("*.npz")
    for path in [folder / "marche" / "politique.npz", *steps]:
        with np.load(path) as net:
            assert net["w0"].shape[1] == net["mean"].size == net["std"].size == 54
            assert net["w3"].shape[0] == 14  # every motor but the neck
    for scene in json.loads((folder / "marche" / "film.json").read_text(encoding="utf-8")):
        assert (ROOT / scene["policy"]).is_file()
