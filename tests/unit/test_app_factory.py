"""`create_app(settings)`: CORS and Host checks follow the settings it is given."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from axiom.core.config import Settings
from axiom.main import create_app


def _client(**env):
    return TestClient(create_app(Settings(_env_file=None, **env)), base_url="http://127.0.0.1")


@pytest.mark.parametrize(
    ("host", "status"),
    [("axiom.example.com", 200), ("127.0.0.1", 200), ("evil.example", 400), ("localhost", 400)],
)
def test_only_configured_hosts_are_served(host, status):
    c = _client(AXIOM_ALLOWED_HOSTS="127.0.0.1", AXIOM_BASE_URL="https://axiom.example.com")
    assert c.get("/", headers={"host": host}).status_code == status


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [("https://ui.example.com", True), ("https://evil.example", False), ("null", False)],
)
def test_only_the_configured_frontend_may_read_responses(origin, allowed):
    c = _client(AXIOM_FRONTEND_URL="https://ui.example.com", AXIOM_ALLOWED_HOSTS="127.0.0.1")
    headers = {"Origin": origin, "Access-Control-Request-Method": "POST"}
    for r in (c.get("/", headers=headers), c.options("/api/v1/projects", headers=headers)):
        assert r.headers.get("access-control-allow-origin") == (origin if allowed else None)
        assert "access-control-allow-credentials" not in r.headers


def test_two_apps_do_not_share_settings():
    a, b = _client(AXIOM_ALLOWED_HOSTS="a.example"), _client(AXIOM_ALLOWED_HOSTS="b.example")
    assert a.get("/", headers={"host": "a.example"}).status_code == 200
    assert b.get("/", headers={"host": "a.example"}).status_code == 400
