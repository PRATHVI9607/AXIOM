"""Analysis worker: incremental merge, hashing skip, discovery, persistence, events."""

import asyncio
import gc

import numpy as np
import pytest

from axiom.core.websocket import ConnectionManager, manager
from axiom.services.embed_service import Embedder
from axiom.workers.analysis_worker import AnalysisWorker
from tests.conftest import insert_project


@pytest.fixture
def worker():
    w = AnalysisWorker()
    w.embedder = Embedder(w.embedder.settings)
    w.embedder.provider = "local"
    return w


def names(graph):
    return sorted(n.label for n in graph.nodes.values())


def write(p, text):
    p.write_text(text)
    return str(p)


async def test_merge_does_not_wipe_other_files(worker, tmp_path):
    a = write(tmp_path / "a.py", "def one():\n    return 1\n\ndef two():\n    return one()\n")
    b = write(tmp_path / "b.py", "def three():\n    return 3\n")
    g, _ = await worker.analyze_paths("m1", [a])
    assert len(g.nodes) == 2
    g, fns = await worker.analyze_paths("m1", [b])
    assert len(g.nodes) == 3 and len(fns) == 3
    write(tmp_path / "a.py", "def one():\n    return 1\n")  # two() deleted
    g, fns = await worker.analyze_paths("m1", [a])
    assert len(g.nodes) == 2
    assert not any(f.function_name == "two" for f in fns)
    assert any(f.function_name == "three" for f in fns)


async def test_removed_file_drops_functions_and_full_replaces(worker, tmp_path):
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    b = write(tmp_path / "b.py", "def two():\n    return 2\n")
    await worker.analyze_paths("m2", [a, b])
    (tmp_path / "a.py").unlink()
    g, _ = await worker.analyze_paths("m2", [a])
    assert len(g.nodes) == 1
    g, _ = await worker.analyze_paths("m2", [b], full=True)
    assert len(g.nodes) == 1


async def test_unchanged_file_skips_embedding(worker, tmp_path, monkeypatch):
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    calls = []
    real = worker.embedder.embed_with_source

    async def spy(t):
        calls.append(t)
        return await real(t)

    monkeypatch.setattr(worker.embedder, "embed_with_source", spy)
    await worker.analyze_paths("m3", [a])
    n = len(calls)
    assert n == 1
    await worker.analyze_paths("m3", [a])
    assert len(calls) == n
    v = worker._states["m3"].version
    await worker.analyze_paths("m3", [a])
    assert worker._states["m3"].version == v  # nothing changed, no rebuild


async def test_embedding_failure_does_not_fail_analysis(worker, tmp_path, monkeypatch):
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")

    async def boom(_t):
        raise ValueError("nope")

    monkeypatch.setattr(worker.embedder, "embed_with_source", boom)
    g, _ = await worker.analyze_paths("m4", [a])
    assert len(g.nodes) == 1


async def test_persist_reload_and_merge_after_restart(worker, tmp_path):
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    b = write(tmp_path / "b.py", "def two():\n    return 2\n")
    await insert_project("m5")
    await worker.analyze_paths("m5", [a])
    fresh = AnalysisWorker()
    fresh.embedder = worker.embedder
    g = await fresh.ensure_graph("m5")
    assert g is not None and len(g.nodes) == 1
    g, _ = await fresh.analyze_paths("m5", [b])
    assert len(g.nodes) == 2
    await fresh.drop_project("m5")
    assert await AnalysisWorker().ensure_graph("m5") is None


async def test_analyze_function_errors(worker, tmp_path):
    with pytest.raises(KeyError):
        await worker.analyze_function("nope", "x")
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    g, _ = await worker.analyze_paths("m6", [a])
    with pytest.raises(KeyError):
        await worker.analyze_function("m6", "missing")
    res = await worker.analyze_function("m6", next(iter(g.nodes)))
    assert "blast_radius" in res


async def test_events_and_failure(worker, tmp_path, monkeypatch):
    sent = []

    async def fake(pid, msg):
        sent.append(msg)

    monkeypatch.setattr(manager, "broadcast", fake)
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    await worker.analyze_paths("m7", [a], job_id="J")
    types = [m["type"] for m in sent]
    assert types[0] == "analysis_started" and "health_update" in types
    assert all(m["job_id"] == "J" for m in sent)

    def boom(*_a, **_k):
        raise RuntimeError("kaput")

    monkeypatch.setattr(worker.gnn, "build_graph", boom)
    write(tmp_path / "a.py", "def two():\n    return 2\n")
    with pytest.raises(RuntimeError):
        await worker.analyze_paths("m7", [a], job_id="K")
    assert sent[-1]["type"] == "analysis_failed" and sent[-1]["job_id"] == "K"


def test_collect_source_files(tmp_path):
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    write(tmp_path / "node_modules" / "x" / "dep.js", "function a(){}")
    write(tmp_path / "ok.py", "def f(): pass\n")
    write(tmp_path / "app.js", "function g(){}\n")
    write(tmp_path / "app.min.js", "function h(){}\n")
    write(tmp_path / "huge_line.js", "var x=" + "1," * 2000 + "\n")
    write(tmp_path / "big.py", "x = 1\n" + "# pad\n" * 300_000)
    write(tmp_path / "notes.md", "hi")
    got = [p.split("/")[-1] for p in AnalysisWorker.collect_source_files(str(tmp_path))]
    assert got == ["app.js", "ok.py"]
    got = AnalysisWorker.collect_source_files(str(tmp_path), ["python"])
    assert [p.split("/")[-1] for p in got] == ["ok.py"]


def test_ignore_dirs_only_relative_to_root(tmp_path):
    root = tmp_path / "build" / "proj"  # root itself lives under an ignored name
    root.mkdir(parents=True)
    write(root / "m.py", "def f(): pass\n")
    assert len(AnalysisWorker.collect_source_files(str(root))) == 1


def test_map_runtime_exact_only():
    from types import SimpleNamespace

    fns = [
        SimpleNamespace(id="1", file_path="/x/server.py"),
        SimpleNamespace(id="2", file_path="/x/ser.py"),
    ]
    rt = {"server": {"n": 1}, "ser": {"n": 2}, "serv": {"n": 3}}
    m = AnalysisWorker._map_runtime(fns, rt)
    assert m == {"1": {"n": 1}, "2": {"n": 2}}
    assert AnalysisWorker._map_runtime(fns, {"proj": {"n": 9}}, "proj") == {
        "1": {"n": 9},
        "2": {"n": 9},
    }


# ── websocket manager ────────────────────────────────
class FakeWS:
    def __init__(self, delay=0.0, fail=False):
        self.delay, self.fail, self.got = delay, fail, []

    async def accept(self):
        pass

    async def send_json(self, m):
        import asyncio

        if self.fail:
            raise RuntimeError("closed")
        await asyncio.sleep(self.delay)
        self.got.append(m)


async def test_ws_slow_and_dead_clients_pruned():
    import time

    m = ConnectionManager()
    ok, slow, dead = FakeWS(), FakeWS(delay=5), FakeWS(fail=True)
    for w in (ok, slow, dead):
        await m.connect("p", w)
    assert m.count("p") == 3
    t = time.monotonic()
    await m.broadcast("p", {"type": "x"})
    assert time.monotonic() - t < 2.0
    assert ok.got == [{"type": "x", "project_id": "p"}]
    assert m.count("p") == 1
    await m.disconnect("p", ok)
    assert m.count("p") == 0 and m.count("zzz") == 0


async def test_load_failure_not_cached_and_blocks_incremental(worker, tmp_path, monkeypatch):
    from axiom.services import graph_store

    sent = []

    async def fake(pid, msg):
        sent.append(msg)

    monkeypatch.setattr(manager, "broadcast", fake)
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")

    async def bad(pid, strict=False):
        raise graph_store.GraphLoadError("corrupt")

    monkeypatch.setattr(graph_store, "load", bad)
    with pytest.raises(graph_store.GraphLoadError):
        await worker.analyze_paths("lf1", [a], job_id="J")
    assert sent[-1]["type"] == "analysis_failed" and "lf1" not in worker._states
    assert await worker.ensure_graph("lf1") is None and "lf1" not in worker._states
    g, _ = await worker.analyze_paths("lf1", [a], full=True)  # full scan still works
    assert len(g.nodes) == 1


async def test_dropped_project_skips_persist_and_vectors(worker, tmp_path):
    from axiom.services import graph_store

    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    await insert_project("dp1")
    await worker.analyze_paths("dp1", [a])
    st = worker._states["dp1"]
    await worker.drop_project("dp1")
    assert st.dropped and "dp1" not in worker._states
    write(tmp_path / "a.py", "def two():\n    return 2\n")
    await worker.analyze_paths("dp1", [a])  # fresh state, not dropped: persists again
    await worker.drop_project("dp1")
    assert await graph_store.load("dp1") is None
    await worker._embed_functions("dp1", st.functions(), "j", st)
    assert worker.store.query_similar("dp1", [0.0] * 768) == []


async def test_graph_version_and_lru_and_f32_cache(worker, tmp_path, monkeypatch):
    import numpy as np

    from axiom.workers import analysis_worker as aw

    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    g, _ = await worker.analyze_paths("v1", [a])
    assert g.version == worker._states["v1"].version == 1
    assert all(v.dtype == np.float32 for v, _ in worker._vec_cache.values())
    monkeypatch.setattr(aw, "MAX_PROJECTS", 2)
    for i in range(3):
        await worker.analyze_paths(f"lru{i}", [a])
    assert len(worker._states) == 2 and "lru2" in worker._states


async def test_snapshot_writes_history_row(worker, tmp_path):
    from sqlalchemy import select

    from axiom.core import database
    from axiom.models.db_models import HealthHistory

    await insert_project("hist1")
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    await worker.analyze_paths("hist1", [a])
    write(tmp_path / "a.py", "def one():\n    return 2\n")
    await worker.analyze_paths("hist1", [a])
    async with database.AsyncSessionLocal() as s:
        rows = (
            (await s.execute(select(HealthHistory).where(HealthHistory.project_id == "hist1")))
            .scalars()
            .all()
        )
    assert sorted(r.version for r in rows) == [1, 2]
    assert all(r.high + r.medium + r.low == 1 for r in rows)


async def test_test_file_credentials_not_signalled(worker, tmp_path):
    """Regression: fixture passwords under tests/ are not secrets; a parent `tests` dir is ignored."""
    root = tmp_path / "tests" / "proj"  # the project itself lives under a dir named `tests`
    (root / "tests").mkdir(parents=True)
    cred = 'def login():\n    password = "Zq8#vT2!pLm4xR9w"\n    return password\n'
    app = write(root / "app.py", cred)
    fixture = write(root / "tests" / "test_login.py", cred)
    g, _ = await worker.analyze_paths("creds", [app, fixture], root=str(root), full=True)
    sig = {n.file_path: n.features["signals"] for n in g.nodes.values()}
    assert "hardcoded_secret" in sig[app]
    assert "hardcoded_secret" not in sig[fixture]


def test_map_runtime_later_entry_wins():
    from types import SimpleNamespace

    fns = [SimpleNamespace(id="1", file_path="/x/server.py")]
    both = {"proj": {"n": 1}, "server": {"n": 2}}  # later entry wins, as in the original scan
    assert AnalysisWorker._map_runtime(fns, both, "proj") == {"1": {"n": 2}}
    both = {"server": {"n": 2}, "proj": {"n": 1}}
    assert AnalysisWorker._map_runtime(fns, both, "proj") == {"1": {"n": 1}}


@pytest.mark.parametrize("on", [True, False])
async def test_semantic_edges_flag(worker, tmp_path, monkeypatch, on):
    from axiom.core.config import get_settings

    monkeypatch.setenv("AXIOM_SEMANTIC_EDGES", "1" if on else "0")
    get_settings.cache_clear()
    try:
        body = "def {n}(x):\n    return x + 1\n\n"
        p = write(tmp_path / "s.py", body.format(n="alpha") + body.format(n="alpha2"))
        monkeypatch.setattr(worker.embedder, "embed_with_source", _same_vec)
        g, _ = await worker.analyze_paths("sem1", [p])
    finally:
        get_settings.cache_clear()
    kinds = [e.type for e in g.edges]
    assert ("SEMANTICALLY_SIMILAR" in kinds) is on
    assert g.call_edges() == []


async def _same_vec(text):
    return [1.0, 0.0, 0.5], "local"


async def test_new_runtime_data_rebuilds_graph_without_file_changes(worker, tmp_path, monkeypatch):
    """Regression: a rescan after new eBPF data must re-fuse runtime features, even with no edits."""
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    data: dict = {}

    async def summarize():
        return dict(data)

    monkeypatch.setattr(worker.tracer, "summarize", summarize)
    await worker.analyze_paths("rt", [a])
    v = worker._states["rt"].version
    await worker.analyze_paths("rt", [a])
    assert worker._states["rt"].version == v  # same (empty) runtime: no rebuild
    data["a"] = {"syscall_count": 3, "file_access_count": 1}
    await worker.analyze_paths("rt", [a])
    assert worker._states["rt"].version == v + 1  # new runtime data: rebuilt


async def test_runtime_growth_within_bucket_does_not_rebuild(worker, tmp_path, monkeypatch):
    """Steady-state tracing (counts creeping up inside a power-of-two bucket) is not new data."""
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    data: dict = {"a": {"syscall_count": 100, "file_access_count": 5, "net_connect_count": 1}}

    async def summarize():
        return {k: dict(v) for k, v in data.items()}

    monkeypatch.setattr(worker.tracer, "summarize", summarize)
    await worker.analyze_paths("rt2", [a])
    v = worker._states["rt2"].version
    data["a"].update(syscall_count=9999, file_access_count=6)  # same bucket (4..7), raw count noise
    await worker.analyze_paths("rt2", [a])
    assert worker._states["rt2"].version == v
    data["a"]["file_access_count"] = 40  # new bucket: genuinely new data
    await worker.analyze_paths("rt2", [a])
    assert worker._states["rt2"].version == v + 1


async def test_semantic_edges_skip_fallback_and_reload_from_store(worker, tmp_path, monkeypatch):
    from axiom.core.config import get_settings

    monkeypatch.setenv("AXIOM_SEMANTIC_EDGES", "1")
    get_settings.cache_clear()
    try:
        body = "def {n}(x):\n    return x + 1\n\n"
        p = write(tmp_path / "s.py", body.format(n="alpha") + body.format(n="alpha2"))

        ollama = worker.embedder.settings.model_copy(update={"embed_provider": "ollama"})
        monkeypatch.setattr(worker.embedder, "settings", ollama)
        monkeypatch.setattr(worker.store, "settings", ollama)

        async def real_vec(text):
            return [1.0, 0.0, 0.5], worker.embedder.tag

        monkeypatch.setattr(worker.embedder, "embed_with_source", real_vec)
        g, fns = await worker.analyze_paths("sem2", [p])
        assert any(e.type == "SEMANTICALLY_SIMILAR" for e in g.edges)
        worker._vec_cache.clear()  # restart: cache lost, vectors still in the store
        edges = worker._semantic_edges(fns, g, "sem2")
        assert edges
        # fallback-tagged vectors never form edges
        for fn in fns:
            worker._vec_cache[fn.content_hash] = (np.array([1.0, 0.0, 0.5], np.float32), "fallback")
        assert worker._semantic_edges(fns, g, "sem2") == []
    finally:
        get_settings.cache_clear()


async def test_rule_change_reparses_unchanged_files(worker, tmp_path):
    """Regression: an upgraded parser must not keep the old parse of an unchanged file."""
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    await worker.analyze_paths("m9", [a])
    v1 = worker._states["m9"].version
    await worker.analyze_paths("m9", [a], full=True)
    assert worker._states["m9"].version == v1  # same rules: reused, no rebuild
    worker._rules = b"next-version"
    await worker.analyze_paths("m9", [a], full=True)
    assert worker._states["m9"].version == v1 + 1  # new rules: re-parsed and rebuilt


async def test_a_server_analysis_never_disables_gc(worker, tmp_path, monkeypatch):
    """gc is process wide: pausing it here would stop collection for the whole API."""
    paused: list[bool] = []
    monkeypatch.setattr(gc, "disable", lambda: paused.append(True))
    path = write(tmp_path / "a.py", "def f():\n    pass\n")
    await worker.analyze_paths("gc", [path], root=str(tmp_path), full=True)
    assert gc.isenabled() and not paused


async def _backfilled(worker):
    await asyncio.gather(*worker._backfills.values())


async def test_reanalysis_reindexes_unchanged_files_after_a_model_switch(
    worker, tmp_path, monkeypatch
):
    """Regression: only edited files were embedded, so a new collection stayed empty."""
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    base = worker.embedder.settings.model_copy(update={"embed_provider": "ollama"})

    async def vec(_text):
        return [1.0, 0.0], worker.embedder.tag

    monkeypatch.setattr(worker.embedder, "embed_with_source", vec)
    await insert_project("switch")
    for model in ("nomic-embed-text", "embeddinggemma"):
        settings = base.model_copy(update={"ollama_model": model})
        monkeypatch.setattr(worker.embedder, "settings", settings)
        monkeypatch.setattr(worker.store, "settings", settings)
        g, _ = await worker.analyze_paths("switch", [a], full=True)
        await _backfilled(worker)
        assert worker.store.indexed_ids("switch", worker.embedder.tag) == set(g.nodes)


async def test_hash_vectors_from_an_outage_are_replaced_once_the_provider_is_back(
    worker, tmp_path, monkeypatch
):
    a = write(tmp_path / "a.py", "def one():\n    return 1\n")
    ollama = worker.embedder.settings.model_copy(update={"embed_provider": "ollama"})
    monkeypatch.setattr(worker.embedder, "settings", ollama)
    monkeypatch.setattr(worker.store, "settings", ollama)
    up = False

    sent = []

    async def vec(text):
        sent.append(text)
        return [1.0, 0.0], worker.embedder.tag if up else "fallback"

    monkeypatch.setattr(worker.embedder, "embed_with_source", vec)
    monkeypatch.setattr(worker.embedder, "embed_query", vec)
    await insert_project("outage")
    g, _ = await worker.analyze_paths("outage", [a])
    await _backfilled(worker)
    assert worker.store.indexed_ids("outage", worker.embedder.tag) == set()
    sent.clear()
    await worker.analyze_paths("outage", [a])
    await _backfilled(worker)
    assert sent == ["probe"]  # still down: hashed functions are not redone on every save
    up = True
    await worker.analyze_paths("outage", [a])
    await _backfilled(worker)
    assert worker.store.indexed_ids("outage", worker.embedder.tag) == set(g.nodes)
    assert worker.store.indexed_ids("outage", "fallback") == set(g.nodes)
