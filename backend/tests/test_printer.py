"""Klipper printers through Moonraker, against a fake Moonraker on localhost."""

from __future__ import annotations

import base64
import json
import re
import stat
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from conftest import example
from studio_api.services import printer as prn


class FakeMoonraker:
    """Just enough of Moonraker's API: info, objects, files, upload, print actions."""

    def __init__(self) -> None:
        self.klipper = "ready"
        self.job = "standby"
        self.files: dict[str, bytes] = {}
        self.actions: list[str] = []
        self.api_key: str | None = None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, code: int, result: Any) -> None:
                body = json.dumps(
                    {"result": result} if code == 200 else {"error": {"message": result}}
                ).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorised(self) -> bool:
                if fake.api_key and self.headers.get("X-Api-Key") != fake.api_key:
                    self._send(401, "Unauthorized")
                    return False
                return True

            def do_GET(self) -> None:
                if not self._authorised():
                    return
                path = self.path.split("?")[0]
                if path == "/printer/info":
                    self._send(
                        200,
                        {
                            "state": fake.klipper,
                            "state_message": "Printer is ready",
                            "hostname": "skr-pico",
                            "software_version": "v0.12",
                        },
                    )
                elif path == "/printer/objects/query":
                    self._send(
                        200,
                        {
                            "status": {
                                "print_stats": {
                                    "state": fake.job,
                                    "filename": "",
                                    "print_duration": 0,
                                },
                                "virtual_sdcard": {"progress": 0.0},
                                "extruder": {"temperature": 24.5, "target": 0},
                                "heater_bed": {"temperature": 23.0, "target": 0},
                            }
                        },
                    )
                elif path == "/server/files/list":
                    self._send(
                        200,
                        [
                            {"path": p, "size": len(d), "modified": i}
                            for i, (p, d) in enumerate(fake.files.items())
                        ],
                    )
                else:
                    self._send(404, "Not found")

            def do_POST(self) -> None:
                if not self._authorised():
                    return
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                path = self.path.split("?")[0]
                if path == "/server/files/upload":
                    fields = dict(re.findall(rb'name="(\w+)"\r\n\r\n([^\r]*)\r\n', body))
                    name = re.search(rb'filename="([^"]+)"', body).group(1).decode()
                    data = body.split(b"application/octet-stream\r\n\r\n", 1)[1]
                    data = data.rsplit(b"\r\n--", 1)[0]
                    full = f"{fields[b'path'].decode()}/{name}"
                    fake.files[full] = data
                    start = fields.get(b"print") == b"true"
                    if start:
                        fake.job = "printing"
                    self._send(
                        200,
                        {
                            "item": {"path": full, "root": "gcodes"},
                            "print_started": start,
                            "action": "create_file",
                        },
                    )
                elif path.startswith("/printer/print/"):
                    fake.actions.append(path.rsplit("/", 1)[1])
                    self._send(200, "ok")
                else:
                    self._send(404, "Not found")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def moonraker() -> Iterator[FakeMoonraker]:
    fake = FakeMoonraker()
    yield fake
    fake.server.shutdown()


@pytest.fixture
def slicer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake PrusaSlicer: writes a G-code naming its inputs to --output."""
    script = tmp_path / "prusa-slicer"
    script.write_text(
        "#!/bin/sh\n"
        'while [ "$#" -gt 1 ]; do\n'
        '  if [ "$1" = "--output" ]; then out="$2"; fi\n'
        '  if [ "$1" = "--load" ]; then cfg="$2"; fi\n'
        "  shift\n"
        "done\n"
        'printf "; sliced %s with %s\\nG28\\n" "$(basename "$1")" "$(basename "$cfg")" > "$out"\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    profile = tmp_path / "voron.ini"
    profile.write_text("bed_shape = 0x0,220x0,220x220,0x220\n")
    monkeypatch.setenv("PTAHCAD_SLICER", str(script))
    monkeypatch.setenv("PTAHCAD_SLICER_CONFIG", str(profile))
    return script


def test_status_reports_klipper_and_temperatures(client, moonraker):
    r = client.post("/api/printer/status", json={"url": moonraker.url}).json()
    assert r["klipper"] == "ready" and r["hostname"] == "skr-pico"
    assert r["print"]["state"] == "standby"
    assert r["temperatures"]["extruder"]["current"] == 24.5


def test_status_without_api_key_is_refused_clearly(client, moonraker):
    moonraker.api_key = "secret"
    r = client.post("/api/printer/status", json={"url": moonraker.url})
    assert r.status_code == 502 and "clé d'API" in r.json()["detail"]
    ok = client.post("/api/printer/status", json={"url": moonraker.url, "api_key": "secret"})
    assert ok.json()["klipper"] == "ready"


def test_unreachable_printer_is_a_clear_error(client):
    r = client.post("/api/printer/status", json={"url": "http://127.0.0.1:9"})
    assert r.status_code == 502 and "injoignable" in r.json()["detail"]


def test_gcode_is_sent_without_starting_unless_asked(client, moonraker):
    gcode = base64.b64encode(b"G28\nG1 X10\n").decode()
    sent = client.post(
        "/api/printer/gcode",
        json={"url": moonraker.url, "name": "cale.gcode", "gcode_base64": gcode},
    ).json()
    assert sent == {"ok": True, "path": "ptahcad/cale.gcode", "started": False, "bytes": 11}
    assert moonraker.files["ptahcad/cale.gcode"] == b"G28\nG1 X10\n"
    assert moonraker.job == "standby"
    started = client.post(
        "/api/printer/gcode",
        json={"url": moonraker.url, "name": "cale.gcode", "gcode_base64": gcode, "start": True},
    ).json()
    assert started["started"] and moonraker.job == "printing"


def test_no_print_starts_over_a_running_one(client, moonraker):
    moonraker.job = "printing"
    gcode = base64.b64encode(b"G28\n").decode()
    r = client.post(
        "/api/printer/gcode",
        json={"url": moonraker.url, "name": "b", "gcode_base64": gcode, "start": True},
    )
    assert r.status_code == 502 and "en cours" in r.json()["detail"]
    assert moonraker.files == {}


def test_no_print_starts_when_klipper_is_not_ready(client, moonraker):
    moonraker.klipper = "shutdown"
    gcode = base64.b64encode(b"G28\n").decode()
    r = client.post(
        "/api/printer/gcode",
        json={"url": moonraker.url, "name": "b", "gcode_base64": gcode, "start": True},
    )
    assert r.status_code == 502 and "pas prêt" in r.json()["detail"]


def test_a_part_is_sliced_with_the_printer_profile_then_sent(client, moonraker, slicer):
    r = client.post(
        "/api/printer/print",
        json={"url": moonraker.url, "source": example("plate"), "path": "impression-3d/plate.stl"},
    ).json()
    assert r["ok"] and r["path"] == "ptahcad/plate.gcode" and not r["started"]
    assert moonraker.files["ptahcad/plate.gcode"].startswith(b"; sliced plate.stl with voron.ini")


def test_a_part_is_not_sliced_without_a_profile(client, moonraker, slicer, monkeypatch):
    monkeypatch.delenv("PTAHCAD_SLICER_CONFIG")
    r = client.post(
        "/api/printer/print",
        json={"url": moonraker.url, "source": example("plate"), "path": "impression-3d/plate.stl"},
    )
    assert r.status_code == 502 and "profil" in r.json()["detail"]
    assert moonraker.files == {}


def test_only_printed_parts_are_sent(client, moonraker):
    r = client.post(
        "/api/printer/print",
        json={
            "url": moonraker.url,
            "source": example("coffret"),
            "path": "decoupe-laser/coffret-sheet1.svg",
        },
    )
    assert r.status_code == 422


def test_print_actions_and_files(client, moonraker):
    moonraker.files["ptahcad/a.gcode"] = b"G28\n"
    assert client.post("/api/printer/files", json={"url": moonraker.url}).json()[0]["path"] == (
        "ptahcad/a.gcode"
    )
    for action in ("pause", "resume", "cancel"):
        assert client.post(
            "/api/printer/control", json={"url": moonraker.url, "action": action}
        ).json()["ok"]
    assert moonraker.actions == ["pause", "resume", "cancel"]
    bad = client.post("/api/printer/control", json={"url": moonraker.url, "action": "home"})
    assert bad.status_code == 502


def test_config_reports_the_slicer(client, slicer, monkeypatch):
    monkeypatch.setenv("PTAHCAD_KLIPPER_URL", "http://voron.local")
    r = client.get("/api/printer/config").json()
    assert r["default_url"] == "http://voron.local"
    assert r["slicer"]["found"] and r["slicer"]["ready"] and r["slicer"]["flavor"] == "prusa"


def test_addresses_without_scheme_and_odd_names():
    assert prn.Printer("voron.local:7125/").base == "http://voron.local:7125"
    with pytest.raises(prn.PrinterError):
        _ = prn.Printer("file:///etc").base
    assert prn.gcode_name("../../etc/passwd") == "ptahcad/passwd.gcode"
    assert prn.gcode_name("pied gauche.stl") == "ptahcad/pied_gauche.gcode"
