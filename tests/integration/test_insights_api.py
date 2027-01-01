"""Insights API: shapes, ownership (404), no graph (409), param validation (422), LRU reuse."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from axiom.api import insights as api
from axiom.services import insight_cache
from axiom.services import insights as engine
from axiom.services.ast_service import collect_source_files, get_parser
from axiom.services.gnn_service import get_gnn
from tests.conftest import write_files

FILES = {
    "a.py": "from b import helper\n\n\ndef run(x):\n    return helper(x) + 1\n\n\n"
    "def start():\n    return run(1)\n",
    "b.py": "import a\nimport os\n\n\ndef helper(x):\n    if x > 100:\n        return a.run(x - 1)\n"
    "    return x * 2\n\n\ndef _old_parse(text):\n    parts = text.split(',')\n"
    "    return [p.strip() for p in parts if p]\n",
    "c.py": "".join(
        f"def {n}({a}):\n    total = 0\n    for item in {a}:\n        if item.price > 0:\n"
        "            total += item.price * item.qty\n    return total\n\n\n"
        for n, a in (("total_a", "items"), ("total_b", "things"))
    ),
}


class _Pid(str):
    headers: dict[str, str]


@pytest.fixture(autouse=True)
def _fake_worker(worker, monkeypatch):
    monkeypatch.setattr(api, "get_worker", lambda: worker)


@pytest.fixture
def pid(client, make_user, make_project, worker, tmp_path: Path):
    root = tmp_path / "ins"
    root.mkdir()
    for name, text in FILES.items():
        (root / name).write_text(text)
    fns = [f for p in collect_source_files(str(root.resolve())) for f in get_parser().parse_file(p)]
    _, headers = make_user()
    p = _Pid(make_project(headers, root))
    p.headers = headers
    worker.graphs[p] = get_gnn().build_graph(fns)
    worker.functions[p] = fns
    return p


def _get(client, pid, path="", **params: Any):
    return client.get(f"/api/v1/insights/{pid}{path}", params=params, headers=pid.headers)


def test_summary(client, pid):
    r = _get(client, pid)
    body = r.json()
    assert r.status_code == 200, body
    assert (
        body["cycles"] == 1 and "groups" in body["clones"] and body["dead"]["high"] == 4
    )  # an application: public is not used from outside


def test_deadcode_has_end_line_and_unused_imports(client, pid):
    body = _get(client, pid, "/deadcode").json()
    old = next(f for f in body["functions"] if f["name"] == "_old_parse")
    assert old["file_path"] == "b.py" and old["end_line"] > old["line"]
    assert [(u["file_path"], u["name"]) for u in body["unused_imports"]] == [("b.py", "os")]
    only_high = _get(client, pid, "/deadcode", min_confidence="high").json()["functions"]
    assert [f["name"] for f in only_high] == ["start", "_old_parse", "total_a", "total_b"]


def test_cycles_relative_and_consistent(client, pid):
    (cyc,) = _get(client, pid, "/cycles").json()
    assert cyc["nodes"] == ["a.py", "b.py"] and cyc["example_path"] == ["a.py", "b.py", "a.py"]
    (s,) = cyc["break_suggestions"]
    assert {s["source"], s["target"]} <= set(cyc["example_path"])
    assert "/" not in s["hint"].replace("callback/interface", "")
    (fc,) = _get(client, pid, "/cycles", level="function").json()
    assert fc["example_path"] == ["run", "helper", "run"]


def test_clones_carry_capped_source(client, pid):
    (g,) = _get(client, pid, "/clones", min_tokens=20).json()
    assert {m["file_path"] for m in g["members"]} == {"c.py"}
    assert all("total" in m["source_text"] and len(m["source_text"]) <= 4000 for m in g["members"])


def test_hotspots_modules_articulation(client, pid):
    # Hotspots need fan-in >= 3; this tiny project has none, so the list is empty but well-formed.
    assert _get(client, pid, "/hotspots", top=2).json() == []
    assert {n["file"] for n in _get(client, pid, "/modules").json()["nodes"]} <= set(FILES)
    assert isinstance(_get(client, pid, "/articulation").json(), list)


def test_impact_relative_paths(client, pid):
    r = client.post(
        f"/api/v1/insights/{pid}/impact", json={"changed_files": ["b.py"]}, headers=pid.headers
    )
    assert r.status_code == 200
    body = r.json()
    assert body["tests"] == [] and body["run_all"] is True and body["unmapped"]
    assert "helper in b.py:" in " ".join(body["unmapped_names"])


def test_foreign_project_404(client, pid, make_user):
    _, other = make_user(name="other")
    for path in ("", "/deadcode", "/cycles", "/hotspots", "/modules", "/clones"):
        assert client.get(f"/api/v1/insights/{pid}{path}", headers=other).status_code == 404
    r = client.post(f"/api/v1/insights/{pid}/impact", json={}, headers=other)
    assert r.status_code == 404


def test_no_graph_409(client, make_user, make_project, worker):
    _, headers = make_user()
    p = make_project(headers)
    for path in ("", "/deadcode", "/cycles", "/hotspots", "/articulation", "/modules", "/clones"):
        assert client.get(f"/api/v1/insights/{p}{path}", headers=headers).status_code == 409
    assert client.post(f"/api/v1/insights/{p}/impact", json={}, headers=headers).status_code == 409


def test_unauthenticated_401(client, pid):
    assert client.get(f"/api/v1/insights/{pid}").status_code == 401


@pytest.mark.parametrize(
    "path,params",
    [
        ("/deadcode", {"min_confidence": "bogus"}),
        ("/cycles", {"level": "x"}),
        ("/hotspots", {"top": 0}),
        ("/hotspots", {"top": 501}),
        ("/articulation", {"top": "a"}),
        ("/clones", {"min_tokens": 1}),
        ("", {"include_guessed": "maybe"}),
        ("/cycles", {"include_guessed": "maybe"}),
    ],
)
def test_bad_params_422(client, pid, path, params):
    assert _get(client, pid, path, **params).status_code == 422


def test_computed_once_per_graph_version(client, pid, worker, monkeypatch):
    calls = []
    for name in ("dead_code", "clones", "cycles", "hotspots", "modules"):
        real = getattr(engine, name)
        monkeypatch.setattr(
            engine, name, lambda *a, _n=name, _r=real, **k: calls.append(_n) or _r(*a, **k)
        )
    for path in ("", "/deadcode", "/clones", "/cycles", "/hotspots", "/modules", ""):
        assert _get(client, pid, path).status_code == 200
    _get(client, pid, "/hotspots", top=5)  # a prefix of the same ranking
    worker.graphs[pid].insights.warm(lambda: True)
    assert sorted(calls) == ["clones", "cycles", "dead_code", "hotspots", "modules"]
    worker.graphs[pid].version += 1  # new graph version -> recompute
    _get(client, pid, "/hotspots")
    assert calls.count("hotspots") == 2


def test_shared_results_equal_direct_computation(client, pid, worker):
    graph, functions = worker.graphs[pid], worker.functions[pid]
    root = client.get(f"/api/v1/projects/{pid}", headers=pid.headers).json()["root_path"]
    assert _get(client, pid).json() == engine.summary(graph, functions, root=root)


def test_cache_is_bounded(client, pid, worker):
    for i in range(1, 40):
        _get(client, pid, "/clones", min_tokens=10 + i)
    assert len(worker.graphs[pid].insights._slots) == insight_cache.MAX_ENTRIES


def test_graph_and_functions_come_from_one_snapshot(client, pid, worker, monkeypatch):
    async def boom(*_a: Any) -> None:
        raise AssertionError("separate reads can pair a graph with another version's functions")

    monkeypatch.setattr(worker, "ensure_graph", boom)
    monkeypatch.setattr(worker, "ensure_functions", boom)
    assert _get(client, pid).status_code == 200


def test_impact_constants_only_module_runs_all(client, pid, tmp_path):
    root = client.get(f"/api/v1/projects/{pid}", headers=pid.headers).json()["root_path"]
    write_files(Path(root), {"settings.py": "TIMEOUT = 5\n"})
    r = client.post(
        f"/api/v1/insights/{pid}/impact",
        json={"changed_files": ["settings.py"]},
        headers=pid.headers,
    )
    body = r.json()
    assert r.status_code == 200 and body["run_all"] is True
    assert body["unmapped_names"] == ["settings.py"]


@pytest.mark.parametrize("path", ["", "/deadcode", "/cycles", "/hotspots", "/articulation"])
def test_include_guessed_accepted(client, pid, path):
    assert _get(client, pid, path, include_guessed=True).status_code == 200


@pytest.mark.parametrize("path", ["insights/{}/cycles", "graph/{}/overview"])
def test_evicting_the_graph_stops_the_warm_up(client, pid, worker, monkeypatch, path) -> None:
    import threading

    from axiom.services import insight_cache, insights

    running, release, later = threading.Event(), threading.Event(), []
    real = insights.hotspots

    def hotspots(*args, **kwargs):
        running.set()
        assert release.wait(5)
        return real(*args, **kwargs)

    insight_cache._POOL.submit(lambda: None).result()  # the analysis' own warm-up is over
    worker.graphs[pid].insights = None  # as after a restart: the request warms it
    monkeypatch.setattr(insights, "hotspots", hotspots)
    monkeypatch.setattr(insights, "modules", lambda *a, **k: later.append(1) or {})
    assert client.get(f"/api/v1/{path.format(pid)}", headers=pid.headers).status_code == 200
    assert running.wait(5)
    del worker.graphs[pid]
    release.set()
    insight_cache._POOL.submit(lambda: None).result()
    assert later == []
