"""Sign-in: accounts added by hand, JWT on every route, no public sign-up."""

from datetime import timedelta

import jwt
import pytest
from fastapi.testclient import TestClient

from studio_api import auth
from studio_api.main import create_app

PASSWORD = "correct horse battery"


@pytest.fixture
def settings(tmp_path) -> auth.Settings:
    s = auth.Settings(enabled=True, users_file=tmp_path / "users.json", secret="k" * 48)
    auth.UserStore(s.users_file).add("alice", PASSWORD, role="admin")
    return s


@pytest.fixture
def app_client(settings) -> TestClient:
    return TestClient(create_app(auth_settings=settings))


def login(client: TestClient, name: str = "alice", password: str = PASSWORD):
    return client.post("/api/auth/login", json={"name": name, "password": password})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_password_hash_is_salted_and_checks():
    a, b = auth.hash_password(PASSWORD), auth.hash_password(PASSWORD)
    assert a != b and PASSWORD not in a
    assert auth.verify_password(PASSWORD, a) and not auth.verify_password("nope", a)
    assert not auth.verify_password(PASSWORD, "garbage")


def test_routes_need_a_token(app_client):
    assert app_client.get("/api/health").json()["auth"] is True
    r = app_client.get("/api/examples")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert app_client.post("/api/check", json={"source": ""}).status_code == 401
    assert app_client.get("/api/auth/me").status_code == 401
    assert app_client.get("/openapi.json").status_code == 404


def test_login_gives_a_token_that_opens_the_routes(app_client):
    r = login(app_client)
    assert r.status_code == 200
    body = r.json()
    assert body["user"] == {"name": "alice", "role": "admin"}
    headers = bearer(body["token"])
    assert app_client.get("/api/examples", headers=headers).status_code == 200
    assert app_client.get("/api/auth/me", headers=headers).json()["user"]["name"] == "alice"


def test_wrong_password_and_unknown_name_say_the_same(app_client):
    a, b = login(app_client, password="wrong password"), login(app_client, name="nobody")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_repeated_failures_are_throttled(app_client):
    for _ in range(auth.MAX_FAILURES):
        assert login(app_client, password="wrong password").status_code == 401
    r = login(app_client)  # even the right password waits
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0


def test_forged_and_expired_tokens_are_refused(app_client, settings):
    claims = {"sub": "alice", "role": "admin", "ver": 1, "exp": 4102444800}
    forged = jwt.encode(claims, "another key" * 4, algorithm="HS256")
    assert app_client.get("/api/examples", headers=bearer(forged)).status_code == 401
    none_alg = jwt.encode(claims, None, algorithm="none")
    assert app_client.get("/api/examples", headers=bearer(none_alg)).status_code == 401
    expired = auth.Authenticator(
        auth.Settings(True, settings.users_file, settings.secret, timedelta(seconds=-1))
    ).issue(auth.UserStore(settings.users_file).get("alice"))
    r = app_client.get("/api/examples", headers=bearer(expired))
    assert r.status_code == 401 and "expirée" in r.json()["detail"]


def test_password_change_and_removal_end_sessions(app_client, settings):
    token = login(app_client).json()["token"]
    store = auth.UserStore(settings.users_file)
    store.set_password("alice", "another long password")
    assert app_client.get("/api/examples", headers=bearer(token)).status_code == 401
    token = login(app_client, password="another long password").json()["token"]
    store.add("guest", PASSWORD)
    store.remove("alice")
    assert app_client.get("/api/examples", headers=bearer(token)).status_code == 401


def test_there_is_no_sign_up_route(app_client):
    token = login(app_client).json()["token"]
    for path in ("/api/auth/register", "/api/auth/signup", "/api/auth/users"):
        assert app_client.post(path, json={}, headers=bearer(token)).status_code in {404, 405}


def test_sign_in_off_leaves_the_studio_open(tmp_path):
    client = TestClient(create_app(auth_settings=auth.Settings(False, tmp_path / "u.json")))
    assert client.get("/api/examples").status_code == 200
    assert client.get("/api/auth/me").json() == {"auth": False, "user": None}
    assert login(client).status_code == 404


def test_signing_key_is_made_once_and_kept_private(tmp_path):
    a = auth.Authenticator(auth.Settings(True, tmp_path / "users.json"))
    key = a.secret
    assert (tmp_path / "jwt-secret").stat().st_mode & 0o077 == 0
    assert auth.Authenticator(auth.Settings(True, tmp_path / "users.json")).secret == key


def test_cli_adds_lists_and_removes_accounts(tmp_path, monkeypatch, capsys):
    f = str(tmp_path / "users.json")
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(PASSWORD + "\n"))
    assert auth.cli(["--file", f, "add", "alice", "--role", "admin", "--password-stdin"]) == 0
    assert (tmp_path / "users.json").stat().st_mode & 0o077 == 0
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("short\n"))
    assert auth.cli(["--file", f, "add", "bob", "--password-stdin"]) == 1
    assert auth.cli(["--file", f, "list"]) == 0
    assert "alice\tadmin" in capsys.readouterr().out
    assert auth.cli(["--file", f, "remove", "alice"]) == 0
    assert auth.cli(["--file", f, "remove", "alice"]) == 1


def test_server_refuses_to_listen_openly_without_sign_in(monkeypatch):
    from studio_api import main

    monkeypatch.setenv("PTAHCAD_AUTH", "off")
    monkeypatch.setenv("PTAHCAD_HOST", "0.0.0.0")
    with pytest.raises(SystemExit, match="PTAHCAD_AUTH=off"):
        main.run()


def test_first_admin_comes_from_the_environment_once(tmp_path, monkeypatch):
    s = auth.Settings(True, tmp_path / "users.json", "k" * 48)
    monkeypatch.setenv("PTAHCAD_ADMIN_NAME", "alice")
    monkeypatch.setenv("PTAHCAD_ADMIN_PASSWORD", PASSWORD)
    client = TestClient(create_app(auth_settings=s))
    assert login(client).json()["user"]["role"] == "admin"
    auth.UserStore(s.users_file).set_password("alice", "changed by hand later")
    client = TestClient(create_app(auth_settings=s))  # a restart keeps the new password
    assert login(client).status_code == 401
    assert login(client, password="changed by hand later").status_code == 200
