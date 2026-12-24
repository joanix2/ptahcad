"""The block view is a lossless projection of the text."""

from conftest import example
from studio_api.services import blocks


def test_blocks_cover_every_declaration():
    p = blocks.project(example("hinge"))
    kinds = [b["kind"] for b in p["blocks"]]
    assert kinds.count("param") == 5 and "part" in kinds and "assembly" in kinds
    asm = next(b for b in p["blocks"] if b["kind"] == "assembly")
    assert [c["kind"] for c in asm["children"]] == ["instance", "instance", "ground", "joint"]


def test_the_cables_of_an_assembly_are_blocks():
    p = blocks.project(example("wired_arm"))
    asm = next(b for b in p["blocks"] if b["kind"] == "assembly")
    cables = [c for c in asm["children"] if c["kind"] == "cable"]
    assert [c["name"] for c in cables][:2] == ["limb", "lighting"]
    assert cables[0]["label"] == "Câble"


def test_param_with_literal_domain_gets_a_slider():
    p = blocks.project(example("plate"))
    width = next(b for b in p["blocks"] if b["name"] == "width")
    assert width["slider"] == {"value": 40.0, "min": 20.0, "max": 200.0, "unit": "mm"}


def test_geometry_is_a_tree_of_calls():
    p = blocks.project(example("plate"))
    part = next(b for b in p["blocks"] if b["kind"] == "part")
    geom = next(c for c in part["children"] if c["kind"] == "geometry")
    tree = geom["fields"][0]["expr"]
    assert tree["function"] == "difference" and len(tree["args"]) == 3


def test_editing_a_field_is_a_span_replacement(client):
    src = example("plate")
    width = next(b for b in blocks.project(src)["blocks"] if b["name"] == "width")
    span = next(f for f in width["fields"] if f["key"] == "value")["span"]
    r = client.post(
        "/api/blocks/edit",
        json={"source": src, "start": span["start"], "end": span["end"], "text": "60mm"},
    ).json()
    assert "param width: Length = 60mm in" in r["source"] and r["check"]["ok"]


def test_insert_into_a_part_and_delete_again(client):
    src = example("plate")
    part = next(b for b in blocks.project(src)["blocks"] if b["kind"] == "part")
    r = client.post(
        "/api/blocks/insert",
        json={"source": src, "snippet": "material = PETG", "container_end": part["span"]["end"]},
    ).json()
    assert r["check"]["ok"] and "    material = PETG\n}" in r["source"]
    new_part = next(b for b in r["blocks"]["blocks"] if b["kind"] == "part")
    mat = next(c for c in new_part["children"] if c["kind"] == "material")
    back = client.post(
        "/api/blocks/delete",
        json={"source": r["source"], **{k: mat["span"][k] for k in ("start", "end")}},
    ).json()
    assert back["source"] == src


def test_templates_check_once_assembled():
    by_kind = {t["kind"]: t["snippet"] for t in blocks.TEMPLATES}
    src = "\n".join(
        [by_kind[k] for k in ("param", "part", "sketch", "import", "fn")]
        + ["part rangee { geometry = pastilles(3, 10mm, 2mm) }"]
    )
    from studio_api.services import program

    assert program.check(src)["ok"]


def test_laser_cut_template_cuts_the_plate_template():
    by_kind = {t["kind"]: t["snippet"] for t in blocks.TEMPLATES}
    from studio_api.services import program

    src = by_kind["part"] + "\n" + by_kind["laser_cut"]
    assert program.check(src)["ok"]
    kinds = [b["kind"] for b in blocks.project(src)["blocks"]]
    assert kinds == ["part", "laser_cut"]
