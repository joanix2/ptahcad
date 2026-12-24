"""End-to-end checks of the HTTP API on the compiler's own examples."""

import io
import zipfile

import pytest

from conftest import example, scrambled


def test_health(client):
    body = client.get("/api/health").json()
    assert body["ok"] is True
    assert body["version"]


def test_examples_are_listed(client):
    names = {e["name"] for e in client.get("/api/examples").json()}
    assert {"plate", "handle", "hinge", "coffret"} <= names


def test_check_reports_parts_and_errors(client):
    ok = client.post("/api/check", json={"source": example("plate")}).json()
    assert ok["ok"] and ok["summary"]["parts"] == ["plate"]
    bad = client.post("/api/check", json={"source": example("invalid_units")}).json()
    assert not bad["ok"] and bad["diagnostics"][0]["span"]["line"] > 0


def test_solve_finds_the_minimum_width(client):
    r = client.post("/api/solve", json={"source": example("plate_min_width")}).json()
    assert r["ok"] and r["status"] == "optimal"


def test_scene_meshes_the_plate_with_its_real_size(client):
    r = client.post("/api/scene", json={"source": example("plate")}).json()
    assert r["ok"]
    (part,) = r["parts"]
    lo, hi = part["mesh"]["bbox_mm"]
    assert [round(b - a, 6) for a, b in zip(lo, hi, strict=True)] == [40.0, 20.0, 3.0]
    assert len(part["mesh"]["indices"]) % 3 == 0


def test_scene_poses_an_assembly(client):
    rest = client.post("/api/scene", json={"source": example("hinge")}).json()
    turned = client.post(
        "/api/scene", json={"source": example("hinge"), "pose": {"pivot": "90deg"}}
    ).json()
    (asm,) = rest["assemblies"]
    assert asm["joints"][0]["id"] == "pivot"
    arm = lambda r: next(i for i in r["assemblies"][0]["instances"] if i["id"] == "a")  # noqa: E731
    assert arm(rest)["rotation"] != arm(turned)["rotation"]


def test_scene_returns_laser_sheets(client):
    r = client.post("/api/scene", json={"source": example("coffret")}).json()
    assert r["ok"] and len(r["laser_sheets"]) == 3
    assert r["laser_sheets"][0]["svg"].lstrip().startswith("<")
    box = next(p for p in r["parts"] if p["name"] == "coffret_body")
    xs = box["mesh"]["positions"][0::3]
    assert min(xs) == pytest.approx(0, abs=1e-6) and max(xs) == pytest.approx(216)
    assert any(p["name"] == "coffret_lid" for p in r["parts"])
    assert any(p["name"] == "decoupe (plaques)" for p in r["parts"])


def test_export_zip_has_print_and_laser_files(client):
    r = client.post("/api/export", json={"source": example("coffret")})
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "impression-3d/knob.stl" in names and "impression-3d/knob.step" in names
    assert sum(n.startswith("decoupe-laser/") for n in names) == 3
    assert "programme.ptah" in names


def test_export_refuses_an_invalid_program(client):
    r = client.post("/api/export", json={"source": example("invalid_units")})
    assert r.status_code == 422


def test_pose_moves_instances_without_rebuilding(client):
    src = example("two_servo_arm")
    rest = client.post("/api/pose", json={"source": src, "pose": {}}).json()
    bent = client.post("/api/pose", json={"source": src, "pose": {"elbow": "45deg"}}).json()
    assert rest["ok"] and bent["ok"]
    where = lambda r: {i["id"]: i["rotation"] for i in r["assemblies"][0]["instances"]}  # noqa: E731
    assert where(rest)["base"] == where(bent)["base"]
    assert where(rest)["l2"] != where(bent)["l2"]


def test_scene_of_one_part_skips_the_others(client):
    r = client.post("/api/scene", json={"source": example("coffret"), "part": "knob"}).json()
    assert [p["name"] for p in r["parts"]] == ["knob"] and r["laser_sheets"] == []


def test_preview_builds_one_step_of_the_geometry_tree(client):
    src = example("plate")
    start = src.index("translate(hole, (-spacing")
    end = src.index("0mm, 0mm))", start) + len("0mm, 0mm))")
    r = client.post(
        "/api/preview", json={"source": src, "part": "plate", "start": start, "end": end}
    ).json()
    assert r["ok"] and r["expression"].startswith("translate(hole")
    lo, hi = r["parts"][0]["mesh"]["bbox_mm"]
    assert round(hi[0] - lo[0], 3) == 3.0  # one hole, 3 mm across


def test_preview_outside_the_geometry_is_refused(client):
    r = client.post(
        "/api/preview", json={"source": example("plate"), "part": "plate", "start": 0, "end": 5}
    )
    assert r.status_code == 422


def test_solve_shows_values_in_design_units(client):
    r = client.post("/api/solve", json={"source": example("plate_min_width")}).json()
    assert r["values"] == {"width": "41 mm"}


def test_simulation_checks_the_arm_in_mujoco(client):
    r = client.post("/api/simulate", json={"source": example("two_servo_arm")}).json()
    assert r["ok"]
    (arm,) = r["assemblies"]
    assert arm["checks"]["dynamics"]["stable"]
    assert arm["mjcf_xml"].lstrip().startswith("<mujoco")


def test_library_lists_reference_objects_with_their_source(client):
    items = {i["id"]: i for i in client.get("/api/library").json()}
    assert {"sg90", "mg996r", "nema17", "raspberry_pi_4", "bearing_608"} <= set(items)
    for item in items.values():
        assert item["label"] and item["category"] and item["source"]
        assert item["envelope"] and item["envelope"].endswith("_envelope")


def test_every_library_object_builds_a_closed_solid(client):
    for item in client.get("/api/library").json():
        r = client.post("/api/scene", json={"source": item["snippet"]}).json()
        assert r["ok"], (item["id"], r["diagnostics"])
        (part,) = r["parts"]
        assert part["name"] == item["id"]
        assert part["solid"]["closed"]


def test_library_insert_appends_once(client):
    plate = example("plate")
    r = client.post("/api/library/insert", json={"source": plate, "id": "bearing_608"}).json()
    header, body = plate.split("module examples.plate\n")
    assert r["ok"] and r["source"].startswith(header) and body.strip() in r["source"]
    assert "component bearing_608" in r["source"]
    two = client.post("/api/library/insert", json={"source": r["source"], "id": "nema17"}).json()
    assert two["ok"] and two["source"].count("import catalog.mechanics\n") == 1
    again = client.post("/api/library/insert", json={"source": r["source"], "id": "bearing_608"})
    assert again.status_code == 409
    missing = client.post("/api/library/insert", json={"source": plate, "id": "nope"})
    assert missing.status_code == 404


def test_two_plates_sheet(client):
    r = client.post("/api/scene", json={"source": example("croisillon")}).json()
    assert r["ok"], r["diagnostics"]
    assert [p["name"] for p in r["parts"]] == ["plaque_a", "plaque_b", "croisillon (plaques)"]
    (sheet,) = r["laser_sheets"]
    assert sheet["box"] == "croisillon" and sheet["name"] == "croisillon.svg"
    check = client.post("/api/check", json={"source": example("croisillon")}).json()
    assert check["summary"]["laser_cuts"] == ["croisillon"]


def test_import_box_json(client):
    params = {"L": 140, "W": 90, "H": 55, "meas": "int", "t": 3, "mode": "living", "grip": "notch"}
    r = client.post("/api/laser/import-box", json={"params": params, "name": "bijoux"}).json()
    assert "let bijoux = box.living(" in r["source"] and "notch = true" in r["source"]
    scene = client.post("/api/scene", json={"source": r["source"]}).json()
    assert scene["ok"], scene["diagnostics"]
    assert len(scene["laser_sheets"]) == 1
    names = [p["name"] for p in scene["parts"]]
    assert names == ["bijoux_assembled", "bijoux_cut (plaques)"]
    zipped = client.post("/api/export", json={"source": r["source"]})
    assert zipped.status_code == 200
    import io
    import zipfile

    files = zipfile.ZipFile(io.BytesIO(zipped.content)).namelist()
    assert "assemblages/bijoux_assembled.stl" in files
    assert not any(f.startswith("impression-3d/") for f in files)


def test_export_keeps_laser_plates_out_of_printing(client):
    r = client.post("/api/export", json={"source": example("croisillon")})
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert not any(n.startswith("impression-3d/") for n in names)
    assert "decoupe-laser/croisillon.svg" in names and "decoupe-laser/plaque_a.step" in names
    assert "assemblages/croix.step" in names


def test_fabrication_lists_the_files_of_each_machine(client):
    src = example("coffret")
    r = client.post("/api/fabrication", json={"source": src}).json()
    assert r["ok"]
    groups = {g["id"]: g for g in r["groups"]}
    assert list(groups) == [
        "impression-3d",
        "decoupe-laser",
        "jlcpcb",
        "kicad",
        "assemblages",
        "rapports",
    ]
    printed = {f["name"] for f in groups["impression-3d"]["files"]}
    assert {"knob.3mf", "knob.stl", "knob.step"} <= printed
    assert sum(f["format"] == "svg" for f in groups["decoupe-laser"]["files"]) == 3
    assert groups["jlcpcb"]["files"] == []
    one = client.post(
        "/api/fabrication/file", json={"source": src, "path": "impression-3d/knob.3mf"}
    )
    assert one.status_code == 200
    assert one.content[:2] == b"PK"  # a 3MF is a zip
    missing = client.post("/api/fabrication/file", json={"source": src, "path": "x/y.stl"})
    assert missing.status_code == 404
    laser = client.post("/api/export", json={"source": src, "machine": "decoupe-laser"})
    names = zipfile.ZipFile(io.BytesIO(laser.content)).namelist()
    assert names
    assert all("/" not in n for n in names)
    assert any(n.endswith(".svg") for n in names)
    bad = client.post("/api/export", json={"source": src, "machine": "fraiseuse"})
    assert bad.status_code == 422


def test_fabrication_sends_boards_to_kicad_and_jlcpcb(client):
    r = client.post("/api/fabrication", json={"source": example("demo_board")}).json()
    assert r["ok"], r
    groups = {g["id"]: {f["name"] for f in g["files"]} for g in r["groups"]}
    assert any(n.endswith("-bom.csv") for n in groups["jlcpcb"])
    assert any(n.endswith("-cpl.csv") for n in groups["jlcpcb"])
    assert any(n.endswith(".kicad_pcb") for n in groups["kicad"])
    assert any(n.endswith(".net") for n in groups["kicad"])


def test_circuit_simulates_the_demo_board(client):
    r = client.post(
        "/api/circuit", json={"source": example("demo_board"), "board": "demo_board"}
    ).json()
    assert r["ok"], r
    (board,) = r["boards"]
    assert board["simulated"]
    assert board["transient"]["times_s"]
    assert abs(board["transient"]["voltages_V"]["V3V3"][-1] - 3.3) < 0.01
    assert board["dc"]["sources"]


def test_circuit_names_an_unknown_board(client):
    r = client.post("/api/circuit", json={"source": example("demo_board"), "board": "nope"}).json()
    assert not r["ok"]
    assert r["diagnostics"][-1]["code"] == "E_UNKNOWN_BOARD"


def test_place_without_effort_tells_how_good_the_present_board_is(client):
    asked = {"source": example("demo_board"), "effort": 0}
    (board,) = client.post("/api/place", json=asked).json()["boards"]
    assert board["before"] == board["after"]
    assert board["before"]["crossings"] > 0  # all its links, those of the servos included
    assert all(p["before"] == p["after"] for p in board["parts"])
    assert client.post("/api/place", json={**asked, "effort": 1000}).status_code == 422


def test_place_moves_the_parts_and_writes_them_back(client):
    asked = {"source": scrambled(example("demo_board")), "board": "demo_board"}
    r = client.post("/api/place", json=asked).json()
    assert r["ok"], r
    (board,) = r["boards"]
    assert board["legal"]
    assert board["after"]["wire_mm"] < board["before"]["wire_mm"]
    fixed = [p for p in board["parts"] if p["fixed"]]
    assert fixed and all(p["before"] == p["after"] for p in fixed)
    assert r["source"] != asked["source"]
    again = client.post("/api/check", json={"source": r["source"]}).json()
    assert again["ok"]
