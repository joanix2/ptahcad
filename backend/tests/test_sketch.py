"""Interactive sketches round-trip through the DSL and SolveSpace."""

from conftest import example
from studio_api.services import sketch


def test_extract_solves_the_knob_profile():
    r = sketch.extract(example("handle"), "knob_profile")
    assert r["ok"] and r["dof"] == 0 and r["closed"]
    assert r["points"]["b1"] == [12.0, 4.0]
    assert any(c["text"] == "horizontal(base)" for c in r["model"]["constraints"])


def test_new_sketch_is_appended_and_solved(client):
    model = {
        "name": "tri",
        "points": [
            {"name": "a", "x": 0, "y": 0},
            {"name": "b", "x": 9, "y": 1},
            {"name": "c", "x": 1, "y": 7},
        ],
        "edges": [
            {"name": "ab", "kind": "line", "points": ["a", "b"]},
            {"name": "bc", "kind": "line", "points": ["b", "c"]},
            {"name": "ca", "kind": "line", "points": ["c", "a"]},
        ],
        "constraints": [
            {"text": "a.x == 0mm"},
            {"text": "a.y == 0mm"},
            {"text": "horizontal(ab)"},
            {"text": "vertical(ca)"},
            {"text": "length(ab) == 30mm"},
            {"text": "length(ca) == 40mm"},
        ],
    }
    r = client.post("/api/sketch/apply", json={"source": "", "model": model}).json()
    assert r["ok"] and r["dof"] == 0 and r["closed"]
    assert r["points"]["b"] == [30.0, 0.0] and r["points"]["c"] == [0.0, 40.0]
    assert "point b = (30mm, 0mm)" in r["source"]


def test_contradiction_is_reported_not_hidden(client):
    model = {
        "name": "s",
        "points": [{"name": "a", "x": 0, "y": 0}, {"name": "b", "x": 10, "y": 0}],
        "edges": [{"name": "ab", "kind": "line", "points": ["a", "b"]}],
        "constraints": [{"text": "length(ab) == 10mm"}, {"text": "length(ab) == 20mm"}],
    }
    r = client.post("/api/sketch/apply", json={"source": "", "model": model}).json()
    assert not r["ok"]
    codes = [d["code"] for d in r["diagnostics"]]
    assert "E_SKETCH_INCONSISTENT" in codes


def test_bad_names_are_refused(client):
    model = {"name": "1x", "points": [], "edges": [], "constraints": []}
    r = client.post("/api/sketch/apply", json={"source": "", "model": model})
    assert r.status_code == 422
