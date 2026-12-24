"""What the copper of a routed board really carries: voltage lost, heating (ADR-033).

The copper KiCad filled is laid on a grid. For each net with a current, the voltage of
every pixel solves the equation of a thin conducting sheet: the current that enters a
pixel leaves it. The currents come in and out through the pads, as the simulation of the
circuit says; vias and plated holes join the layers. From there:

* the voltage lost between the pads of a net;
* the heat given by each pixel, and by the parts;
* the temperature of the board, a thin plate cooled by the air on both sides.

The plate is one temperature through its thickness, its copper spreads the heat, and the
air takes ``air`` watts per square metre and kelvin on each side: a usual estimate, not a
measurement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import numpy.typing as npt
import pyamg
from scipy import sparse
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import spsolve

from ptahcad.electronics.job import Job
from ptahcad.electronics.pour import pad_currents
from ptahcad.electronics.raster import Field, Grid, Mask, grid_for
from ptahcad.electronics.rules import HOTTER, SIGMA, Fab

K_COPPER = 0.39  # W/(mm K)
K_FR4 = 3.0e-4
PITCH = 0.2  # mm
THERMAL_PITCH = 0.5
SMALL = 0.05  # A, under which a net is not looked at
DIRECT = 20_000  # unknowns, above which multigrid is faster


@dataclass(frozen=True, slots=True)
class NetLoss:
    net: str
    amps: float  # that go through the net
    volts: float  # greatest voltage between two of its pads, V
    watts: float
    density: float  # A/mm, the most crowded track or area, away from the pads
    at: tuple[float, float]  # where


@dataclass(slots=True)
class CopperReport:
    nets: list[NetLoss] = field(default_factory=list)
    islands: list[str] = field(default_factory=list)  # pads that no copper joins to their net
    hottest: float = 0.0  # °C, of the board
    hottest_at: tuple[float, float] = (0.0, 0.0)
    parts: dict[str, float] = field(default_factory=dict)  # part -> °C of the board under it
    temperature: Field | None = None
    grid: Grid | None = None


def _sheets(copper: dict[str, Any], net: str, grid: Grid) -> dict[str, Field]:
    """How much of each pixel is copper of the net, per layer, from 0 to 1."""
    shift, half = grid.pitch / 4, grid.pitch / 2
    size = (grid.shape[0] * 2, grid.shape[1] * 2)
    fine = Grid(grid.x0 - shift, grid.y0 - shift, half, size)
    masks: dict[str, Mask] = {k: fine.empty() for k in copper["layers"]}
    for a in copper["areas"]:
        if a["net"] == net:
            fine.shapes(masks[a["layer"]], a["shape"])
    for t in copper["tracks"]:
        if t["net"] == net:
            fine.track(masks[t["layer"]], t["a"], t["b"], t["width"])
    for p in copper["pads"]:
        if p["net"] == net:
            for k in p["layers"]:
                fine.shapes(masks[k], p["shape"])
    for v in copper["vias"]:
        if v["net"] == net:
            for mask in masks.values():
                fine.disc(mask, v["x"], v["y"], v["diameter"] / 2)
    out: dict[str, Field] = {}
    for k, m in masks.items():
        if m.any():
            blocks = m.reshape(grid.shape[0], 2, grid.shape[1], 2)
            out[k] = blocks.mean(axis=(1, 3))
    return out


def _solve(matrix: Any, right: Field) -> Field:
    """A sparse symmetric system: directly when it is small, else by multigrid."""
    if matrix.shape[0] < DIRECT:
        return np.asarray(spsolve(matrix.tocsc(), right), dtype=float)
    ladder = pyamg.smoothed_aggregation_solver(matrix.tocsr(), max_coarse=500)
    return np.asarray(ladder.solve(right, tol=1e-8, accel="cg", maxiter=200), dtype=float)


class _Net:
    """The conducting sheets of one net, as a sparse linear system."""

    def __init__(
        self, copper: dict[str, Any], net: str, grid: Grid, fab: Fab, thick: float
    ) -> None:
        self.grid = grid
        self.net = net
        self.sheets = _sheets(copper, net, grid)
        self.order = [k for k in copper["layers"] if k in self.sheets]
        size = grid.shape[0] * grid.shape[1]
        self.number = np.full((len(self.order), *grid.shape), -1, dtype=np.int64)
        count = 0
        for n, k in enumerate(self.order):
            on = self.sheets[k] > 0.2
            self.number[n][on] = np.arange(count, count + int(on.sum()))
            count += int(on.sum())
        self.count = count
        self.size = size
        self.heights = {k: i for i, k in enumerate(copper["layers"])}
        self.step = thick / max(len(copper["layers"]) - 1, 1)
        self.fab = fab
        outer = {copper["layers"][0], copper["layers"][-1]}
        self.g = {k: SIGMA / HOTTER * (fab.outer if k in outer else fab.inner) for k in self.order}
        self.rows: list[npt.NDArray[np.int64]] = []
        self.columns: list[npt.NDArray[np.int64]] = []
        self.values: list[Field] = []
        self._in_sheets()
        for v in copper["vias"]:
            if v["net"] == net:
                self._barrel(v["x"], v["y"], v["drill"])
        for p in copper["pads"]:
            if p["net"] == net and p["hole"][0] > 0 and p["plated"]:
                self._barrel(p["x"], p["y"], min(p["hole"]))

    def _link(self, a: npt.NDArray[np.int64], b: npt.NDArray[np.int64], g: Field) -> None:
        self.rows += [a, b, a, b]
        self.columns += [b, a, a, b]
        self.values += [-g, -g, g, g]

    def _in_sheets(self) -> None:
        for n, k in enumerate(self.order):
            number, share = self.number[n], self.sheets[k]
            for one, two, s, t in (
                (number[:, :-1], number[:, 1:], share[:, :-1], share[:, 1:]),
                (number[:-1], number[1:], share[:-1], share[1:]),
            ):
                on = (one >= 0) & (two >= 0)
                self._link(one[on], two[on], self.g[k] * np.minimum(s[on], t[on]))

    def _barrel(self, x: float, y: float, drill: float) -> None:
        """A plated hole: its wall joins the sheets it goes through."""
        i, j = self.grid.index(x, y)
        area = np.pi * (drill + self.fab.wall) * self.fab.wall
        last: tuple[int, int] | None = None
        for n, k in enumerate(self.order):
            cell = self._near(n, i, j)
            if cell is None:
                continue
            if last is not None:
                length = self.step * (self.heights[k] - last[1])
                g = np.array([SIGMA / HOTTER * area / length])
                self._link(np.array([last[0]]), np.array([cell]), g)
            last = (cell, self.heights[k])

    def _near(self, n: int, i: int, j: int) -> int | None:
        """The copper pixel of a sheet nearest to a hole, within two pixels."""
        window = self.number[n][max(i - 2, 0) : i + 3, max(j - 2, 0) : j + 3]
        rows, columns = np.nonzero(window >= 0)
        if len(rows) == 0:
            return None
        far = (rows + max(i - 2, 0) - i) ** 2 + (columns + max(j - 2, 0) - j) ** 2
        k = int(np.argmin(far))
        return int(window[rows[k], columns[k]])

    def cells(self, pad: dict[str, Any]) -> npt.NDArray[np.int64]:
        """The pixels under a pad."""
        mask = self.grid.empty()
        self.grid.shapes(mask, pad["shape"])
        if not mask.any():
            i, j = self.grid.index(pad["x"], pad["y"])
            mask[i, j] = True
        found = [self.number[n][mask] for n, k in enumerate(self.order) if k in pad["layers"]]
        cells = np.concatenate(found) if found else np.zeros(0, dtype=np.int64)
        return cells[cells >= 0]

    def matrix(self) -> Any:
        """The conductances between the pixels."""
        rows, columns = np.concatenate(self.rows), np.concatenate(self.columns)
        return sparse.csr_matrix(
            (np.concatenate(self.values), (rows, columns)), shape=(self.count, self.count)
        )

    def solve(self, matrix: Any, sources: Field) -> Field:
        """Voltage of each pixel for a current (A) drawn from some of them."""
        # Each piece of copper floats: tie it by a conductance too small to matter.
        return _solve(matrix + sparse.identity(self.count, format="csr") * 1e-6, -sources)


def _loss(
    net: _Net, copper: dict[str, Any], amps: dict[tuple[str, str], float], through: float
) -> tuple[NetLoss, dict[str, Field], list[str]]:
    """The voltage lost in a net, its heat pixel by pixel, and the pads cut from the others."""
    matrix = net.matrix()
    drawn = _drawn(net, matrix, copper, amps)
    volts = net.solve(matrix, drawn.sources)
    levels = [float(volts[c].mean()) for c in drawn.ends]
    heat, worst, at = _flow(net, volts, drawn.under)
    watts = float(sum(h.sum() for h in heat.values()))
    spread = max(levels) - min(levels) if levels else 0.0
    return NetLoss(net.net, through, spread, watts, worst, at), heat, drawn.cut


@dataclass(frozen=True, slots=True)
class _Drawn:
    sources: Field  # A drawn from each pixel
    under: npt.NDArray[np.bool_]  # pixels under a pad
    ends: list[npt.NDArray[np.int64]]  # pixels of each pad that takes or gives a current
    cut: list[str]  # such pads that no copper joins to the others


def _drawn(
    net: _Net, matrix: Any, copper: dict[str, Any], amps: dict[tuple[str, str], float]
) -> _Drawn:
    """What the pads take from the copper: from its main piece, the one with most current."""
    sources = np.zeros(net.count)
    under = np.zeros(net.count, dtype=bool)
    ends: list[npt.NDArray[np.int64]] = []
    names: list[str] = []
    _, piece = connected_components(matrix, directed=False)
    given: dict[int, float] = {}  # piece of copper -> A that its pads take or give
    for p in copper["pads"]:
        if p["net"] != net.net:
            continue
        cells = net.cells(p)
        under[cells] = True
        current = amps.get((p["ref"], p["number"]), 0.0)
        if len(cells) and abs(current) > 1e-6:
            sources[cells] += current / len(cells)
            ends.append(cells)
            names.append(f"{p['ref']}.{p['number']}")
            k = int(piece[cells[0]])
            given[k] = given.get(k, 0.0) + abs(current)
    main = max(given, key=lambda k: given[k], default=0)
    cut = [n for n, c in zip(names, ends, strict=True) if piece[c[0]] != main]
    ends = [c for c in ends if piece[c[0]] == main]
    sources[piece != main] = 0.0
    sources[piece == main] -= sources.sum() / max(int((piece == main).sum()), 1)
    return _Drawn(sources, under, ends, cut)


def _flow(
    net: _Net, volts: Field, under: npt.NDArray[np.bool_]
) -> tuple[dict[str, Field], float, tuple[float, float]]:
    """From the voltages: the heat of each layer, W a pixel, and the most crowded copper
    away from the pads, A/mm, with its place."""
    heat = {k: np.zeros(net.grid.shape) for k in net.order}
    worst, at = 0.0, (0.0, 0.0)
    for n, k in enumerate(net.order):
        number, share, g = net.number[n], net.sheets[k], net.g[k]
        crowd = np.zeros(net.grid.shape)
        for axis in (0, 1):
            one = number[:, :-1] if axis else number[:-1]
            two = number[:, 1:] if axis else number[1:]
            here, there = (share[:, :-1], share[:, 1:]) if axis else (share[:-1], share[1:])
            s = np.minimum(here, there)
            on = (one >= 0) & (two >= 0)
            flow = np.zeros(one.shape)
            flow[on] = g * s[on] * (volts[one[on]] - volts[two[on]])
            lost = np.zeros(one.shape)
            lost[on] = flow[on] ** 2 / (g * np.maximum(s[on], 1e-3))
            density = np.zeros(one.shape)
            density[on] = np.abs(flow[on]) / (net.grid.pitch * np.maximum(s[on], 0.25))
            if axis:
                heat[k][:, :-1] += lost / 2
                heat[k][:, 1:] += lost / 2
                crowd[:, :-1] = np.hypot(crowd[:, :-1], density)
            else:
                heat[k][:-1] += lost / 2
                heat[k][1:] += lost / 2
                crowd[:-1] = np.hypot(crowd[:-1], density)
        free = (number >= 0) & ~under[np.maximum(number, 0)]
        crowd[~free] = 0.0
        # Inner copper is thinner: compare the layers for the same thickness of copper.
        crowd *= net.fab.outer / (g * HOTTER / SIGMA)
        i, j = np.unravel_index(int(np.argmax(crowd)), crowd.shape)
        if crowd[i, j] > worst:
            worst, at = float(crowd[i, j]), net.grid.at(float(i), float(j))
    return heat, worst, at


def examine(job: Job, copper: dict[str, Any]) -> CopperReport:
    """The losses of every net with a current, then the temperature of the board."""
    grid = grid_for(copper["edge"], PITCH)
    amps = pad_currents(job)
    out = CopperReport()
    heat = np.zeros(grid.shape)
    for name, through in sorted(job.demand.nets.items(), key=lambda i: -i[1]):
        if through < SMALL:
            continue
        net = _Net(copper, name, grid, job.fab, job.model.thickness)
        if net.count == 0:
            continue
        loss, lost, cut = _loss(net, copper, amps, through)
        out.nets.append(loss)
        out.islands += cut
        # The heat is that of the lasting current, which takes the same way.
        share = (job.lasting.nets.get(name, 0.0) / through) ** 2
        for h in lost.values():
            heat += share * h
    _warm(out, job, copper, heat, grid)
    return out


def _warm(out: CopperReport, job: Job, copper: dict[str, Any], heat: Field, fine: Grid) -> None:
    """The temperature of the board: conduction along the plate, air on both sides."""
    fab, review = job.fab, job.review
    grid = grid_for(copper["edge"], THERMAL_PITCH)
    n = grid.shape[0] * grid.shape[1]
    board = grid.empty()
    for s in copper["edge"]:
        grid.polygon(board, s["outline"])
    sheet = np.full(grid.shape, K_FR4 * job.model.thickness)
    for k in copper["layers"]:
        thick = fab.outer if k in (copper["layers"][0], copper["layers"][-1]) else fab.inner
        mask = grid.empty()
        for a in copper["areas"]:
            if a["layer"] == k:
                grid.shapes(mask, a["shape"])
        for p in copper["pads"]:
            if k in p["layers"]:
                grid.shapes(mask, p["shape"])
        sheet[mask] += K_COPPER * thick
    power = np.zeros(grid.shape)
    rows, columns = np.nonzero(heat)
    ratio = fine.pitch / grid.pitch
    i = np.clip(np.round(rows * ratio).astype(int), 0, grid.shape[0] - 1)
    j = np.clip(np.round(columns * ratio).astype(int), 0, grid.shape[1] - 1)
    np.add.at(power, (i, j), heat[rows, columns])
    under: dict[str, Mask] = {}
    for p in copper["pads"]:
        if p["ref"]:
            grid.shapes(under.setdefault(p["ref"], grid.empty()), p["shape"])
    raised = {c.ref for c in job.model.chips if any(f.kind == "raised" for f in c.facts)}
    for ref, watts in job.lasting.watts.items():
        if watts <= 0 or ref not in under or ref in raised:
            continue
        rows, columns = np.nonzero(under[ref])
        if len(rows) == 0:
            continue
        power[rows.min() : rows.max() + 1, columns.min() : columns.max() + 1] += watts / (
            (rows.max() - rows.min() + 1) * (columns.max() - columns.min() + 1)
        )
    number = np.arange(n).reshape(grid.shape)
    r, c, v = [], [], []
    for one, two, a, b, o in (
        (number[:, :-1], number[:, 1:], sheet[:, :-1], sheet[:, 1:], board[:, :-1] & board[:, 1:]),
        (number[:-1], number[1:], sheet[:-1], sheet[1:], board[:-1] & board[1:]),
    ):
        g = 2 * a * b / (a + b)
        r += [one[o], two[o], one[o], two[o]]
        c += [two[o], one[o], one[o], two[o]]
        v += [-g[o], -g[o], g[o], g[o]]
    air = 2 * review.air * 1e-6 * grid.pitch**2  # W/K, both sides
    matrix = sparse.csr_matrix(
        (np.concatenate(v), (np.concatenate(r), np.concatenate(c))), shape=(n, n)
    ) + sparse.diags(np.where(board.ravel(), air, 1.0))
    rise = _solve(matrix, (power * board).ravel()).reshape(grid.shape)
    out.temperature = review.ambient + rise
    out.grid = grid
    i0, j0 = np.unravel_index(int(np.argmax(rise)), rise.shape)
    out.hottest = float(review.ambient + rise[i0, j0])
    out.hottest_at = grid.at(float(i0), float(j0))
    for ref, mask in under.items():
        if mask.any():
            out.parts[ref] = float(review.ambient + rise[mask].max())
