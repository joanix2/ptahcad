"""Generative design through the HTTP API: start, poll, download."""

import struct
import time

SMALL = """
let beam = box(40mm, 10mm, 10mm)
let wall = translate(box(2mm, 10mm, 10mm), (-19mm, 0mm, 0mm))
let tip = translate(box(2mm, 4mm, 2mm), (19mm, 0mm, -4mm))
generate cantilever {
    domain = beam
    fixed = wall
    loads = (tip, (0N, 0N, -50N))
    volume = 0.5
    voxel = 2mm
    iterations = 12
}
"""


def _wait(client, job, timeout=120.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/generate/{job}").json()
        if r["state"] in {"done", "failed", "cancelled"}:
            return r
        time.sleep(0.2)
    raise AssertionError("the run did not finish")


def test_check_lists_generate_blocks(client):
    r = client.post("/api/check", json={"source": SMALL}).json()
    assert r["ok"] and r["summary"]["generates"] == ["cantilever"]
    blocks = client.post("/api/blocks", json={"source": SMALL}).json()["blocks"]
    assert any(b["kind"] == "generate" and b["name"] == "cantilever" for b in blocks)


def test_a_run_removes_material_and_gives_an_stl(client):
    job = client.post("/api/generate/start", json={"source": SMALL, "name": "cantilever"}).json()[
        "job"
    ]
    r = _wait(client, job)
    assert r["state"] == "done", r["diagnostics"]
    roles = {g["role"] for g in r["regions"]}
    assert {"domain", "fixed", "load"} <= roles
    first, last = r["history"][0], r["history"][-1]
    assert first["volume_fraction"] == 1.0
    assert last["volume_fraction"] < 0.75
    # Removing material makes it softer: compliance can only rise from the full block.
    assert last["compliance_nmm"] >= first["compliance_nmm"]
    result = r["result"]
    assert len(result["stress"]) * 3 == len(result["mesh"]["positions"])
    assert result["stats"]["max_von_mises_mpa"] > 0
    stl = client.get(f"/api/generate/{job}/stl")
    assert stl.status_code == 200
    (count,) = struct.unpack("<I", stl.content[80:84])
    assert len(stl.content) == 84 + 50 * count and count > 100


def test_unknown_run_is_404(client):
    assert client.get("/api/generate/nope").status_code == 404
    assert client.post("/api/generate/nope/cancel").status_code == 404
    assert client.get("/api/generate/nope/stl").status_code == 404


def test_a_run_without_its_block_fails_cleanly(client):
    job = client.post("/api/generate/start", json={"source": SMALL, "name": "other"}).json()["job"]
    r = _wait(client, job)
    assert r["state"] == "failed"
    assert "no generate block" in r["diagnostics"][0]["message"]


def test_capabilities_say_what_the_server_can_run(client):
    caps = client.get("/api/generate/capabilities").json()
    assert "numpy" in caps["backends"]
    assert caps["solver"] in caps["backends"]
    assert isinstance(caps["calculix"], bool)


def test_a_verified_run_reports_calculix_when_installed(client):
    caps = client.get("/api/generate/capabilities").json()
    job = client.post(
        "/api/generate/start", json={"source": SMALL, "name": "cantilever", "verify": True}
    ).json()["job"]
    r = _wait(client, job)
    assert r["state"] == "done", r["diagnostics"]
    stats = r["result"]["stats"]
    assert stats["solver"]["backend"] in caps["backends"]
    if caps["calculix"]:
        assert stats["calculix"]["ran"], stats["calculix"]
        assert stats["calculix"]["cases"][0]["compliance_nmm"] > 0
    else:
        assert any("CalculiX" in d["message"] for d in r["diagnostics"])
