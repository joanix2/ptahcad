"""3D printers running Klipper, driven through Moonraker's HTTP API.

Mainsail and Fluidd talk to Klipper through Moonraker, and their web server
relays its routes (``/printer``, ``/server``): the printer's address is the one
typed in the browser to open Mainsail (``http://voron.local``), or Moonraker's
own port (``http://192.168.1.20:7125``). The studio's API runs on the user's
computer, on the same network as the printer, and relays each call, so the
browser never meets Moonraker's CORS rules.

Klipper prints G-code, not meshes: a part goes through a slicer first. The
slicer is the user's own (PrusaSlicer, SuperSlicer or OrcaSlicer) run from the
command line with a profile exported for this printer; without a profile
nothing is sliced, because default settings (bed size, temperatures) belong to
another machine. A G-code file sliced elsewhere can be sent as it is.

Nothing here starts a print unless the caller asks for it explicitly.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TIMEOUT_S = 10.0
UPLOAD_TIMEOUT_S = 120.0
SLICE_TIMEOUT_S = 600.0

# Klipper's print_stats states that hold the printer.
BUSY_STATES = {"printing", "paused"}
ACTIONS = {"pause", "resume", "cancel"}


class PrinterError(Exception):
    """A printer or slicer failure, with a message for the user."""


@dataclass(frozen=True)
class Printer:
    url: str
    api_key: str | None = None

    @property
    def base(self) -> str:
        url = self.url.strip().rstrip("/")
        if not url:
            raise PrinterError("Aucune adresse d'imprimante.")
        if "://" not in url:
            url = f"http://{url}"
        scheme = urllib.parse.urlsplit(url).scheme
        if scheme not in {"http", "https"}:
            raise PrinterError(f"Adresse non prise en charge : {self.url}")
        return url


def default_url() -> str:
    return os.environ.get("PTAHCAD_KLIPPER_URL", "")


def _request(
    printer: Printer,
    method: str,
    path: str,
    *,
    query: dict[str, str] | None = None,
    body: bytes | None = None,
    content_type: str | None = None,
    timeout: float = TIMEOUT_S,
) -> Any:
    """One Moonraker call; returns its ``result``."""
    url = printer.base + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    headers = {"Accept": "application/json"}
    if printer.api_key:
        headers["X-Api-Key"] = printer.api_key
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            payload = json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise PrinterError(_moonraker_error(e)) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise PrinterError(f"Imprimante injoignable à {printer.base} : {reason}") from e
    except json.JSONDecodeError as e:
        raise PrinterError(f"{printer.base} ne répond pas comme Moonraker.") from e
    return payload.get("result", payload) if isinstance(payload, dict) else payload


def _moonraker_error(e: urllib.error.HTTPError) -> str:
    if e.code in (401, 403):
        return "Moonraker refuse l'accès : il faut une clé d'API ou une adresse autorisée."
    try:
        detail = json.loads(e.read())["error"]["message"]
    except Exception:
        detail = e.reason
    return f"Moonraker ({e.code}) : {detail}"


def status(printer: Printer) -> dict[str, Any]:
    """Klipper's state, the current print and the temperatures."""
    info = _request(printer, "GET", "/printer/info")
    out: dict[str, Any] = {
        "ok": True,
        "url": printer.base,
        "klipper": info.get("state"),  # ready, startup, shutdown, error
        "message": (info.get("state_message") or "").strip(),
        "hostname": info.get("hostname"),
        "version": info.get("software_version"),
    }
    if info.get("state") != "ready":
        return out
    objects = "print_stats&extruder&heater_bed&virtual_sdcard"
    query = {o: "" for o in objects.split("&")}
    found = _request(printer, "GET", "/printer/objects/query", query=query)
    st = found.get("status", {})
    job = st.get("print_stats", {})
    out["print"] = {
        "state": job.get("state"),  # standby, printing, paused, complete, cancelled, error
        "filename": job.get("filename") or None,
        "duration_s": job.get("print_duration"),
        "progress": st.get("virtual_sdcard", {}).get("progress"),
        "message": job.get("message") or None,
    }
    out["temperatures"] = {
        name: {"current": st[name].get("temperature"), "target": st[name].get("target")}
        for name in ("extruder", "heater_bed")
        if name in st
    }
    return out


def files(printer: Printer) -> list[dict[str, Any]]:
    """G-code files on the printer, newest first."""
    found = _request(printer, "GET", "/server/files/list", query={"root": "gcodes"})
    entries = [
        {"path": f.get("path"), "size": f.get("size"), "modified": f.get("modified")} for f in found
    ]
    return sorted(entries, key=lambda f: f["modified"] or 0, reverse=True)


def _multipart(fields: dict[str, str], filename: str, data: bytes) -> tuple[bytes, str]:
    boundary = f"ptahcad-{uuid.uuid4().hex}"
    parts = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode()
        )
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
        f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
        + data
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def gcode_name(name: str) -> str:
    """A safe file name for the printer's gcodes folder."""
    stem = Path(name).stem or "piece"
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in stem)
    return f"ptahcad/{safe}.gcode"


def upload(printer: Printer, name: str, gcode: bytes, *, start: bool) -> dict[str, Any]:
    """Send a G-code file to the printer, and start it only if ``start``.

    Starting needs Klipper ready and no print in progress."""
    if not gcode.strip():
        raise PrinterError("Le G-code est vide.")
    if start:
        state = status(printer)
        if state["klipper"] != "ready":
            raise PrinterError(f"Klipper n'est pas prêt ({state['klipper']}) : {state['message']}")
        if state["print"]["state"] in BUSY_STATES:
            raise PrinterError(
                f"Une impression est en cours ({state['print']['filename']}) : rien n'est lancé."
            )
    path = gcode_name(name)
    folder, filename = path.rsplit("/", 1)
    fields = {"root": "gcodes", "path": folder}
    if start:
        fields["print"] = "true"
    body, ctype = _multipart(fields, filename, gcode)
    res = _request(
        printer,
        "POST",
        "/server/files/upload",
        body=body,
        content_type=ctype,
        timeout=UPLOAD_TIMEOUT_S,
    )
    return {
        "ok": True,
        "path": (res.get("item") or {}).get("path", path),
        "started": bool(res.get("print_started")),
        "bytes": len(gcode),
    }


def control(printer: Printer, action: str) -> dict[str, Any]:
    """Pause, resume or cancel the current print."""
    if action not in ACTIONS:
        raise PrinterError(f"Action inconnue : {action}")
    _request(printer, "POST", f"/printer/print/{action}")
    return {"ok": True, "action": action}


# ---- slicer -----------------------------------------------------------------

_KNOWN_SLICERS = (
    "/Applications/PrusaSlicer.app/Contents/MacOS/PrusaSlicer",
    "/Applications/Original Prusa Drivers/PrusaSlicer.app/Contents/MacOS/PrusaSlicer",
    "/Applications/SuperSlicer.app/Contents/MacOS/SuperSlicer",
    "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",
    "prusa-slicer",
    "PrusaSlicer",
    "superslicer",
    "orca-slicer",
    "OrcaSlicer",
)


@dataclass(frozen=True)
class Slicer:
    path: str
    flavor: str  # "prusa" (PrusaSlicer, SuperSlicer) or "orca"
    config: list[str]  # prusa: one .ini; orca: machine and process .json
    filament: str | None = None  # orca only

    @property
    def ready(self) -> bool:
        return bool(self.config) and all(Path(c).is_file() for c in self.config)


def find_slicer() -> Slicer | None:
    """The slicer named by ``PTAHCAD_SLICER``, or one installed in a usual place.

    ``PTAHCAD_SLICER_CONFIG`` names the printer's profile: a PrusaSlicer .ini
    (File, Export, Export Config), or OrcaSlicer's machine and process .json
    separated by ``;`` (with ``PTAHCAD_SLICER_FILAMENT`` for the filament)."""
    named = os.environ.get("PTAHCAD_SLICER")
    candidates = [named] if named else list(_KNOWN_SLICERS)
    path = None
    for c in candidates:
        if c and Path(c).is_file():
            path = c
            break
        if c and (found := shutil.which(c)):
            path = found
            break
    if path is None:
        return None
    flavor = os.environ.get("PTAHCAD_SLICER_FLAVOR") or (
        "orca" if "orca" in Path(path).name.lower() else "prusa"
    )
    config = [c for c in os.environ.get("PTAHCAD_SLICER_CONFIG", "").split(";") if c]
    return Slicer(path, flavor, config, os.environ.get("PTAHCAD_SLICER_FILAMENT") or None)


def slicer_info() -> dict[str, Any]:
    s = find_slicer()
    if s is None:
        return {"found": False, "ready": False}
    return {
        "found": True,
        "ready": s.ready,
        "path": s.path,
        "flavor": s.flavor,
        "config": s.config,
    }


def slice_model(model: bytes, name: str, slicer: Slicer | None = None) -> bytes:
    """G-code for one mesh (STL or 3MF), with the printer's profile."""
    slicer = slicer or find_slicer()
    if slicer is None:
        raise PrinterError(
            "Aucun trancheur trouvé : installez PrusaSlicer ou OrcaSlicer, ou "
            "indiquez-le avec PTAHCAD_SLICER."
        )
    if not slicer.ready:
        raise PrinterError(
            "Le trancheur n'a pas de profil pour cette imprimante : exportez-le depuis "
            "le trancheur et indiquez-le avec PTAHCAD_SLICER_CONFIG."
        )
    with tempfile.TemporaryDirectory(prefix="ptahcad-slice-") as tmp:
        src = Path(tmp) / Path(name).name
        src.write_bytes(model)
        out = Path(tmp) / "out"
        out.mkdir()
        if slicer.flavor == "orca":
            cmd = [
                slicer.path,
                "--slice",
                "0",
                "--load-settings",
                ";".join(slicer.config),
                "--outputdir",
                str(out),
            ]
            if slicer.filament:
                cmd += ["--load-filaments", slicer.filament]
            cmd.append(str(src))
        else:
            cmd = [slicer.path, "--export-gcode", "--output", str(out / "piece.gcode")]
            for c in slicer.config:
                cmd += ["--load", c]
            cmd.append(str(src))
        try:
            done = subprocess.run(
                cmd, capture_output=True, text=True, timeout=SLICE_TIMEOUT_S, check=False
            )
        except subprocess.TimeoutExpired as e:
            raise PrinterError("Le trancheur n'a pas fini à temps.") from e
        gcodes = sorted(out.rglob("*.gcode"))
        if done.returncode != 0 or not gcodes:
            tail = (done.stderr or done.stdout).strip().splitlines()[-5:]
            raise PrinterError("Le trancheur a échoué : " + " / ".join(tail))
        return gcodes[0].read_bytes()
