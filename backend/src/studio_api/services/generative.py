"""Generative-design runs in the background, polled by the browser.

A run takes tens of seconds, so ``start`` returns at once with a job id; the
browser polls ``status`` and sees each iteration's compliance, volume and a
quick surface of the current voxels ("simulate, trim, repeat"). The final
shape is smoothed, carries its stress map, and can be downloaded as STL.
"""

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from ptahcad import api
from ptahcad import diagnostics as diag
from ptahcad.topology import GenerateResult, Mesh, Step, preview_mesh, stl_bytes

_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="generate")
_KEEP_JOBS = 8


def _mesh_json(mesh: Mesh) -> dict[str, Any]:
    return {
        "positions": np.round(mesh.vertices, 3).ravel().tolist(),
        "indices": mesh.faces.ravel().astype(int).tolist(),
    }


@dataclass
class Job:
    id: str
    name: str
    source: str
    verify: bool = False
    state: str = "queued"  # queued, running, done, failed, cancelled
    history: list[dict[str, float]] = field(default_factory=list)
    regions: list[dict[str, Any]] = field(default_factory=list)
    preview: dict[str, Any] | None = None
    preview_iteration: int = 0
    result: GenerateResult | None = None
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    cancel: bool = False
    started: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            out: dict[str, Any] = {
                "id": self.id,
                "name": self.name,
                "state": self.state,
                "history": list(self.history),
                "regions": self.regions,
                "preview": self.preview,
                "preview_iteration": self.preview_iteration,
                "diagnostics": self.diagnostics,
                "elapsed": time.time() - self.started,
            }
            r = self.result
        if r is not None and r.mesh is not None:
            stress = r.stress if r.stress is not None else np.zeros(len(r.mesh.vertices))
            out["result"] = {
                "mesh": _mesh_json(r.mesh),
                "stress": np.round(stress, 4).tolist(),
                "stats": r.stats,
                "converged": r.converged,
            }
        return out


_JOBS: dict[str, Job] = {}
_LOCK = threading.Lock()


def _run(job: Job) -> None:
    job.state = "running"
    compiled = api.check_source(job.source)
    last_preview = [0.0]

    def progress(step: Step, solid: np.ndarray, result: GenerateResult) -> bool:
        with job.lock:
            if not job.regions:
                job.regions = _regions_json(result)
            job.history.append(
                {
                    "iteration": step.iteration,
                    "compliance_nmm": step.compliance,
                    "volume_fraction": step.volume,
                    "seconds": step.seconds,
                    "cg_iterations": step.cg_iterations,
                }
            )
        now = time.time()
        if now - last_preview[0] > 0.8 or step.iteration == 1:
            last_preview[0] = now
            h = float(result.stats["voxel_mm"])
            mesh = preview_mesh(solid, h, np.array(result.stats["origin_mm"]))
            with job.lock:
                job.preview = _mesh_json(mesh)
                job.preview_iteration = step.iteration
        return not job.cancel

    try:
        result = api.generate(compiled, job.name, progress=progress, verify=job.verify)
    except Exception as exc:  # report, never crash the worker
        with job.lock:
            job.state = "failed"
            job.diagnostics = [
                {"severity": "error", "code": "E_GENERATE_FAILED", "message": str(exc)}
            ]
        return
    with job.lock:
        job.result = result
        job.diagnostics = [d.to_json() for d in result.diagnostics]
        if not job.regions:
            job.regions = _regions_json(result)
        if result.cancelled:
            job.state = "cancelled"
        elif result.ok:
            job.state = "done"
        else:
            job.state = "failed"


def _regions_json(result: GenerateResult) -> list[dict[str, Any]]:
    return [
        {
            "role": r.role,
            "mesh": _mesh_json(r.mesh),
            "force": list(r.force) if r.force else None,
            "case": r.case,
        }
        for r in result.regions
    ]


def regions(source: str, name: str) -> dict[str, Any]:
    """The problem as set up (regions, grid), without optimising: shown before a run."""
    result = api.generate(api.check_source(source), name, dry_run=True)
    return {
        "name": name,
        "ok": not diag.has_errors(result.diagnostics),
        "regions": _regions_json(result),
        "stats": result.stats,
        "diagnostics": [d.to_json() for d in result.diagnostics],
    }


def capabilities() -> dict[str, Any]:
    """What this server can run: solver backends, GPU, CalculiX (ADR-023)."""
    from ptahcad.topology import calculix, multigrid

    backend = multigrid.make_backend("auto")
    return {
        "backends": multigrid.available_backends(),
        "solver": backend.name,
        "device": backend.device,
        "calculix": calculix.available(),
    }


def start(source: str, name: str, *, verify: bool = False) -> str:
    job = Job(uuid.uuid4().hex[:12], name, source, verify)
    with _LOCK:
        for old in list(_JOBS.values()):
            if old.state in {"queued", "running"}:
                old.cancel = True  # one run at a time: the newest wins
        _JOBS[job.id] = job
        while len(_JOBS) > _KEEP_JOBS:
            _JOBS.pop(next(iter(_JOBS)))
    _POOL.submit(_run, job)
    return job.id


def status(job_id: str) -> dict[str, Any]:
    job = _JOBS.get(job_id)
    if job is None:
        raise KeyError(job_id)
    return job.snapshot()


def cancel(job_id: str) -> None:
    job = _JOBS.get(job_id)
    if job is None:
        raise KeyError(job_id)
    job.cancel = True


def stl(job_id: str) -> tuple[str, bytes]:
    job = _JOBS.get(job_id)
    if job is None or job.result is None or job.result.mesh is None:
        raise KeyError(job_id)
    return f"{job.name}.stl", stl_bytes(job.result.mesh, job.name)
