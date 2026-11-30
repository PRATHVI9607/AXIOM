"""Health trends: 7/30-day deltas from health_history, 120-point downsampling, /ready mode."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from axiom.core import database
from axiom.services.gnn_service import GraphNode, IntentGraph
from tests.conftest import PG_URL, sql


@pytest.fixture
def pid(client, make_user, make_project, worker):
    _, headers = make_user()
    p = make_project(headers)
    g = IntentGraph()
    g.nodes["f"] = GraphNode(id="f", label="f", language="python", risk_score=0.8, file_path="a.py")
    worker.graphs[p] = g  # FakeWorker health is a constant 0.75
    return p, headers


def seed(pid: str, age: timedelta, score: float, version: int = 1) -> None:
    at = datetime.now(UTC) - age
    # asyncpg needs a datetime; sqlite3's datetime adapter is deprecated, so give it text.
    ts: datetime | str = at if PG_URL else at.strftime("%Y-%m-%d %H:%M:%S")
    sql(
        "INSERT INTO health_history (project_id, version, score, high, medium, low, created_at)"
        " VALUES (?,?,?,0,0,0,?)",
        pid,
        version,
        score,
        ts,
    )


def get(client, pid, headers) -> dict:
    return client.get(f"/api/v1/graph/{pid}/health", headers=headers).json()


def test_no_history_is_zero(client, pid):
    body = get(client, *pid)
    assert body["trend_7d"] == 0.0 == body["trend_30d"] and body["history"] == []


def test_deltas_use_latest_row_before_cutoff(client, pid):
    p, h = pid
    seed(p, timedelta(days=40), 0.5, 1)  # before the 30d cutoff
    seed(p, timedelta(days=10), 0.6, 2)  # latest before 7d cutoff
    seed(p, timedelta(days=2), 0.7, 3)
    body = get(client, p, h)
    assert body["trend_7d"] == pytest.approx(0.15)
    assert body["trend_30d"] == pytest.approx(0.25)
    assert [x["version"] for x in body["history"]] == [2, 3]  # last 30 days only


def test_deltas_fall_back_to_oldest_in_window(client, pid):
    p, h = pid
    seed(p, timedelta(days=3), 0.65, 1)
    seed(p, timedelta(days=1), 0.7, 2)
    body = get(client, p, h)
    assert body["trend_7d"] == pytest.approx(0.10) == pytest.approx(body["trend_30d"])


def test_history_downsampled_keeps_endpoints(client, pid):
    p, h = pid
    for i in range(300):
        seed(p, timedelta(days=29, hours=-i * 2 // 25), 0.5, i + 1)  # oldest first, spread out
    hist = get(client, p, h)["history"]
    assert len(hist) == 120
    versions = [x["version"] for x in hist]
    assert versions[0] == 1 and versions[-1] == 300 and versions == sorted(versions)


def test_ready_reports_mode(client):
    mode = client.get("/ready").json()["mode"]
    assert mode == ("multi-replica-safe" if database.is_postgres() else "single-process")
