from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio_api.main import create_app

EXAMPLES = Path(__file__).resolve().parents[2] / "compiler" / "examples"


def example(name: str) -> str:
    return (EXAMPLES / f"{name}.ptah").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _studio_without_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """The route tests run without sign-in; test_auth.py turns it on."""
    monkeypatch.setenv("PTAHCAD_AUTH", "off")


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def scrambled(source: str) -> str:
    """The demonstration board with three of its small parts thrown into a corner: a placement
    has something to improve."""
    import re

    for ref, where in (("C16", "(20mm, -22mm)"), ("C17", "(-20mm, 20mm)"), ("R8", "(22mm, 22mm)")):
        source = re.sub(rf'("{ref}", )\([^)]*\)', lambda m, w=where: m.group(1) + w, source)
    return source
