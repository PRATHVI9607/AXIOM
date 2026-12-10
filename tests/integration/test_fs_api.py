"""Folder browser endpoint: confinement, filtering, auth."""

from __future__ import annotations


def _get(client, headers, path=None):
    return client.get("/api/v1/fs/dirs", params={"path": path} if path else {}, headers=headers)


def test_lists_dirs_only_sorted_and_filtered(client, make_user, set_env, tmp_path):
    root = tmp_path.resolve()
    for d in ("beta", "Alpha", ".hidden", "node_modules", ".git", "__pycache__", ".venv", "venv"):
        (root / d).mkdir()
    (root / "file.txt").write_text("x")
    outside = tmp_path.parent / f"{tmp_path.name}_out"
    outside.mkdir()
    (root / "escape").symlink_to(outside)
    (root / "inside").symlink_to(root / "beta")
    set_env(AXIOM_ALLOWED_ROOTS=str(root))
    _, h = make_user()
    r = _get(client, h)
    assert r.status_code == 200
    body = r.json()
    assert body["path"] == str(root) and body["parent"] is None and body["roots"] == [str(root)]
    assert [d["name"] for d in body["dirs"]] == ["Alpha", "beta", "inside"]
    assert body["dirs"][0] == {"name": "Alpha", "path": str(root / "Alpha")}
    sub = _get(client, h, str(root / "beta")).json()
    assert sub["parent"] == str(root) and sub["dirs"] == []


def test_outside_root_403(client, make_user, set_env, tmp_path):
    set_env(AXIOM_ALLOWED_ROOTS=str(tmp_path))
    _, h = make_user()
    assert _get(client, h, str(tmp_path.parent)).status_code == 403
    assert _get(client, h, str(tmp_path / ".." / "..")).status_code == 403


def test_bad_input(client, make_user, set_env, tmp_path):
    set_env(AXIOM_ALLOWED_ROOTS=str(tmp_path))
    _, h = make_user()
    (tmp_path / "f.txt").write_text("x")
    assert _get(client, h, str(tmp_path / "f.txt")).status_code == 400
    assert _get(client, h, str(tmp_path / "missing")).status_code == 400
    assert _get(client, h, "relative/dir").status_code == 400
    assert _get(client, h, "/" + "a" * 5000).status_code == 422


def test_requires_auth(client):
    assert client.get("/api/v1/fs/dirs").status_code == 401
