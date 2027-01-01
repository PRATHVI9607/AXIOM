"""Server-side paging: happy path, auth failure, bad limits and foreign projects per list."""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from axiom.api import graph as graph_api
from axiom.api import insights as api
from axiom.services import graph_store, insight_cache
from axiom.services import insights as engine
from axiom.services.ast_service import collect_source_files, get_parser
from axiom.services.gnn_service import get_gnn

# three two-file cycles, three clone groups, dead private functions and unused imports
FILES: dict[str, str] = {}
# (different operators: clone detection normalises names and literals)
for i, op in enumerate(("+", "-", "*")):
    body = "    total = 1\n" + "".join(
        f"    for item{j} in values:\n        total {op}= item{j}.price {op} {j}\n"
        for j in range(3)
    )
    FILES[f"a{i}.py"] = (
        f"import os\nfrom b{i} import pong{i}\n\n\ndef ping{i}(x):\n    return pong{i}(x)\n\n\n"
        f"def first{i}(values):\n{body}    return total\n\n\ndef _dead{i}():\n    return {i}\n"
    )
    FILES[f"b{i}.py"] = (
        f"import a{i}\n\n\ndef pong{i}(x):\n    return a{i}.ping{i}(x - 1) if x else 0\n\n\n"
        f"def second{i}(values):\n{body}    return total\n"
    )

INSIGHT_LISTS = ["cycles", "hotspots", "clones"]
PATHS = [
    "/api/v1/graph/{}/functions",
    "/api/v1/graph/{}/files",
    "/api/v1/graph/{}/subgraph",
    "/api/v1/insights/{}/deadcode",
    "/api/v1/insights/{}/modules",
    *(f"/api/v1/insights/{{}}/{name}" for name in INSIGHT_LISTS),
]


@pytest.fixture(autouse=True)
def _fake_worker(worker, monkeypatch):
    monkeypatch.setattr(api, "get_worker", lambda: worker)
    monkeypatch.setattr(graph_api, "get_worker", lambda: worker)


@pytest.fixture
def project(client, make_user, make_project, worker, tmp_path: Path):
    root = tmp_path / "paged"
    root.mkdir()
    for name, text in FILES.items():
        (root / name).write_text(text)
    fns = [f for p in collect_source_files(str(root.resolve())) for f in get_parser().parse_file(p)]
    _, headers = make_user()
    pid = make_project(headers, root)
    worker.graphs[pid] = get_gnn().build_graph(fns)
    worker.functions[pid] = fns

    def get(path: str, **params: Any):
        return client.get(path.format(pid), params=params, headers=headers)

    return pid, get


@pytest.mark.parametrize("path", PATHS)
def test_auth_foreign_and_bad_input(client, project, make_user, path: str) -> None:
    pid, get = project
    assert get(path).status_code == 200
    assert client.get(path.format(pid)).status_code == 401
    _, other = make_user()
    assert client.get(path.format(pid), headers=other).status_code == 404
    bad = [{"limit": -1}, {"limit": 100_000}]
    if not path.endswith("subgraph"):
        bad += [{"offset": -1}, {"sort": "nope"}, {"order": "sideways"}]
    for params in bad:
        assert get(path, **params).status_code == 422, params


@pytest.mark.parametrize("name", INSIGHT_LISTS)
def test_bare_lists_page_with_total_header(project, name: str) -> None:
    _, get = project
    path = "/api/v1/insights/{}/" + name
    full = get(path)
    rows = full.json()
    assert full.headers["x-total-count"] == str(len(rows))
    if name == "hotspots":  # needs fan-in >= 3: paging an empty list must still work
        assert get(path, limit=2).json() == rows[:2]
        return
    assert len(rows) == 3
    page = get(path, limit=2, offset=2)
    assert page.json() == rows[2:] and page.headers["x-total-count"] == "3"
    assert get(path, q="a1.py").headers["x-total-count"] == "1"


def test_clone_member_limit_counts_all(project) -> None:
    _, get = project
    groups = get("/api/v1/insights/{}/clones", member_limit=2).json()
    assert all(g["member_count"] == len(g["members"]) == 2 for g in groups)


def test_deadcode_sections_sort_and_totals(project) -> None:
    _, get = project
    path = "/api/v1/insights/{}/deadcode"
    full = get(path).json()
    assert full["total"] == {k: len(full[k]) for k in ("functions", "unused_imports", "dead_files")}
    page = get(
        path, section="functions", limit=2, offset=1, sort="name", order="desc", q="_dead"
    ).json()
    assert [f["name"] for f in page["functions"]] == ["_dead1", "_dead0"]
    assert page["total"]["functions"] == 3 and page["unused_imports"] == []
    by_conf = get(path, sort="confidence").json()["functions"]
    ranks = [{"high": 2, "medium": 1, "low": 0}[f["confidence"]] for f in by_conf]
    assert ranks == sorted(ranks, reverse=True)


def test_modules_page_keeps_only_edges_among_it(project) -> None:
    _, get = project
    path = "/api/v1/insights/{}/modules"
    full = get(path).json()
    assert full["total"] == 6 and full["packages"]["nodes"]
    page = get(path, limit=2, sort="file").json()
    shown = {n["file"] for n in page["nodes"]}
    assert shown == {"a0.py", "a1.py"} and page["total"] == 6
    assert all(e["source"] in shown and e["target"] in shown for e in page["edges"])


def test_functions_files_and_subgraph(project) -> None:
    _, get = project
    body = get("/api/v1/graph/{}/functions", limit=4, sort="name").json()
    assert body["total"] == 15 and [n["label"] for n in body["items"]][:2] == ["_dead0", "_dead1"]
    files = get("/api/v1/graph/{}/files", limit=2, sort="path").json()
    assert files["total"] == 6 and [f["file_path"][-5:] for f in files["items"]] == [
        "a0.py",
        "a1.py",
    ]
    assert get("/api/v1/graph/{}/files", flagged=True).json()["total"] == 0
    sub = get("/api/v1/graph/{}/subgraph", seeds=1, limit=3).json()
    ids = {n["id"] for n in sub["nodes"]}
    assert 1 <= len(ids) <= 3 and sub["total_nodes"] == 15 and sub["truncated"]
    assert all(e["source"] in ids and e["target"] in ids for e in sub["edges"])
    target = next(n["id"] for n in body["items"] if n["label"] == "_dead0")
    focused = get("/api/v1/graph/{}/subgraph", seeds=0, focus=target).json()
    assert [n["id"] for n in focused["nodes"]] == [target]


def test_function_detail_caps_refs(project, worker) -> None:
    pid, get = project
    graph = worker.graphs[pid]
    called = next(e.target for e in graph.call_edges(include_guessed=False))
    detail = get("/api/v1/graph/{}/function/" + called, refs_limit=1).json()
    assert len(detail["callers"]) == 1 <= detail["caller_total"]
    assert get("/api/v1/graph/{}/function/" + called, refs_limit=0).status_code == 422


def test_concurrent_requests_share_one_computation(project, worker, monkeypatch) -> None:
    pid, _ = project
    calls: list[int] = []
    real = engine.clones

    def slow(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        time.sleep(0.2)
        return real(*args, **kwargs)

    monkeypatch.setattr(engine, "clones", slow)
    cache = insight_cache.of(worker.graphs[pid], worker.functions[pid], str(Path.cwd()))

    async def run() -> list[Any]:
        cache.warm(lambda: True)  # the background job and five requests want the same result
        first = asyncio.ensure_future(cache.get("clones", 40))
        rest = [cache.get("clones", 40) for _ in range(5)]
        await asyncio.sleep(0.05)
        first.cancel()  # a client that gives up must not cancel it for the others
        return await asyncio.gather(*rest)

    with ThreadPoolExecutor(1) as pool:
        results = pool.submit(asyncio.run, run()).result()
    assert all(r is results[0] for r in results) and len(calls) == 1


def test_overview_is_one_request(client, project, worker, make_user) -> None:
    pid, get = project
    path = "/api/v1/graph/{}/overview"
    body = get(path).json()
    assert body["total"] == 15 and len(body["top"]) == 5 and body["health"]["history"] == []
    assert get("/api/v1/insights/{}").status_code == 200
    assert get(path).json()["insights"]["cycles"] == 3
    assert client.get(path.format(pid)).status_code == 401
    assert client.get(path.format(pid), headers=make_user()[1]).status_code == 404


def test_ready_frame_and_replies_carry_the_analysis_version(client, project) -> None:
    pid, get = project
    asyncio.run(graph_store.save(pid, graph_store.encode({}), 7, 0, 0, 1.0))
    token = get("/api/v1/graph/{}/functions")
    assert token.headers["X-Graph-Version"] == "7"
    assert get("/api/v1/insights/{}/cycles").headers["X-Graph-Version"] == "7"
    bearer = token.request.headers["authorization"].split()[1]
    with client.websocket_connect(f"/ws/{pid}") as ws:
        ws.send_json({"type": "auth", "token": bearer})
        assert ws.receive_json() == {"type": "ready", "version": 7}
