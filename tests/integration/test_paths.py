"""Path confinement: project roots and file paths cannot reach outside the project."""

from __future__ import annotations

import pytest

from axiom.services.patch_service import PatchGenerator


@pytest.fixture
def pid(make_project, auth_headers):
    return make_project(auth_headers)


@pytest.mark.parametrize("bad", ["/", "relative/dir", "/definitely/not/here"])
def test_project_root_validation(client, auth_headers, bad):
    r = client.post("/api/v1/projects", json={"name": "x", "root_path": bad}, headers=auth_headers)
    assert r.status_code == 400


def test_project_root_must_be_directory(client, auth_headers, project_dir):
    r = client.post(
        "/api/v1/projects",
        json={"name": "x", "root_path": str(project_dir / "app.py")},
        headers=auth_headers,
    )
    assert r.status_code == 400


def test_allowed_roots_enforced(client, auth_headers, set_env, project_dir, tmp_path):
    set_env(AXIOM_ALLOWED_ROOTS=str(tmp_path / "elsewhere"))
    r = client.post(
        "/api/v1/projects", json={"name": "x", "root_path": str(project_dir)}, headers=auth_headers
    )
    assert r.status_code == 400
    set_env(AXIOM_ALLOWED_ROOTS=str(project_dir.parent))
    r = client.post(
        "/api/v1/projects", json={"name": "x", "root_path": str(project_dir)}, headers=auth_headers
    )
    assert r.status_code == 201


def _escape_paths(project_dir, tmp_path):
    secret = tmp_path / "secret.py"
    secret.write_text("x = 1\n")
    (project_dir / "link.py").symlink_to(secret)
    return ["/etc/passwd", "../../etc/passwd", "../secret.py", str(secret), "link.py"]


def test_generate_rejects_escapes(client, auth_headers, pid, project_dir, tmp_path):
    for bad in _escape_paths(project_dir, tmp_path):
        r = client.post(
            f"/api/v1/patches/{pid}/generate", json={"file_path": bad}, headers=auth_headers
        )
        assert r.status_code == 400, bad


def test_analyze_file_rejects_escapes(client, auth_headers, pid, project_dir, tmp_path, worker):
    for bad in _escape_paths(project_dir, tmp_path):
        r = client.post(
            "/api/v1/analyze/file",
            json={"project_id": pid, "file_path": bad},
            headers=auth_headers,
        )
        assert r.status_code == 400, bad
    assert worker.calls == []


def test_unsupported_and_missing_file(client, auth_headers, pid, project_dir):
    (project_dir / "notes.txt").write_text("hi")
    url = f"/api/v1/patches/{pid}/generate"
    assert (
        client.post(url, json={"file_path": "notes.txt"}, headers=auth_headers).status_code == 400
    )
    assert client.post(url, json={"file_path": "nope.py"}, headers=auth_headers).status_code == 404


def test_generate_stores_location_and_diff(client, auth_headers, pid, monkeypatch):
    real = PatchGenerator()
    from axiom.api import patches

    monkeypatch.setattr(patches, "get_patch_generator", lambda: real)
    r = client.post(
        f"/api/v1/patches/{pid}/generate", json={"file_path": "app.py"}, headers=auth_headers
    )
    assert r.status_code == 200, r.text
    found = [p for p in r.json() if p["pattern"] == "sql_injection"]
    assert found and found[0]["file_path"].endswith("app.py")
    listed = client.get(f"/api/v1/patches/{pid}?page=1&page_size=10", headers=auth_headers).json()
    assert {p["patch_id"] for p in listed} >= {p["patch_id"] for p in found}
    assert found[0]["line"] and found[0]["diff"]


def test_patch_source_round_trips(client, auth_headers, pid, monkeypatch):
    """Template vs LLM provenance is stored and returned by generate and list."""
    from axiom.api import patches
    from axiom.services.patch_service import PatchCandidate

    class Fake:
        def generate(self, code, **kw):
            return [
                PatchCandidate("sql_injection", "a", "b", 0.9, source="llm"),
                PatchCandidate("path_traversal", "a", "b", 0.9),
            ]

    monkeypatch.setattr(patches, "get_patch_generator", lambda: Fake())
    r = client.post(
        f"/api/v1/patches/{pid}/generate", json={"file_path": "app.py"}, headers=auth_headers
    )
    assert [p["source"] for p in r.json()] == ["llm", "template"]
    listed = client.get(f"/api/v1/patches/{pid}", headers=auth_headers).json()
    assert {p["source"] for p in listed} == {"llm", "template"}
