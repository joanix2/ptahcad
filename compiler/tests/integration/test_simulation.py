"""Milestone 5: masses, MJCF export and MuJoCo checks, against analytic physics."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

pytest.importorskip("build123d", reason="the 'cad' extra is not installed")
pytest.importorskip("mujoco", reason="the 'sim' extra is not installed")

import mujoco
import numpy as np

from ptahcad.api import SimResult, check_file, check_source, simulate
from ptahcad.ir.transform import Transform
from ptahcad.sim.mjcf import quaternion

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"

# An arm on a horizontal axis: at rest it is horizontal, so gravity acts on it.
PENDULUM = """
param length: Length = 60mm
param width: Length = 10mm
param thickness: Length = 5mm

part base {{
    material = PLA
    geometry = box(20mm, 20mm, 20mm)
    interface foot = mount(origin = (0mm, 0mm, -10mm), axis = (0, 0, -1))
    interface pivot = {pivot}(origin = (0mm, 10mm, 0mm), axis = (0, 1, 0))
}}

part arm {{
    material = PLA
    geometry = translate(
        box(length, width, thickness), (length / 2 - width / 2, 0mm, thickness / 2)
    )
    interface hub = bore(axis = (0, 0, -1))
}}

assembly pendulum {{
    instance b = base
    instance a = arm
    ground b.foot
    joint pivot = revolute({joint}, (-200deg, 200deg))
}}
"""


def pendulum(
    tmp_path: Path, *, pivot: str = "shaft", joint: str = "b.pivot, a.hub", **kw: object
) -> SimResult:
    source = PENDULUM.format(pivot=pivot, joint=joint)
    result = check_source(source, "pendulum.ptah")
    assert result.ok, result.render()
    return simulate(result, tmp_path, **kw)  # type: ignore[arg-type]


def _arm_constants(report: SimResult) -> tuple[float, float, float]:
    """Mass, pivot-to-COM distance and inertia about the pivot axis (the arm's local Z)."""
    arm = report.assemblies[0]["parts"]["arm"]
    m = arm["mass_kg"]
    cx, cy, _ = arm["centre_m"]
    d = math.hypot(cx, cy)
    return m, d, arm["inertia_kg_m2"][2][2] + m * d * d


def test_examples_simulate_and_match_the_ir(tmp_path: Path) -> None:
    cases = (("hinge", 24.8, ["pivot"]), ("two_servo_arm", 24.324, ["shoulder", "elbow"]))
    for name, mass_g, joints in cases:
        report = simulate(check_file(EXAMPLES / f"{name}.ptah"), tmp_path / name)
        assert report.ok, report.render()
        (a,) = report.assemblies
        checks = a["checks"]
        assert checks["mass"]["computed_kg"] == pytest.approx(mass_g / 1000, rel=1e-9)
        assert checks["mass"]["mujoco_kg"] == pytest.approx(checks["mass"]["computed_kg"], rel=1e-9)
        assert len(checks["poses"]) == 1 + 2 * len(joints)
        assert all(p["max_error"] < 1e-9 for p in checks["poses"])
        assert checks["dynamics"]["stable"]
        assert checks["dynamics"]["actuated"] == joints
        assert Path(a["mjcf"]).exists()
        assert all(Path(m).exists() for m in a["meshes"])


def test_mass_of_the_hinge_arm_is_analytic(tmp_path: Path) -> None:
    report = simulate(check_file(EXAMPLES / "hinge.ptah"), tmp_path)
    arm = report.assemblies[0]["parts"]["arm"]
    m = 80e-3 * 10e-3 * 5e-3 * 1240
    assert arm["mass_kg"] == pytest.approx(m, rel=1e-9)
    assert arm["centre_m"] == pytest.approx([0.035, 0, 0.0025], abs=1e-12)
    izz = m * (0.08**2 + 0.01**2) / 12
    assert arm["inertia_kg_m2"][2][2] == pytest.approx(izz, rel=1e-9)


def test_mjcf_is_deterministic(tmp_path: Path) -> None:
    source = check_file(EXAMPLES / "two_servo_arm.ptah")
    first = simulate(source, tmp_path / "a").assemblies[0]
    second = simulate(source, tmp_path / "b").assemblies[0]
    assert Path(first["mjcf"]).read_bytes() == Path(second["mjcf"]).read_bytes()


def _period(xml: Path, seconds: float) -> tuple[float, float]:
    """Period (time between successive maxima of q) and the maximum |q| of a free swing."""
    m = mujoco.MjModel.from_xml_path(str(xml))
    d = mujoco.MjData(m)
    peaks: list[float] = []
    amplitude = 0.0
    previous = 0.0
    while d.time < seconds:
        mujoco.mj_step(m, d)
        q, v = float(d.qpos[0]), float(d.qvel[0])
        amplitude = max(amplitude, abs(q))
        if previous > 0 >= v:
            peaks.append(float(d.time))
        previous = v
    assert len(peaks) >= 3
    return (peaks[-1] - peaks[0]) / (len(peaks) - 1), amplitude


def _complete_elliptic_k(k: float) -> float:
    a, b = 1.0, math.sqrt(1 - k * k)
    while abs(a - b) > 1e-15:
        a, b = (a + b) / 2, math.sqrt(a * b)
    return math.pi / (2 * a)


def test_free_pendulum_has_the_analytic_period(tmp_path: Path) -> None:
    report = pendulum(tmp_path, steps=10)
    assert report.ok, report.render()
    assert report.assemblies[0]["joints"][0]["actuated"] is False
    m, d, inertia = _arm_constants(report)
    # Released horizontal: amplitude 90 deg about the bottom position.
    expected = 4 * math.sqrt(inertia / (m * 9.81 * d)) * _complete_elliptic_k(math.sin(math.pi / 4))
    period, amplitude = _period(Path(report.assemblies[0]["mjcf"]), 3.0)
    assert period == pytest.approx(expected, rel=5e-3)
    assert amplitude == pytest.approx(math.pi, rel=1e-2)  # swings to the other horizontal


def test_servo_holds_against_gravity_with_the_analytic_sag(tmp_path: Path) -> None:
    report = pendulum(tmp_path, pivot="output", kp=0.5, kv=0.01)
    assert report.ok, report.render()
    m, d, _ = _arm_constants(report)
    (q,) = report.assemblies[0]["checks"]["dynamics"]["final_coordinate"].values()
    # Static balance kp q = m g d cos q (sign set by the joint direction).
    sag = abs(q)
    assert 0.5 * sag == pytest.approx(m * 9.81 * d * math.cos(sag), rel=1e-3)


def test_reversed_joint_keeps_the_ir_coordinate(tmp_path: Path) -> None:
    report = pendulum(tmp_path, joint="a.hub, b.pivot", steps=10)
    assert report.ok, report.render()
    # The moving body is the IR parent here: MuJoCo must still agree at every limit.
    poses = report.assemblies[0]["checks"]["poses"]
    assert [p["pose"] for p in poses][1:] == [{"pivot": "-200 deg"}, {"pivot": "200 deg"}]
    assert all(p["max_error"] < 1e-9 for p in poses)


def _sim_source(source: str, tmp_path: Path) -> SimResult:
    result = check_source(source, "t.ptah")
    assert result.ok, result.render()
    return simulate(result, tmp_path)


HINGE = (EXAMPLES / "hinge.ptah").read_text()


def test_missing_material_is_an_error(tmp_path: Path) -> None:
    report = _sim_source(HINGE.replace("    material = PLA\n", "", 1), tmp_path)
    assert [d.code for d in report.diagnostics] == ["E_SIM_NO_MATERIAL"]
    assert report.diagnostics[0].span is not None
    assert report.assemblies == ()


def test_non_positive_mass_is_an_error(tmp_path: Path) -> None:
    source = HINGE.replace(
        "part arm {\n    material = PLA", "part arm {\n    material = lumped(0g)"
    )
    report = _sim_source(source, tmp_path)
    assert [d.code for d in report.diagnostics] == ["E_SIM_NO_MASS"]


EXTRA = """
component nut {{
    material = {material}
    interface seat = mount()
}}
"""


def _with_nut(material: str) -> str:
    nut = EXTRA.format(material=material)
    source = HINGE.replace("assembly hinge {", nut + "\nassembly hinge {")
    extra = "    instance n = nut\n    joint nut_on_arm = fixed(a.tip, n.seat)\n"
    return source.replace("    joint pivot", extra + "    joint pivot")


def test_component_without_envelope_is_a_point_mass(tmp_path: Path) -> None:
    report = _sim_source(_with_nut("lumped(2g)"), tmp_path)
    assert report.ok, report.render()
    assert [d.code for d in report.diagnostics] == ["W_SIM_POINT_MASS"]
    mass = report.assemblies[0]["checks"]["mass"]
    assert mass["computed_kg"] == pytest.approx(0.0268, rel=1e-9)
    assert mass["mujoco_kg"] == pytest.approx(0.0268, rel=1e-9)


def test_density_without_geometry_is_an_error(tmp_path: Path) -> None:
    report = _sim_source(_with_nut("PLA"), tmp_path)
    assert [d.code for d in report.diagnostics] == ["E_SIM_NO_GEOMETRY"]


def test_closed_loops_are_reported_not_dropped(tmp_path: Path) -> None:
    source = (
        HINGE.replace(
            "    interface pivot = output(origin = (0mm, 0mm, base_height / 2))",
            "    interface pivot = output(origin = (0mm, 0mm, base_height / 2))\n"
            "    interface pivot2 = output(origin = (0mm, 0mm, base_height / 2))",
        )
        .replace(
            "    interface hub = bore(axis = (0, 0, -1))",
            "    interface hub = bore(axis = (0, 0, -1))\n"
            "    interface hub2 = bore(axis = (0, 0, -1))",
        )
        .replace(
            "    joint pivot =",
            "    joint again = revolute(b.pivot2, a.hub2, (-90deg, 90deg))\n    joint pivot =",
        )
    )
    report = _sim_source(source, tmp_path)
    assert "E_SIM_LOOP" in [d.code for d in report.diagnostics]
    assert report.assemblies == ()


def test_unknown_or_missing_assembly(tmp_path: Path) -> None:
    report = simulate(check_file(EXAMPLES / "hinge.ptah"), tmp_path, assembly="nope")
    assert [d.code for d in report.diagnostics] == ["E_UNKNOWN_ASSEMBLY"]
    report = simulate(check_file(EXAMPLES / "plate.ptah"), tmp_path)
    assert "nothing to simulate" in report.diagnostics[0].message
    bad = simulate(check_file(EXAMPLES / "invalid_units.ptah"), tmp_path)
    assert not bad.ok
    assert bad.report()["assemblies"] == []


@pytest.mark.parametrize(
    ("axis", "angle"),
    [((0, 0, 1), 0.0), ((1, 0, 0), math.pi), ((0, 1, 0), math.pi), ((0, 0, 1), math.pi),
     ((1, 2, 3), 2.5), ((-1, 0.5, 0.2), -1.0), ((0, 1, 1), 3.0)],
)  # fmt: skip
def test_quaternion_round_trips(axis: tuple[float, float, float], angle: float) -> None:
    r = Transform.rotate(axis, angle).rotation
    w, x, y, z = quaternion(r)
    assert w >= 0
    assert math.isclose(w * w + x * x + y * y + z * z, 1, rel_tol=1e-12)
    out = np.zeros(9)
    mujoco.mju_quat2Mat(out, np.array([w, x, y, z]))
    assert out.reshape(3, 3) == pytest.approx(np.array(r), abs=1e-12)
