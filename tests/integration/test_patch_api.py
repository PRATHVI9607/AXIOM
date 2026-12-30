"""Patch generate API: row dedup by content hash, owner-checked fetch, BOM files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

SOURCE = (
    "import hashlib\n\n\ndef a(d):\n    return hashlib.md5(d).hexdigest()\n\n\n"
    "def b(d):\n    return hashlib.md5(d).hexdigest()\n"
)


@pytest.fixture
def pid(make_project, auth_headers):
    return make_project(auth_headers)


def _generate(client: Any, headers: dict[str, str], pid: str, name: str = "w.py") -> list[dict]:
    res = client.post(f"/api/v1/patches/{pid}/generate", json={"file_path": name}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def test_generate_reuses_rows_for_unchanged_content(client, auth_headers, pid, project_dir):
    (project_dir / "w.py").write_text(SOURCE)
    first = _generate(client, auth_headers, pid)
    assert len({p["patch_id"] for p in first}) == 2
    client.post(f"/api/v1/patches/{pid}/{first[0]['patch_id']}/reject", headers=auth_headers)
    second = _generate(client, auth_headers, pid)
    assert [p["patch_id"] for p in second] == [p["patch_id"] for p in first]
    assert second[0]["status"] == "rejected"
    assert len(client.get(f"/api/v1/patches/{pid}", headers=auth_headers).json()) == 2

    (project_dir / "w.py").write_text(SOURCE + "\n# edited\n")
    third = _generate(client, auth_headers, pid)
    assert not {p["patch_id"] for p in third} & {p["patch_id"] for p in first}


def test_generate_and_fetch_require_auth_and_ownership(
    client, auth_headers, make_user, pid, project_dir
):
    other_headers = make_user("developer")[1]
    (project_dir / "w.py").write_text(SOURCE)
    patch_id = _generate(client, auth_headers, pid)[0]["patch_id"]
    url = f"/api/v1/patches/{pid}"
    assert client.post(f"{url}/generate", json={"file_path": "w.py"}).status_code == 401
    assert client.get(f"{url}/{patch_id}").status_code == 401
    assert client.get(f"{url}/{patch_id}", headers=auth_headers).status_code == 200
    assert client.get(f"{url}/{patch_id}", headers=other_headers).status_code == 404


def test_generate_rejects_bad_input(client, auth_headers, pid):
    url = f"/api/v1/patches/{pid}/generate"
    assert client.post(url, json={}, headers=auth_headers).status_code == 422
    assert client.post(url, json={"file_path": "../x.py"}, headers=auth_headers).status_code == 400


def test_bom_file_is_patched_and_diff_applies_to_disk_bytes(client, auth_headers, pid, project_dir):
    path: Path = project_dir / "w.py"
    one = "import hashlib\ndef a(d):\n    return hashlib.md5(d).hexdigest()\n"
    path.write_text("\ufeff" + one, encoding="utf-8")
    patches = _generate(client, auth_headers, pid)
    assert patches and all(p["verified"] for p in patches)
    old_first = path.read_text(encoding="utf-8").split("\n")[0]
    for p in patches:
        # A hunk touching line 1 must carry the BOM that is on disk.
        if "@@ -1" in p["diff"]:
            body = p["diff"].split("@@\n", 1)[1]
            removed_or_kept = [r[1:] for r in body.split("\n") if r[:1] in (" ", "-")]
            assert removed_or_kept[0] == old_first
    assert any("@@ -1" in p["diff"] for p in patches)
