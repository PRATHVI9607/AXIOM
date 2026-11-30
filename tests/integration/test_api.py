"""Integration tests for API basics: health/ready, auth guards, project lifecycle, local mode."""

from __future__ import annotations

from axiom import __version__
from axiom.api import health
from axiom.core.config import get_settings
from axiom.services.ebpf_service import EbpfTracerClient


def test_health_ok(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["version"] == __version__
    assert body["status"] == "ok"
    assert body["ebpf_available"] is False  # eBPF disabled in tests


def test_health_ebpf_false_when_daemon_down(client, set_env, monkeypatch):
    set_env(AXIOM_EBPF_ENABLED="true", AXIOM_EBPF_TRACER_PORT="59999")
    monkeypatch.setattr(health, "get_tracer", lambda: EbpfTracerClient(get_settings()))
    assert client.get("/health").json()["ebpf_available"] is False


def test_ready_ok_and_503_when_db_down(client, monkeypatch):
    assert client.get("/ready").json()["ready"] is True

    async def down() -> bool:
        return False

    monkeypatch.setattr(health.database, "ping", down)
    r = client.get("/ready")
    assert r.status_code == 503 and r.json()["database"] is False


def test_root_and_metrics(client):
    assert client.get("/").json()["name"] == "AXIOM"
    assert client.get("/metrics").json() == {"axiom_up": "1"}


def test_projects_require_auth(client):
    assert client.get("/api/v1/projects").status_code == 401


def test_bad_token_rejected(client):
    r = client.get("/api/v1/projects", headers={"Authorization": "Bearer not-a-jwt"})
    assert r.status_code == 401


def test_token_for_deleted_user_rejected(client):
    from axiom.core.security import create_access_token

    token, _ = create_access_token("user:ghost")
    r = client.get("/api/v1/projects", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_project_crud_roundtrip(client, auth_headers, project_dir, worker):
    created = client.post(
        "/api/v1/projects",
        json={"name": "demo", "root_path": str(project_dir), "languages": ["python"]},
        headers=auth_headers,
    )
    assert created.status_code == 201
    pid = created.json()["id"]
    assert any(p["id"] == pid for p in client.get("/api/v1/projects", headers=auth_headers).json())
    got = client.get(f"/api/v1/projects/{pid}", headers=auth_headers)
    assert got.status_code == 200 and got.json()["name"] == "demo"
    assert client.delete(f"/api/v1/projects/{pid}", headers=auth_headers).status_code == 204
    assert client.get(f"/api/v1/projects/{pid}", headers=auth_headers).status_code == 404
    assert worker.dropped == [pid]


def test_local_mode_me_and_projects(client, set_env, project_dir):
    set_env(AXIOM_AUTH_REQUIRED="false")
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["id"] == "local" and me.json()["role"] == "admin"
    r = client.post("/api/v1/projects", json={"name": "p", "root_path": str(project_dir)})
    assert r.status_code == 201
    assert [p["id"] for p in client.get("/api/v1/projects").json()] == [r.json()["id"]]
