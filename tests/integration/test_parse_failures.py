"""Files the analysis could not read or parse are reported in the job result and live messages."""

from __future__ import annotations

import uuid

from axiom.core import database
from axiom.core.websocket import manager
from axiom.models.db_models import Project
from axiom.services.ast_service import ParseError
from axiom.workers.analysis_worker import AnalysisWorker


async def test_worker_reports_files_it_could_not_parse(tmp_path, monkeypatch):
    pid = f"pf-{uuid.uuid4().hex[:8]}"
    async with database.AsyncSessionLocal() as db:
        db.add(Project(id=pid, name=pid, root_path=str(tmp_path), languages=[]))
        await db.commit()
    for name in ("good.py", "bad.py"):
        (tmp_path / name).write_text("def f():\n    return 1\n")
    worker = AnalysisWorker()
    real = worker.parser.parse_file

    def parse(path, source=None):
        if path.endswith("bad.py"):
            raise ParseError("grammar bug")
        return real(path, source)

    sent: list[dict] = []

    async def broadcast(_project_id, message):
        sent.append(message)

    monkeypatch.setattr(worker.parser, "parse_file", parse)
    monkeypatch.setattr(manager, "broadcast", broadcast)
    failed: list[str] = []
    paths = [str(tmp_path / "good.py"), str(tmp_path / "bad.py")]
    await worker.analyze_paths(pid, paths, root=str(tmp_path), full=True, failed=failed)
    assert failed == ["bad.py"]
    by_kind = {(m["type"], m.get("stage")): m for m in sent}
    assert by_kind["analysis_progress", "parse"]["failed_files"] == ["bad.py"]
    assert by_kind["health_update", None]["failed_files"] == ["bad.py"]


def test_job_result_lists_files_that_failed(
    client, auth_headers, make_project, project_dir, worker
):
    pid = make_project(auth_headers)
    real = worker.analyze_paths

    async def analyze(project_id, paths, **kwargs):
        kwargs["failed"].append("app.py")
        return await real(project_id, paths, **kwargs)

    worker.analyze_paths = analyze
    res = client.post(
        "/api/v1/analyze/file",
        json={"project_id": pid, "file_path": "app.py"},
        headers=auth_headers,
    )
    job = client.get(f"/api/v1/analyze/jobs/{res.json()['job_id']}", headers=auth_headers).json()
    assert job["status"] == "done"
    assert job["result"]["failed_files"] == ["app.py"]
