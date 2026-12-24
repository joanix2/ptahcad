"""The electronics through the HTTP API: make a board, talk to one."""

import io
import json
import sys
import time
import zipfile

import pytest

from conftest import example, scrambled
from studio_api.agent import boards
from studio_api.services import ordering, talking

# What `ptahcad order` does, in a second: its steps, a program of its own, its report, its files.
FAKE = """
import json, subprocess, sys, time
from pathlib import Path
print("loaded", file=sys.stderr)
print("arm: tracks…", file=sys.stderr, flush=True)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path("child").write_text(str(child.pid))
if "slow" in Path("studio.ptah").read_text():
    time.sleep(60)
child.kill()
print("arm: files…", file=sys.stderr, flush=True)
if "broken" in Path("studio.ptah").read_text():
    sys.exit("Traceback: out of memory")
folder = Path("build/order/arm")
(folder / "kicad").mkdir(parents=True)
(folder / "work").mkdir()
(folder / "report.json").write_text("{}")
(folder / "arm-3d.html").write_text("<html>")
(folder / "kicad" / "arm.kicad_pcb").write_text("board")
(folder / "kicad" / "arm.kicad_pro").write_text("rules")
(folder / "work" / "draft.txt").write_text("draft")
files = {"view": "arm-3d.html", "kicad": "kicad/arm.kicad_pcb"}
board = {"board": "arm", "ok": True, "folder": str(folder), "files": files}
board |= {"verdict": "La carte arm est commandable.", "steps": [{"text": "Pistes : 0"}]}
board |= {"findings": [{"level": "note", "text": "Stock lu hier."}], "prices": []}
print(json.dumps({"ok": True, "boards": [board], "diagnostics": []}))
"""


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ordering, "COMMAND", (sys.executable, "-c", FAKE))


def _until(client, job, *states, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/board/order/{job}").json()
        if r["state"] in states:
            return r
        time.sleep(0.05)
    raise AssertionError(f"still {r['state']}")


def _start(client, source):
    return client.post("/api/board/order", json={"source": source}).json()["job"]


def test_an_order_says_its_steps_then_gives_its_files(client, fake):
    job = _start(client, "quick")
    r = _until(client, job, "done")
    assert r["ok"] and r["seconds"] > 0
    assert r["said"] == [{"board": "arm", "step": "tracks"}, {"board": "arm", "step": "files"}]
    assert "folder" not in r["boards"][0]
    page = client.get(f"/api/board/order/{job}/arm/file/view")
    assert page.text == "<html>" and page.headers["content-type"].startswith("text/html")
    whole = client.get(f"/api/board/order/{job}/arm/zip")
    names = zipfile.ZipFile(io.BytesIO(whole.content)).namelist()
    assert names == [
        "arm/arm-3d.html",
        "arm/kicad/arm.kicad_pcb",
        "arm/kicad/arm.kicad_pro",
        "arm/report.json",
    ]


@pytest.mark.parametrize(
    "where", ["arm/file/../../studio.ptah", "arm/file/work", "leg/file/view", "leg/zip"]
)
def test_only_the_files_of_the_report_are_given(client, fake, where):
    job = _start(client, "quick")
    _until(client, job, "done")
    assert client.get(f"/api/board/order/{job}/{where}").status_code == 404


def test_a_stopped_order_stops_what_it_has_started(client, fake):
    job = _start(client, "slow")
    running = _until(client, job, "running")
    assert running["boards"] == []
    note = ordering._ORDERS[job].folder / "child"
    while not (note.is_file() and note.read_text()):
        time.sleep(0.02)
    assert client.post(f"/api/board/order/{job}/stop").json() == {"ok": True}
    assert client.get(f"/api/board/order/{job}").json()["state"] == "stopped"
    deadline = time.time() + 10
    while _alive(int(note.read_text())):
        assert time.time() < deadline, "the program that it had started still runs"
        time.sleep(0.02)


def _alive(pid: int) -> bool:
    from pathlib import Path

    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return False


def test_an_order_that_breaks_says_why(client, fake):
    r = _until(client, _start(client, "broken"), "failed")
    assert "out of memory" in r["error"]


def test_the_oldest_orders_leave_the_disk(client, fake):
    first = _start(client, "quick")
    _until(client, first, "done")
    folder = ordering._ORDERS[first].folder
    for _ in range(ordering.KEPT):
        _until(client, _start(client, "quick"), "done")
    assert client.get(f"/api/board/order/{first}").status_code == 404
    assert not folder.exists()


def test_the_agent_makes_a_board(fake):
    told = json.loads(boards.order_board.invoke({"source": "quick"}))
    assert told["boards"] == [
        {
            "board": "arm",
            "verdict": "La carte arm est commandable.",
            "steps": ["Pistes : 0"],
            "findings": ["note: Stock lu hier."],
            "prices": [],
        }
    ]
    assert "out of memory" in json.loads(boards.order_board.invoke({"source": "broken"}))["error"]


def test_the_agent_does_not_wait_for_ever(fake, monkeypatch):
    monkeypatch.setattr(boards, "PATIENCE", 0.5)
    assert "too long" in json.loads(boards.order_board.invoke({"source": "slow"}))["error"]


def test_the_agent_simulates_and_places_a_board():
    demo = scrambled(example("demo_board"))
    told = json.loads(boards.simulate_board.invoke({"source": demo}))
    assert "demo_board" in {b["name"] for b in told["boards"]}
    placed = json.loads(boards.place_board.invoke({"source": demo, "board": "demo_board"}))
    (one,) = placed["boards"]
    assert one["legal"] and one["better"]
    assert one["after"]["crossings"] < one["before"]["crossings"]
    assert placed["source"] != demo


def test_the_command_itself_answers(client):
    """No board in this program: the real command says so, in its report."""
    r = _until(client, _start(client, "param width: Length = 40mm\n"), "done", timeout=60)
    assert not r["ok"] and r["boards"] == []
    assert any(d["severity"] == "error" for d in r["diagnostics"])


def test_an_order_that_cannot_start_says_so(client, monkeypatch):
    monkeypatch.setattr(ordering, "COMMAND", ("/nowhere/python",))
    r = _until(client, _start(client, "param width: Length = 40mm\n"), "failed", timeout=10)
    assert "/nowhere/python" in r["error"]


def test_what_is_missing_comes_with_how_to_install_it(client):
    for tool in client.get("/api/board/tools").json()["missing"]:
        assert tool["name"] and tool["install"]


# ---- a board to talk to --------------------------------------------------------------------


@pytest.fixture(scope="module")
def robot() -> str:
    return example("demo_board")


@pytest.fixture
def talk(client, robot):
    r = client.post("/api/board/talk", json={"source": robot})
    assert r.status_code == 200, r.text
    yield r.json()
    client.post(f"/api/board/talk/{r.json()['id']}/stop")


def _wait_for(client, talk, seen, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        now = client.get(f"/api/board/talk/{talk['id']}").json()
        if seen(now):
            return now
        time.sleep(0.05)
    raise AssertionError(f"never seen: {now}")


def test_a_virtual_board_moves_its_servos(client, talk):
    about = talk["about"]
    assert about["virtual"] and len(about["servos"]) == 8
    assert about["limits"]["SUPPLY_WRONG"] == {"measure": "SUPPLY", "lowest": 6.5, "highest": 21}
    name = about["servos"][0]["name"]
    r = client.post(f"/api/board/talk/{talk['id']}", json={"aim": {name: 30}, "seconds": 0.2})
    assert r.status_code == 200, r.text
    there = {"on": True, "angle": 30.0}
    # What the board says and what its pins do are not seen at the same instant.
    _wait_for(
        client,
        talk,
        lambda n: n["servos"][name] == there and n["pins"]["servo"][name] > 1500,
    )
    client.post(f"/api/board/talk/{talk['id']}", json={"release": True})
    _wait_for(client, talk, lambda n: not n["servos"][name]["on"])


def test_a_weak_supply_stops_the_servos_until_it_is_cleared(client, talk):
    where = f"/api/board/talk/{talk['id']}"
    servo, healthy = talk["about"]["servos"][0]["name"], talk["now"]["measures"]["SUPPLY"]
    assert client.post(where, json={"aim": {servo: 10}}).status_code == 200
    assert client.post(where, json={"touch": "SUPPLY", "value": 3}).status_code == 200
    now = _wait_for(client, talk, lambda n: "SUPPLY_WRONG" in n["wrong"])
    assert not now["servos"][servo]["on"]
    refused = client.post(where, json={"aim": {servo: 10}})
    assert refused.status_code == 422 and "SUPPLY_WRONG" in refused.json()["detail"]
    client.post(where, json={"touch": "SUPPLY", "value": healthy})
    _wait_for(client, talk, lambda n: not n["now_wrong"])
    assert client.get(where).json()["wrong"] == ["SUPPLY_WRONG"]
    client.post(where, json={"clear": True})
    _wait_for(client, talk, lambda n: not n["wrong"])


def test_what_is_plugged_in_is_found(client, talk):
    where = f"/api/board/talk/{talk['id']}"
    assert talk["about"]["plugs"] == ["QWIIC"] and talk["now"]["found"] == {}
    assert client.post(where, json={"seek": "QWIIC"}).json()["found"] == {"QWIIC": []}
    screen = next(m for m in talk["about"]["modules"] if "écran (SSD1306" in m["often"])
    now = client.post(where, json={"attach": "QWIIC", "address": screen["address"]}).json()
    assert now["found"] == {"QWIIC": [{"address": 0x3C, "often": "un écran (SSD1306, SH1106)"}]}
    assert client.get(where).json()["found"] == now["found"]


@pytest.mark.parametrize(
    "what",
    [
        {"touch": "nothing", "value": 1},
        {"aim": {"nothing": 1}},
        {"seek": "nothing"},
        {"attach": "QWIIC", "address": 300},
        {"jump": True},
        {},
    ],
)
def test_what_a_board_cannot_do_is_refused(client, talk, what):
    assert client.post(f"/api/board/talk/{talk['id']}", json=what).status_code == 422


def test_a_board_that_nobody_asks_about_is_left(client, robot, monkeypatch):
    monkeypatch.setattr(talking, "ALONE", 0.5)
    talk = client.post("/api/board/talk", json={"source": robot}).json()
    deadline = time.time() + 10
    while talk["id"] in talking._TALKS:
        assert time.time() < deadline
        time.sleep(0.1)
    assert client.get(f"/api/board/talk/{talk['id']}").status_code == 404


def test_no_board_to_talk_to(client):
    r = client.post("/api/board/talk", json={"source": "param width: Length = 40mm\n"})
    assert r.status_code == 422 and r.json()["detail"]
    r = client.post("/api/board/talk", json={"port": "/dev/null"})
    assert r.status_code == 422 and "/dev/null" in r.json()["detail"]
