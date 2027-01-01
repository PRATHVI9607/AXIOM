"""Graph API: pagination/filter integrity, function detail, health, jobs, FK cascades."""

from __future__ import annotations

import pytest

from axiom.services.embed_service import vector_tag
from axiom.services.gnn_service import GraphEdge, GraphNode, IntentGraph
from axiom.services.vector_store import VectorStore
from tests.conftest import sql


def _graph(n: int = 30) -> IntentGraph:
    g = IntentGraph()
    for i in range(n):
        g.nodes[f"f{i}"] = GraphNode(
            id=f"f{i}",
            label=f"func_{i}",
            language="python",
            file_path=f"pkg/mod{i % 3}.py",
            start_line=i,
            end_line=i + 2,
            risk_score=round(i / n, 3),
            features={"fan_in": i, "blob": [1, 2], "signals": ["eval", "sql"]},
        )
    for i in range(n - 1):
        g.edges.append(GraphEdge(f"f{i}", f"f{i + 1}", "CALLS", 1.0))
    g.edges.append(GraphEdge("f0", "f5", "DATA_FLOWS_TO", 0.5))
    return g


class _Pid(str):
    """Project id that carries its owner's auth headers."""

    headers: dict[str, str]


@pytest.fixture
def pid(client, make_user, make_project, worker):
    uid, headers = make_user()
    p = _Pid(make_project(headers))
    p.headers = headers
    worker.graphs[p] = _graph()
    return p


def _get(client, pid, qs=""):
    return client.get(f"/api/v1/graph/{pid}{qs}", headers=pid.headers)


def test_page_bounds_422(client, pid):
    for qs in ("?page=0", "?page_size=0", "?page_size=2001", "?min_risk=2"):
        assert _get(client, pid, qs).status_code == 422, qs


def test_pagination_sorted_edges_and_truncation(client, pid):
    seen: set[str] = set()
    for page in (1, 2, 3):
        body = _get(client, pid, f"?page={page}&page_size=10").json()
        ids = [n["id"] for n in body["nodes"]]
        assert ids and not (set(ids) & seen)
        seen |= set(ids)
        assert [n["risk_score"] for n in body["nodes"]] == sorted(
            (n["risk_score"] for n in body["nodes"]), reverse=True
        )
        assert all(e["source"] in ids and e["target"] in ids for e in body["edges"])
        assert body["total_nodes"] == 30 and body["truncated"] is (page < 3)
    assert len(seen) == 30
    assert _get(client, pid, "?page=4&page_size=10").json()["nodes"] == []


def test_filters(client, pid):
    assert all(n["risk_score"] >= 0.5 for n in _get(client, pid, "?min_risk=0.5").json()["nodes"])
    body = _get(client, pid, "?q=func_1").json()
    assert body["total_nodes"] == 11 and all("func_1" in n["label"] for n in body["nodes"])
    assert _get(client, pid, "?q=MOD2.PY").json()["total_nodes"] == 10


def test_no_graph_409(client, make_user, make_project):
    _, h = make_user()
    p = make_project(h)
    for path in (f"/api/v1/graph/{p}", f"/api/v1/graph/{p}/health"):
        r = client.get(path, headers=h)
        assert r.status_code == 409 and r.json()["detail"] == "Project has not been analyzed yet"
    assert client.get(f"/api/v1/graph/{p}").status_code == 401


def test_function_detail(client, pid):
    r = client.get(f"/api/v1/graph/{pid}/function/f3", headers=pid.headers)
    body = r.json()
    assert r.status_code == 200 and body["label"] == "func_3"
    assert [c["id"] for c in body["callers"]] == ["f2"]
    assert [c["id"] for c in body["callees"]] == ["f4"]
    assert body["signals"] == {"fan_in": 3}
    assert body["signal_names"] == ["eval", "sql"] and body["metrics"] == {"fan_in": 3.0}
    assert body["risk_breakdown"] == {} and body["taint"] == {}
    assert client.get(f"/api/v1/graph/{pid}/function/nope", headers=pid.headers).status_code == 404


def test_health_counts_honest_trend(client, pid):
    body = client.get(f"/api/v1/graph/{pid}/health", headers=pid.headers).json()
    assert body["current_score"] == 0.75
    assert body["high_risk_count"] + body["medium_risk_count"] + body["low_risk_count"] == 30
    assert body["high_risk_count"] > 0 and body["trend_7d"] == 0.0 == body["trend_30d"]


def test_analyze_function_codes(client, pid, make_user, make_project, worker):
    h = pid.headers
    ok = client.post(
        "/api/v1/analyze/function", json={"project_id": pid, "function_id": "f1"}, headers=h
    )
    assert ok.status_code == 200 and ok.json()["function_name"] == "func_1"
    unknown = client.post(
        "/api/v1/analyze/function", json={"project_id": pid, "function_id": "zz"}, headers=h
    )
    assert unknown.status_code == 404
    other = make_project(h)
    nograph = client.post(
        "/api/v1/analyze/function", json={"project_id": other, "function_id": "f1"}, headers=h
    )
    assert nograph.status_code == 409


def test_job_lifecycle_done_and_failed(client, pid, worker):
    h = pid.headers
    r = client.post(f"/api/v1/analyze/workspace?project_id={pid}", headers=h)
    job_id = r.json()["job_id"]
    assert len(job_id) == 32
    job = client.get(f"/api/v1/analyze/jobs/{job_id}", headers=h).json()
    assert job["status"] == "done" and job["completed_at"]
    assert worker.calls[0]["full"] is True and worker.calls[0]["job_id"] == job_id
    worker.fail = True
    r = client.post(
        "/api/v1/analyze/file", json={"project_id": pid, "file_path": "app.py"}, headers=h
    )
    job = client.get(f"/api/v1/analyze/jobs/{r.json()['job_id']}", headers=h).json()
    assert job["status"] == "failed" and "boom" in job["error"]
    assert client.get("/api/v1/analyze/jobs/unknown", headers=h).status_code == 404


def test_job_hidden_from_other_users(client, pid, make_user):
    job_id = client.post(f"/api/v1/analyze/workspace?project_id={pid}", headers=pid.headers).json()[
        "job_id"
    ]
    _, other = make_user()
    assert client.get(f"/api/v1/analyze/jobs/{job_id}", headers=other).status_code == 404


def test_delete_cascades_on_sqlite(client, pid, worker):
    h = pid.headers
    client.post(f"/api/v1/analyze/workspace?project_id={pid}", headers=h)
    sql(
        "INSERT INTO patches (id, project_id, pattern, original_code, patched_code, confidence, verified, status)"
        " VALUES ('p1', ?, 'x', 'a', 'b', 0.5, 0, 'pending')",
        pid,
    )
    sql(
        "INSERT INTO graph_snapshots (project_id, version, node_count, edge_count, health, payload)"
        " VALUES (?, 1, 0, 0, 1.0, x'00')",
        pid,
    )
    sql(
        "INSERT INTO api_keys (id, user_id, project_id, key_hash, name) SELECT 'k1', owner_id, id, 'h', 'n' FROM projects"
    )
    assert client.delete(f"/api/v1/projects/{pid}", headers=h).status_code == 204
    for table in ("patches", "analysis_jobs", "graph_snapshots", "api_keys"):
        assert sql(f"SELECT COUNT(*) FROM {table}")[0][0] == 0, table
    assert worker.dropped == [pid]


def test_migrations_upgrade_to_head_with_cascades(tmp_path, monkeypatch):
    """Alembic head applies cleanly on SQLite and installs the cascade rules."""
    import sqlite3
    from contextlib import closing

    from alembic import command
    from alembic.config import Config

    from axiom.core.config import environment_settings

    db = tmp_path / "mig.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db}")
    environment_settings.cache_clear()
    cfg = Config("alembic.ini")
    cfg.set_main_option("path_separator", "os")
    command.upgrade(cfg, "head")
    with closing(sqlite3.connect(db)) as con:
        rules = {(r[2], r[3]): r[6] for r in con.execute("PRAGMA foreign_key_list(patches)")}
    assert rules[("projects", "project_id")] == "CASCADE"
    assert rules[("functions", "function_id")] == "SET NULL"
    command.downgrade(cfg, "0002_graph_snapshots")
    environment_settings.cache_clear()


def test_test_files_hidden_from_graph_and_health_by_default(
    client, make_user, make_project, worker
):
    """Fixture code must not crowd the risk list or drag the health score (matches `axiom check`)."""
    from axiom.services.ast_service import ParsedFunction, function_id
    from axiom.services.gnn_service import get_gnn

    def pf(name: str, file: str, src: str) -> ParsedFunction:
        return ParsedFunction(
            id=function_id(file, name, 0), file_path=file, language="python", function_name=name,
            start_line=1, end_line=3, source_text=src, qualified_name=name,
        )  # fmt: skip

    fns = [
        pf("ok", "/p/app.py", "def ok():\n    return 1\n"),
        pf("t", "/p/tests/test_x.py", "def t(request):\n    os.system(request.args['c'])\n"),
    ]
    _, headers = make_user()
    pid = make_project(headers)
    worker.graphs[pid] = get_gnn().build_graph(fns, is_test=lambda f: "/tests/" in f)
    default = client.get(f"/api/v1/graph/{pid}", headers=headers).json()
    assert [n["label"] for n in default["nodes"]] == ["ok"]
    full = client.get(f"/api/v1/graph/{pid}?include_tests=true", headers=headers).json()
    assert {n["label"]: n["test"] for n in full["nodes"]} == {"ok": False, "t": True}
    health = client.get(f"/api/v1/graph/{pid}/health", headers=headers).json()
    assert health["high_risk_count"] == 0
    real = get_gnn().codebase_health(worker.graphs[pid])  # the fake worker stubs the score
    assert real > 0.9 > get_gnn().codebase_health(get_gnn().build_graph(fns))


def test_function_detail_risk_breakdown_and_taint(client, pid, worker):
    worker.graphs[pid].nodes["f3"].features.update(
        risk_breakdown={"sql": 0.4, "complexity": 0.1}, taint={"query": "sql"}
    )
    body = client.get(f"/api/v1/graph/{pid}/function/f3", headers=pid.headers).json()
    assert body["risk_breakdown"] == {"sql": 0.4, "complexity": 0.1}
    assert body["taint"] == {"query": "sql"}


class _FakeStore:
    def __init__(self, hits=None, fail=False, semantic=True):
        self.hits, self.fail, self.semantic = hits or [], fail, semantic

    def similar(self, project_id, function_id, top_k):
        if self.fail:
            raise RuntimeError("down")
        return self.hits, self.semantic


def _sim(client, pid, fn="f3", qs=""):
    return client.get(f"/api/v1/graph/{pid}/function/{fn}/similar{qs}", headers=pid.headers)


def test_similar_happy_path_filters_self_and_stale(client, pid, worker):
    worker.store = _FakeStore(
        [
            {"function_id": "f3", "distance": 0.0, "metadata": {}},
            {"function_id": "gone", "distance": 0.01, "metadata": {}},
            {"function_id": "f7", "distance": 0.05, "metadata": {}},
            {"function_id": "f9", "distance": 0.2, "metadata": {}},
        ]
    )
    r = _sim(client, pid, qs="?k=1")
    assert r.status_code == 200
    assert r.json()["semantic"] is True
    body = r.json()["results"]
    assert [b["function_id"] for b in body] == ["f7"]
    assert body[0]["similarity"] == 0.95 and body[0]["label"] == "func_7"
    assert {"file_path", "start_line", "risk_score"} <= set(body[0])


def test_similar_empty_when_store_unavailable(client, pid, worker):
    worker.store = _FakeStore(fail=True)
    assert _sim(client, pid).json() == {"semantic": False, "results": []}
    worker.store = _FakeStore()
    assert _sim(client, pid).json() == {"semantic": True, "results": []}


@pytest.mark.parametrize("provider, semantic", [("local", False), ("ollama", True)])
def test_similar_says_when_neighbours_only_share_words(
    client, pid, worker, set_env, provider, semantic
):
    set_env(AXIOM_EMBED_PROVIDER=provider)
    store = VectorStore(memory_only=True)
    for function_id in ("f3", "f7"):
        store.upsert(pid, function_id, [1.0, 0.0], {}, vector_tag(store.settings))
    worker.store = store
    body = _sim(client, pid).json()
    assert body["semantic"] is semantic
    assert [r["function_id"] for r in body["results"]] == ["f7"]


def test_similar_errors(client, pid, worker, make_user, make_project):
    worker.store = _FakeStore()
    assert _sim(client, pid, qs="?k=0").status_code == 422
    assert _sim(client, pid, qs="?k=21").status_code == 422
    assert _sim(client, pid, fn="nope").status_code == 404
    assert client.get(f"/api/v1/graph/{pid}/function/f3/similar").status_code == 401
    _, other = make_user()
    r = client.get(f"/api/v1/graph/{pid}/function/f3/similar", headers=other)
    assert r.status_code == 404
    mine = make_project(pid.headers)
    assert (
        client.get(f"/api/v1/graph/{mine}/function/f3/similar", headers=pid.headers).status_code
        == 409
    )


def test_edge_types_filter(client, pid, worker):
    assert {e["type"] for e in _get(client, pid, "?page_size=2000").json()["edges"]} == {"CALLS"}
    both = _get(client, pid, "?page_size=2000&edge_types=calls,data_flows_to").json()["edges"]
    assert {e["type"] for e in both} == {"CALLS", "DATA_FLOWS_TO"}


@pytest.mark.parametrize("route", ["", "/subgraph"])
def test_edge_types_rejects_unknown_and_checks_auth_first(client, pid, worker, route):
    url = f"/api/v1/graph/{pid}{route}"
    assert client.get(f"{url}?edge_types=REF", headers=pid.headers).status_code == 200
    bad = client.get(f"{url}?edge_types=CALLS,similar", headers=pid.headers)
    assert bad.status_code == 422
    assert "SIMILAR" in bad.json()["detail"]
    assert client.get(f"{url}?edge_types=similar").status_code == 401
