"""A small circuit simulator: modified nodal analysis, Newton iterations (ADR-025).

Unknowns: the voltage of each node but the ground, then one branch current for
each voltage source, inductor and regulator. Each element adds its currents to
the residual ``f(x)`` (sum of currents leaving each node, and the branch
equations); Newton solves ``f(x) = 0`` with a Jacobian computed element by
element, by finite differences for the non-linear ones.

* DC operating point: capacitors open, inductors shorted, sources at t = 0,
  continued from a ramp of the sources (source stepping) when Newton alone
  fails, then from soft switches made sharp little by little, then from the
  circuit switched on with a capacitor on every node (pseudo-transient).
* Transient: backward Euler at a fixed step, from the operating point.

Behavioural elements are smooth on purpose, so that Newton converges:
switches change their conductance through a narrow sigmoid, the regulator
holds ``min(v, vin - dropout)`` through a soft minimum, the charger tapers its
current near its voltage, the limiter saturates its own as a hyperbolic tangent.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps

import numpy as np
import numpy.typing as npt
from threadpoolctl import threadpool_limits

from ptahcad.pcb.electric import Circuit, Element

Vector = npt.NDArray[np.float64]

VT = 0.0258642  # thermal voltage at 27 °C (300.15 K), as SPICE, V
GMIN = 1e-12  # conductance from every node to ground, S
SMOOTH = 0.02  # width of the soft switches and minimums, V
R_OFF = 1e9  # open switch, ohm
STRAIGHT = frozenset({"R", "C", "L", "V", "I", "G"})  # elements whose current is linear
R_OUT = 0.05  # output resistance of a regulator that does not tell its own, ohm
MAX_NEWTON = 200
SETTLING = 100  # steps in time, at most, towards the operating point
SOFTER = (1000.0, 300.0, 100.0, 40.0, 10.0, 3.0, 1.0)  # widths of the switches, if Newton fails
POWERED = 1.0  # a chip draws its quiescent current above this supply voltage, V
TOLERANCE = 1e-9  # residual, A or V


def _alone[**P, R](solve: Callable[P, R]) -> Callable[P, R]:
    """Solves with one thread. The matrices are small and solved thousands of times: more
    threads only wait for one another, three seconds become minutes on a busy computer."""

    @wraps(solve)
    def solved(*args: P.args, **kwargs: P.kwargs) -> R:
        with threadpool_limits(1):
            return solve(*args, **kwargs)

    return solved


class CircuitError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Solution:
    nodes: tuple[str, ...]  # without the ground
    voltages: dict[str, float]  # node -> V, ground included
    currents: dict[str, float]  # element name -> A, from its first node to its second
    powers: dict[str, float]  # element name -> W absorbed (negative: delivered)


@dataclass(frozen=True, slots=True)
class Transient:
    times: tuple[float, ...]
    voltages: dict[str, tuple[float, ...]]  # node -> V over time
    currents: dict[str, tuple[float, ...]]  # element -> A over time


def _sigmoid(x: float, wider: float = 1.0) -> float:
    return 0.5 * (1.0 + math.tanh(x / (SMOOTH * wider)))


def _softmin(a: float, b: float) -> float:
    return 0.5 * (a + b - math.sqrt((a - b) ** 2 + SMOOTH**2))


def _source(e: Element, t: float) -> float:
    """The voltage of a source at time t: constant, square wave or step."""
    v = e.values
    shape = int(v[4]) if len(v) > 4 else 0
    if shape == 1:  # pulse: low, high, period, duty
        period, duty = v[2], v[3]
        return v[1] if (t % period) >= period * (1 - duty) else v[0]
    if shape == 2:  # step: low, high, at
        return v[1] if t >= v[2] else v[0]
    return v[0]


def _taken(e: Element, through: float, vin: float, vout: float) -> float:
    """The current that a regulator takes to give another one: the same when it is linear; for
    a converter, the power that it gives and loses, over the voltage."""
    if e.kind != "LDO" or len(e.values) < 4 or e.values[3] <= 0:
        return through
    lost = e.values[5] * through**2 if len(e.values) > 5 else 0.0
    return (through * vout / e.values[3] + lost) / max(vin, POWERED)


def softness(values: tuple[float, ...]) -> float:
    """What the output of a regulator loses, in volts for each ampere it gives."""
    return values[4] if len(values) > 4 else R_OUT


class _System:
    """The unknowns of a circuit and its residual."""

    def __init__(self, circuit: Circuit) -> None:
        if circuit.ground is None:
            raise CircuitError(
                "E_CIRCUIT_NO_GROUND",
                f"circuit '{circuit.name}' has no ground: name a net GND",
            )
        self.circuit = circuit
        self.ground = circuit.ground
        self.nodes = tuple(n for n in circuit.nodes if n != self.ground)
        self.index = {n: i for i, n in enumerate(self.nodes)}
        self.names = _unique(circuit.elements)
        self.branches: dict[int, int] = {}  # element number -> unknown
        k = len(self.nodes)
        for i, e in enumerate(circuit.elements):
            if e.kind in {"V", "L", "LDO"}:
                self.branches[i] = k
                k += 1
        self.size = k
        self.straight = [i for i, e in enumerate(circuit.elements) if e.kind in STRAIGHT]
        self.bent = [i for i, e in enumerate(circuit.elements) if e.kind not in STRAIGHT]
        self._matrices: dict[float, Vector] = {}
        self._given_for: tuple[float, int, float, float] | None = None
        self._sources: Vector = np.zeros(k)
        self.wider = 1.0  # width of the switches, over their true one
        self.leak = GMIN  # conductance from every node to its ``anchor``, the ground at first
        self.anchor = np.zeros(len(self.nodes))
        self.diode_is = {
            i: e.values[1] / math.expm1(e.values[0] / (e.values[2] * VT))
            for i, e in enumerate(circuit.elements)
            if e.kind == "D"
        }

    def v(self, x: Vector, node: str) -> float:
        i = self.index.get(node)
        return 0.0 if i is None else float(x[i])

    def add(self, f: Vector, node: str, current: float) -> None:
        i = self.index.get(node)
        if i is not None:
            f[i] += current

    # The current through each element, from its first node to its second.
    def current(self, i: int, e: Element, x: Vector, memory: dict[int, float], dt: float) -> float:
        a, b = e.nodes[0], e.nodes[1]
        vab = self.v(x, a) - self.v(x, b)
        match e.kind:
            case "R":
                return vab / e.values[0]
            case "C":
                if dt <= 0:
                    return 0.0
                return e.values[0] * (vab - memory.get(i, 0.0)) / dt
            case "I":
                return e.values[0]
            case "G":  # as much current as another pair of nodes has voltage
                return e.values[0] * (self.v(x, e.nodes[2]) - self.v(x, e.nodes[3]))
            case "D":
                arg = min(vab / (e.values[2] * VT), 80.0)
                return self.diode_is[i] * math.expm1(arg)
            case "SW":
                ctrl = self.v(x, e.nodes[2]) - self.v(x, e.nodes[3])
                closed = _sigmoid(ctrl - e.values[0], self.wider)
                if e.values[2] > 0.5:
                    closed = 1.0 - closed
                g = closed / e.values[1] + (1 - closed) / R_OFF
                return g * vab
            case "LIM":  # a closed switch that saturates at a current
                ctrl = self.v(x, e.nodes[2]) - self.v(x, e.nodes[3])
                closed = _sigmoid(ctrl - e.values[0], self.wider)
                on, most = e.values[1], e.values[2]
                return closed * most * math.tanh(vab / (on * most)) + vab / R_OFF
            case "CHG":  # from vin into bat
                vin, bat = self.v(x, a), self.v(x, b)
                on = _sigmoid(vin - bat - 0.1)
                taper = _sigmoid((e.values[1] - bat) * 5)  # 0 at the end of charge
                return e.values[0] * on * taper
            case _:
                return float(x[self.branches[i]])

    def unknowns(self, i: int, e: Element) -> list[int]:
        """The unknowns an element depends on: its nodes, and its branch current."""
        found = [self.index[n] for n in e.nodes if n in self.index]
        if i in self.branches:
            found.append(self.branches[i])
        return list(dict.fromkeys(found))

    def stamp(  # noqa: PLR0917 - the state of one Newton step
        self,
        i: int,
        e: Element,
        x: Vector,
        t: float,
        memory: dict[int, float],
        dt: float,
        scale: float,
    ) -> list[tuple[int, float]]:
        """The element's terms of the residual: (unknown, value) pairs."""
        out: list[tuple[int, float]] = []

        def add(node: str, current: float) -> None:
            j = self.index.get(node)
            if j is not None:
                out.append((j, current))

        a, b = e.nodes[0], e.nodes[1]
        match e.kind:
            case "V" | "L":
                k = self.branches[i]
                add(a, float(x[k]))
                add(b, -float(x[k]))
                vab = self.v(x, a) - self.v(x, b)
                if e.kind == "V":
                    out.append((k, vab - scale * _source(e, t)))
                elif dt <= 0:
                    out.append((k, vab))  # an inductor is a short at DC
                else:
                    out.append((k, vab - e.values[0] * (float(x[k]) - memory.get(i, 0.0)) / dt))
            case "LDO":  # nodes vin, vout, gnd; values v, dropout, iq, efficiency, softness, on
                k = self.branches[i]
                gnd = e.nodes[2]
                vin = self.v(x, a) - self.v(x, gnd)
                target = _softmin(scale * e.values[0], max(vin - e.values[1], 0.0))
                through = float(x[k])
                iq = e.values[2] * _sigmoid(vin - POWERED)
                taken = _taken(e, through, vin, self.v(x, b) - self.v(x, gnd))
                add(a, taken + iq)
                add(b, -through)
                add(gnd, through - taken - iq)
                out.append(
                    (k, self.v(x, b) - self.v(x, gnd) - target + softness(e.values) * through)
                )
            case "CHG":
                charge = self.current(i, e, x, memory, dt)
                iq = e.values[2] * _sigmoid(self.v(x, a) - self.v(x, e.nodes[2]) - POWERED)
                add(a, charge + iq)
                add(b, -charge)
                add(e.nodes[2], -iq)
            case "I":
                add(a, scale * e.values[0])
                add(b, -scale * e.values[0])
            case _:
                c = self.current(i, e, x, memory, dt)
                add(a, c)
                add(b, -c)
        return out

    def system(
        self, x: Vector, t: float, memory: dict[int, float], dt: float, scale: float
    ) -> tuple[Vector, Vector]:
        """The residual and its Jacobian. The straight elements are one matrix, the same for
        a whole run; the bent ones are done one by one (local finite differences)."""
        n = len(self.nodes)
        matrix = self._straight(dt)
        f = matrix @ x + self._given(t, memory, dt, scale)
        jac = matrix.copy()
        f[:n] += self.leak * (x[:n] - self.anchor)
        jac[np.arange(n), np.arange(n)] += self.leak
        h = 1e-7
        for i in self.bent:
            e = self.circuit.elements[i]
            base = self.stamp(i, e, x, t, memory, dt, scale)
            for j, value in base:
                f[j] += value
            for u in self.unknowns(i, e):
                xp = x.copy()
                xp[u] += h
                for j, value in self.stamp(i, e, xp, t, memory, dt, scale):
                    jac[j, u] += value / h
                for j, value in base:
                    jac[j, u] -= value / h
        return f, jac

    def _straight(self, dt: float) -> Vector:
        """The matrix of the resistors, capacitors, inductors and sources for a time step."""
        if dt not in self._matrices:
            matrix = np.zeros((self.size, self.size))
            zero = np.zeros(self.size)
            for i in self.straight:
                e = self.circuit.elements[i]
                base = self.stamp(i, e, zero, 0.0, {}, dt, 0.0)
                for u in self.unknowns(i, e):
                    one = zero.copy()
                    one[u] = 1.0
                    for j, value in self.stamp(i, e, one, 0.0, {}, dt, 0.0):
                        matrix[j, u] += value
                    for j, value in base:
                        matrix[j, u] -= value
            self._matrices[dt] = matrix
        return self._matrices[dt]

    def _given(self, t: float, memory: dict[int, float], dt: float, scale: float) -> Vector:
        """What the straight elements add whatever the voltages: sources, stored charges."""
        key = (t, id(memory), dt, scale)
        if key != self._given_for:
            out = np.zeros(self.size)
            zero = np.zeros(self.size)
            for i in self.straight:
                for j, value in self.stamp(i, self.circuit.elements[i], zero, t, memory, dt, scale):
                    out[j] += value
            self._given_for, self._sources = key, out
        return self._sources

    def newton(
        self,
        x0: Vector,
        t: float,
        memory: dict[int, float],
        dt: float,
        scale: float = 1.0,
    ) -> Vector:
        x = x0.copy()
        for _ in range(MAX_NEWTON):
            f, jac = self.system(x, t, memory, dt, scale)
            if float(np.max(np.abs(f), initial=0.0)) < TOLERANCE:
                return x
            try:
                dx = np.linalg.solve(jac, -f)
            except np.linalg.LinAlgError:
                raise CircuitError(
                    "E_CIRCUIT_SINGULAR",
                    f"circuit '{self.circuit.name}': singular equations "
                    "(a floating node, or a loop of voltage sources)",
                ) from None
            # Limit the voltage steps, as SPICE does for junctions.
            step = float(np.max(np.abs(dx[: len(self.nodes)]), initial=0.0))
            if step > 0.5:
                dx *= 0.5 / step
            x += dx
        raise CircuitError(
            "E_CIRCUIT_NO_CONVERGENCE",
            f"circuit '{self.circuit.name}': Newton did not converge at t = {t:g} s",
        )

    def solve(self, x0: Vector, t: float, memory: dict[int, float], dt: float) -> Vector:
        """The state at a moment, from a near one, by the first of the ways that finds it."""
        failed: CircuitError | None = None
        for way in (self.newton, self.sharpened, self.settled):
            try:
                return way(x0, t, memory, dt)
            except CircuitError as exc:
                if exc.code != "E_CIRCUIT_NO_CONVERGENCE":
                    raise
                failed = failed or exc
        assert failed is not None
        raise failed

    def sharpened(self, x0: Vector, t: float, memory: dict[int, float], dt: float) -> Vector:
        """From switches that open and close softly, made sharp."""
        x = x0
        try:
            for self.wider in SOFTER:
                x = self.newton(x, t, memory, dt)
        finally:
            self.wider = 1.0
        return x

    def settled(self, x0: Vector, t: float, memory: dict[int, float], dt: float) -> Vector:
        """The state a circuit settles in after it is switched on. A capacitor on every node
        slows it down: while a step is easy, the next one is longer, until the capacitors no
        longer count. What Newton cannot find at once, it finds on the way."""
        x = x0
        n = len(self.nodes)
        slow = 1.0  # S, a capacitor over a step in time
        try:
            for _ in range(SETTLING):
                self.leak, self.anchor = slow, x[:n].copy()
                try:
                    x = self.newton(x, t, memory, dt)
                    slow /= 3
                except CircuitError as exc:
                    if exc.code != "E_CIRCUIT_NO_CONVERGENCE":
                        raise
                    slow *= 5
                if slow < GMIN:
                    break
        finally:
            self.leak, self.anchor = GMIN, np.zeros(n)
        return self.newton(x, t, memory, dt)

    def memory_of(self, x: Vector) -> dict[int, float]:
        """What the next step needs: capacitor voltages and inductor currents."""
        memory: dict[int, float] = {}
        for i, e in enumerate(self.circuit.elements):
            if e.kind == "C":
                memory[i] = self.v(x, e.nodes[0]) - self.v(x, e.nodes[1])
            elif e.kind == "L":
                memory[i] = float(x[self.branches[i]])
        return memory

    def currents(self, x: Vector, memory: dict[int, float], dt: float) -> dict[str, float]:
        return {
            self.names[i]: self.current(i, e, x, memory, dt)
            for i, e in enumerate(self.circuit.elements)
        }


def _unique(elements: tuple[Element, ...]) -> tuple[str, ...]:
    """The name of each element, numbered when several share it: ``U1#1``, ``U1#2``."""
    total = Counter(e.name for e in elements)
    seen: Counter[str] = Counter()
    names: list[str] = []
    for e in elements:
        seen[e.name] += 1
        names.append(e.name if total[e.name] == 1 else f"{e.name}#{seen[e.name]}")
    return tuple(names)


@_alone
def operating_point(circuit: Circuit) -> Solution:
    """The DC operating point, sources at their value at t = 0."""
    system = _System(circuit)
    return _solution(system, _start(system), {}, 0.0)


def _start(system: _System) -> Vector:
    """The operating point, by the first of the four ways that finds it."""
    failed: CircuitError | None = None
    for way in (_at_once, _ramped, _sharpened, _settled):
        try:
            return way(system)
        except CircuitError as exc:
            if exc.code != "E_CIRCUIT_NO_CONVERGENCE":
                raise
            failed = failed or exc
    assert failed is not None
    raise failed


def _at_once(system: _System) -> Vector:
    return system.newton(np.zeros(system.size), 0.0, {}, 0.0)


def _ramped(system: _System) -> Vector:
    """Every source raised from 5 % to its value (source stepping)."""
    x = np.zeros(system.size)
    for scale in np.linspace(0.05, 1.0, 20):
        x = system.newton(x, 0.0, {}, 0.0, float(scale))
    return x


def _sharpened(system: _System) -> Vector:
    return system.sharpened(np.zeros(system.size), 0.0, {}, 0.0)


def _settled(system: _System) -> Vector:
    return system.settled(np.zeros(system.size), 0.0, {}, 0.0)


def _solution(system: _System, x: Vector, memory: dict[int, float], dt: float) -> Solution:
    voltages = {system.ground: 0.0, **{n: float(x[i]) for n, i in system.index.items()}}
    currents = system.currents(x, memory, dt)
    powers: dict[str, float] = {}
    for i, e in enumerate(system.circuit.elements):
        name = system.names[i]
        if e.kind in {"LDO", "CHG"}:
            vin, vout, gnd = (voltages[n] for n in e.nodes)
            through = currents[name]
            iq = e.values[2] * _sigmoid(vin - gnd - POWERED)
            taken = _taken(e, through, vin - gnd, vout - gnd)
            powers[name] = taken * (vin - gnd) - through * (vout - gnd) + iq * (vin - gnd)
        else:
            powers[name] = currents[name] * (voltages[e.nodes[0]] - voltages[e.nodes[1]])
    return Solution(system.nodes, voltages, currents, powers)


def flows(circuit: Circuit, solution: Solution) -> list[tuple[str, tuple[float, ...]]]:
    """For each element, its name and the current it draws from each of its nodes, A.

    The sum over the nodes of an element is zero; over the elements of a node, too."""
    out: list[tuple[str, tuple[float, ...]]] = []
    for name, e in zip(_unique(circuit.elements), circuit.elements, strict=True):
        through = solution.currents[name]
        if e.kind in {"LDO", "CHG"}:
            vin, vout, gnd = (solution.voltages[n] for n in e.nodes)
            quiet = e.values[2] * _sigmoid(vin - gnd - POWERED)
            taken = _taken(e, through, vin - gnd, vout - gnd)
            out.append((name, (taken + quiet, -through, through - taken - quiet)))
        else:  # the control nodes of a switch draw nothing
            out.append((name, (through, -through, *(0.0,) * (len(e.nodes) - 2))))
    return out


@_alone
def transient(circuit: Circuit, stop: float, step: float, max_points: int = 400) -> Transient:
    """Backward Euler from the operating point; at most ``max_points`` samples kept."""
    system = _System(circuit)
    x = _start(system)
    if not system.circuit.elements:
        return Transient((), {}, {})
    memory = system.memory_of(x)
    steps = max(1, round(stop / step))
    keep = max(1, steps // max_points)
    times: list[float] = [0.0]
    volts: dict[str, list[float]] = {n: [system.v(x, n)] for n in system.nodes}
    amps: dict[str, list[float]] = {k: [v] for k, v in system.currents(x, {}, 0.0).items()}
    for k in range(1, steps + 1):
        t = k * step
        x = system.solve(x, t, memory, step)
        currents = system.currents(x, memory, step)
        memory = system.memory_of(x)
        if k % keep == 0 or k == steps:
            times.append(t)
            for n in system.nodes:
                volts[n].append(system.v(x, n))
            for name, value in currents.items():
                amps[name].append(value)
    return Transient(
        tuple(times),
        {n: tuple(v) for n, v in volts.items()},
        {n: tuple(v) for n, v in amps.items()},
    )
