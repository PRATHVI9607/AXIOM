"""Runtime (eBPF) endpoint: tracer status, per-function features, auth and input checks."""

from __future__ import annotations

import pytest

from axiom.services.gnn_service import GraphNode, IntentGraph

RUNTIME = {
    "syscall_count": 7,
    "syscall_hist": {"file": 5, "net": 2},
    "file_access_count": 4,
    "net_connect_count": 2,
    "spawn_count": 1,
    "priv_esc_count": 0,
    "top_paths": ["/etc/hosts"],
    "open_paths": ["/etc/hosts"],
}


def _graph() -> IntentGraph:
    g = IntentGraph()
    for fid, features in (("app.py::run", RUNTIME), ("lib.py::idle", {"loc": 3})):
        g.nodes[fid] = GraphNode(
            id=fid,
            label=fid.split("::")[1],
            language="python",
            file_path=fid.split("::")[0],
            start_line=1,
            end_line=3,
            features=dict(features),
        )
    return g


@pytest.fixture
def analyzed(make_user, make_project, worker):
    def _make(role: str = "developer") -> tuple[str, dict[str, str]]:
        _, headers = make_user(role)
        pid = make_project(headers)
        worker.graphs[pid] = _graph()
        return pid, headers

    return _make


def test_runtime_lists_only_traced_functions(client, analyzed):
    pid, headers = analyzed("admin")
    body = client.get(f"/api/v1/graph/{pid}/runtime", headers=headers).json()
    assert body["tracer"] == {"enabled": False, "connected": False}
    [fn] = body["functions"]
    assert fn["function_id"] == "app.py::run" and fn["syscall_count"] == 7
    assert fn["categories"] == {"file": 5, "net": 2} and fn["top_paths"] == ["/etc/hosts"]


def test_runtime_hides_paths_from_non_admins(client, analyzed):
    pid, headers = analyzed()
    body = client.get(f"/api/v1/graph/{pid}/runtime", headers=headers).json()
    assert body["functions"][0]["top_paths"] == []


def test_runtime_one_function_and_bad_input(client, analyzed):
    pid, headers = analyzed()

    def get(fid: str):
        url = f"/api/v1/graph/{pid}/runtime"
        return client.get(url, headers=headers, params={"function_id": fid})

    assert len(get("app.py::run").json()["functions"]) == 1
    assert get("lib.py::idle").json()["functions"] == []
    assert get("nope").status_code == 404
    assert get("").status_code == 422
    assert get("x" * 2001).status_code == 422


def test_runtime_without_analysis_still_reports_status(client, make_user, make_project):
    _, headers = make_user()
    pid = make_project(headers)
    body = client.get(f"/api/v1/graph/{pid}/runtime", headers=headers).json()
    assert body["functions"] == [] and "connected" in body["tracer"]


def test_runtime_auth(client, analyzed, make_user, set_env):
    pid, _ = analyzed()
    _, other = make_user()
    assert client.get(f"/api/v1/graph/{pid}/runtime", headers=other).status_code == 404
    set_env(AXIOM_AUTH_REQUIRED="true")
    assert client.get(f"/api/v1/graph/{pid}/runtime").status_code == 401


@pytest.mark.parametrize(
    "bad", ["12", None, float("nan"), float("inf"), [], {}, True, 10**400, -(10**400)]
)
def test_malformed_tracer_counters_count_as_zero(client, analyzed, worker, bad):
    """Features come from a separate process and a stored snapshot; none may cause a 500."""
    pid, headers = analyzed()
    features = worker.graphs[pid].nodes["app.py::run"].features
    counters = [k for k in RUNTIME if k.endswith("_count")]
    features.update(dict.fromkeys(counters, bad), syscall_hist={"file": bad, "net": 2}, loc=bad)
    r = client.get(f"/api/v1/graph/{pid}/runtime", headers=headers)
    assert r.status_code == 200, r.text
    row = r.json()["functions"][0]
    assert [row[c] for c in counters] == [0] * len(counters)
    assert row["categories"] == {"net": 2}
    for path in ("", "/overview", "/function/app.py::run"):
        r = client.get(f"/api/v1/graph/{pid}{path}", headers=headers)
        assert r.status_code == 200, (path, r.text)


@pytest.mark.parametrize("limit", [0, 1, 2, 3, 5, 9])
def test_downsample_accepts_every_limit(limit):
    from axiom.api.graph import downsample

    rows = list(range(5))
    got = downsample(rows, limit)
    assert len(got) == min(limit, 5) and got == sorted(set(got))
    assert not got or got[-1] == 4  # the newest point always survives
    assert limit < 2 or got[0] == 0
