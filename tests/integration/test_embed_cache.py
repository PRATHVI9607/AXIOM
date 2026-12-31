"""Embedding cache and a not-yet-pulled model, against a fake Ollama (CLI, worker and API)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading

import httpx
import pytest

from axiom import cli
from axiom.core.config import get_settings
from axiom.services import embed_cache, embed_service, search
from axiom.services.ast_service import ASTParser
from axiom.services.embed_service import Embedder
from axiom.services.gnn_service import get_gnn
from axiom.services.vector_store import VectorStore
from axiom.workers.analysis_worker import AnalysisWorker

SOURCE = """def send_invoice_email(customer):
    return smtp.send(customer.email)


def parse_config_file(path):
    return yaml.safe_load(open(path))
"""
HINT = "ollama pull qwen3-embedding:0.6b"


class FakeOllama:
    """Answers /api/embed; ``missing`` mimics a model that was never pulled."""

    def __init__(self) -> None:
        self.inputs: list[str] = []
        self.missing = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if self.missing:
            return httpx.Response(404, json={"error": f"model '{body['model']}' not found"})
        self.inputs += body["input"]
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0]] * len(body["input"])})

    @property
    def documents(self) -> list[str]:
        return [t for t in self.inputs if t.startswith("You are analyzing")]


@pytest.fixture
def ollama(monkeypatch, set_env):
    fake = FakeOllama()
    set_env(AXIOM_EMBED_PROVIDER="ollama")

    def client(self):
        if self._client is None:
            self._client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
        return self._client

    monkeypatch.setattr(Embedder, "_client_", client)
    return fake


@pytest.fixture
def repo(tmp_path):
    root = tmp_path.resolve()
    (root / "app.py").write_text(SOURCE)
    return root


async def _analyze(worker, project_id, paths, **kw):
    """One analysis, with its background indexing finished."""
    result = await worker.analyze_paths(project_id, paths, **kw)
    await asyncio.gather(*getattr(worker, "_backfills", {}).values())  # absent before the fix
    return result


def _worker():
    worker = AnalysisWorker()
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    return worker


def _search(repo, capsys):
    assert cli.main(["search", "send email", "--path", str(repo)]) == 0
    return capsys.readouterr()


def test_second_cli_run_embeds_only_the_query(repo, ollama, capsys):
    first = _search(repo, capsys)
    assert len(ollama.documents) == 2
    ollama.inputs.clear()
    assert _search(repo, capsys).out == first.out
    assert len(ollama.inputs) == 1 and ollama.documents == []

    (repo / "app.py").write_text(SOURCE.replace("smtp.send", "mail.post"))
    ollama.inputs.clear()
    _search(repo, capsys)
    assert len(ollama.documents) == 1  # only the edited function


def test_model_change_misses_the_cache(repo, ollama, capsys, set_env):
    _search(repo, capsys)
    set_env(AXIOM_OLLAMA_MODEL="nomic-embed-text")
    ollama.inputs.clear()
    _search(repo, capsys)
    assert len([t for t in ollama.inputs if t.startswith("search_document: ")]) == 2


def test_cli_reuses_what_the_server_embedded(repo, ollama, capsys):
    worker = AnalysisWorker()
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    paths = [str(repo / "app.py")]
    asyncio.run(worker.analyze_paths("shared", paths, root=str(repo), full=True))
    assert len(ollama.documents) == 2
    ollama.inputs.clear()
    _search(repo, capsys)
    assert ollama.documents == []


def test_cache_is_capped_and_survives_damage(repo, ollama, capsys, monkeypatch):
    cache = get_settings().embed_cache_path
    _search(repo, capsys)
    entries = sorted(cache.glob("*/*"))
    assert len(entries) == 2 and not list(cache.glob("*/*.tmp"))
    entries[0].write_bytes(b"abc")  # not a float32 vector: ignored and rewritten
    ollama.inputs.clear()
    _search(repo, capsys)
    assert len(ollama.documents) == 1 and len(entries[0].read_bytes()) == 12 + 8

    monkeypatch.setattr(embed_service.scan_cache.prune, "__defaults__", (20,))  # one entry
    embedder = Embedder()
    asyncio.run(embedder.embed_batch_with_source(["another"]))
    assert len(list(cache.glob("*/*"))) == 1


def test_queries_are_not_cached(ollama):
    embedder = Embedder()
    asyncio.run(embedder.embed_query("secret question"))
    assert list(get_settings().embed_cache_path.glob("*/*")) == []


def test_unwritable_cache_does_not_break_embedding(ollama, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    assert embed_cache.store(blocker, "tag", [("t", [1.0])]) == 0


def test_embedded_text_does_not_depend_on_callers():
    """Regression: a re-index after the graph was built embedded a different text."""
    fn = ASTParser().parse_file("/p/a.py", SOURCE)[0]
    for url in ("http://127.0.0.1:11434", "http://remote.example:11434"):
        embedder = Embedder(get_settings().model_copy(update={"ollama_url": url}))
        fn.called_by = []
        before = embedder.build_input(fn)
        fn.called_by = ["main"]
        assert embedder.build_input(fn) == before and fn.called_by == ["main"]


# ── model not pulled ─────────────────────────────────
def test_cli_names_the_pull_command(repo, ollama, capsys):
    ollama.missing = True
    out = _search(repo, capsys)
    assert HINT in out.err and "send_invoice_email" in out.out


def test_analysis_and_search_api_with_a_missing_model(
    repo, ollama, caplog, client, make_user, make_project, worker
):
    ollama.missing = True
    real = AnalysisWorker()
    real.embedder, real.store = Embedder(), VectorStore(memory_only=True)
    with caplog.at_level(logging.WARNING, logger="axiom.services.embed_service"):
        graph, functions = asyncio.run(
            real.analyze_paths("nomodel", [str(repo / "app.py")], root=str(repo), full=True)
        )
    assert len(graph.nodes) == 2
    lines = [r.getMessage() for r in caplog.records if r.name == "axiom.services.embed_service"]
    assert len(lines) == 1 and HINT in lines[0]

    _, headers = make_user()
    pid = make_project(headers)
    worker.graphs[pid] = get_gnn().build_graph(functions)
    worker.functions[pid] = functions
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    body = client.get(f"/api/v1/search/{pid}?q=email", headers=headers).json()
    assert body["semantic"] is False and HINT in body["hint"] and body["results"]


def test_cached_probe_does_not_hide_an_outage(repo, ollama, monkeypatch):
    """Regression: the "is the provider back?" probe was answered from the cache while down."""
    worker = AnalysisWorker()
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    asyncio.run(worker.embedder.embed_with_source("probe"))  # as cached by an earlier outage
    ollama.missing = True
    args = ("down", [str(repo / "app.py")])
    asyncio.run(_analyze(worker, *args, root=str(repo)))
    hashed: list[str] = []
    monkeypatch.setattr(worker.embedder, "build_input", lambda f: hashed.append(f.id) or "x")
    worker.embedder._degraded_until = 0.0
    asyncio.run(_analyze(worker, *args, root=str(repo)))
    assert hashed == []


# ── review findings ──────────────────────────────────
def test_local_and_remote_ollama_never_share_vectors(set_env):
    """Regression: a loopback and a remote Ollama with one model got one tag, so source-form
    vectors were compared with descriptor-form ones after a switch."""
    set_env(AXIOM_EMBED_PROVIDER="ollama")
    local = Embedder().tag
    set_env(AXIOM_OLLAMA_URL="http://gpu.example:11434")
    assert Embedder().tag != local


@pytest.mark.parametrize(
    "damage",
    [
        lambda raw: raw[:-4],  # still a whole number of floats
        lambda raw: raw[:-1] + bytes([raw[-1] ^ 1]),
        lambda raw: b"",
    ],
)
def test_damaged_cache_entry_is_not_used(tmp_path, damage):
    embed_cache.store(tmp_path, "tag", [("t", [0.5, 0.25, 0.125])])
    path = embed_cache._path(tmp_path, "tag", "t")
    path.write_bytes(damage(path.read_bytes()))
    assert embed_cache.load(tmp_path, "tag", ["t"]) == [None]


def test_non_finite_vectors_are_not_served(tmp_path):
    embed_cache.store(tmp_path, "tag", [("a", [float("nan")]), ("b", [float("inf")])])
    assert embed_cache.load(tmp_path, "tag", ["a", "b"]) == [None, None]


def test_truncated_entry_is_embedded_again(repo, ollama, capsys):
    _search(repo, capsys)
    for path in get_settings().embed_cache_path.glob("*/*"):
        path.write_bytes(path.read_bytes()[:-4])
    ollama.inputs.clear()
    _search(repo, capsys)
    assert len(ollama.documents) == 2


def test_a_vector_of_the_wrong_size_counts_as_missing(repo, ollama):
    worker = _worker()
    args = ("dim", [str(repo / "app.py")])
    graph, _ = asyncio.run(_analyze(worker, *args, root=str(repo)))
    tag = worker.embedder.tag
    worker.store.delete_project("dim")
    for fn in (f for fns in worker._states["dim"].files.values() for f in fns):
        worker.store.upsert("dim", fn.id, [1.0], {"content_hash": fn.content_hash}, tag)
    asyncio.run(_analyze(worker, *args, root=str(repo)))
    for function_id in graph.nodes:
        assert worker.store.get("dim", function_id, 2, tag) is not None


def test_a_late_write_from_another_replica_is_redone(repo, ollama):
    """Regression: replica A's slow backfill overwrote B's newer vector for good."""
    a, b = _worker(), _worker()
    b.store = a.store  # one Chroma, two API processes
    paths = [str(repo / "app.py")]

    async def scenario():
        await _analyze(a, "r", paths, root=str(repo))
        old = {f.id: f for fns in a._states["r"].files.values() for f in fns}
        (repo / "app.py").write_text(SOURCE.replace("smtp.send", "mail.post"))
        await _analyze(b, "r", paths, root=str(repo))
        new = [f for fns in b._states["r"].files.values() for f in fns]
        edited = next(f for f in new if f.content_hash != old[f.id].content_hash)
        a._write_vector("r", old[edited.id], [9.0, 9.0], a.embedder.tag)  # lands late
        assert [f.id for f in await b._unindexed("r", b._states["r"].files)] == [edited.id]
        await _analyze(b, "r", paths, root=str(repo))
        assert await b._unindexed("r", b._states["r"].files) == []
        assert b.store.get("r", edited.id, 2, b.embedder.tag) == pytest.approx([1.0, 0.0])

    asyncio.run(scenario())


def test_on_save_with_nothing_missing_embeds_nothing(repo, ollama):
    worker = _worker()
    args = ("idle", [str(repo / "app.py")])

    async def scenario():
        await _analyze(worker, *args, root=str(repo))
        ollama.inputs.clear()
        await _analyze(worker, *args, root=str(repo))

    asyncio.run(scenario())
    assert ollama.inputs == []


def _stuck(worker):
    """Make the worker's backfill hang where it looks for missing vectors."""
    started = asyncio.Event()

    async def unindexed(*_):
        started.set()
        await asyncio.Event().wait()

    worker._unindexed = unindexed
    return started


@pytest.mark.parametrize("how", ["delete", "evict"])
def test_dropping_a_project_cancels_its_backfill(repo, ollama, monkeypatch, how):
    monkeypatch.setattr("axiom.workers.analysis_worker.MAX_PROJECTS", 1)
    worker = _worker()
    started = _stuck(worker)

    async def scenario():
        await worker.analyze_paths("gone", [str(repo / "app.py")], root=str(repo))
        await started.wait()
        task = worker._backfills["gone"]
        if how == "delete":
            await worker.drop_project("gone")
        else:  # a second project pushes the first out of memory
            await worker.analyze_paths("next", [str(repo / "app.py")], root=str(repo))
        await asyncio.wait({task}, timeout=2)
        cancelled = task.cancelled()
        task.cancel()
        assert cancelled and "gone" not in worker._backfills
        await worker.aclose()

    asyncio.run(scenario())


def test_the_stale_write_guard_does_not_grow(repo, ollama):
    worker = _worker()
    paths = [str(repo / "app.py")]

    async def scenario():
        await _analyze(worker, "grow", paths, root=str(repo))
        (repo / "app.py").write_text("def other():\n    return 1\n")  # edit one, remove the rest
        await _analyze(worker, "grow", paths, root=str(repo))

    asyncio.run(scenario())
    assert worker._latest == {} and not worker._writers


def test_model_switch_does_not_delay_the_health_update(repo, ollama, set_env, monkeypatch):
    """Regression: the whole project was re-embedded under its lock before anything was sent."""
    events: list[str] = []

    async def broadcast(_project, message):
        events.append(message["type"])

    monkeypatch.setattr("axiom.workers.analysis_worker.manager.broadcast", broadcast)
    paths = [str(repo / "app.py")]

    async def scenario():
        worker = _worker()
        await _analyze(worker, "slow", paths, root=str(repo), full=True)
        worker.embedder = Embedder(
            get_settings().model_copy(update={"ollama_model": "nomic-embed-text"})
        )
        worker.store.settings = worker.embedder.settings
        release = asyncio.Event()

        async def stuck(_text):
            await release.wait()
            return [1.0, 0.0], worker.embedder.tag

        monkeypatch.setattr(worker.embedder, "embed_with_source", stuck)
        events.clear()
        await asyncio.wait_for(
            worker.analyze_paths("slow", paths, root=str(repo), full=True), timeout=10
        )
        assert events.count("health_update") == 1
        assert not worker._states["slow"].lock.locked()
        release.set()
        await asyncio.gather(*worker._backfills.values())
        ids = set(worker._states["slow"].graph.nodes)
        assert worker.store.indexed_ids("slow", worker.embedder.tag) == ids

    asyncio.run(scenario())


def test_slow_backfill_never_overwrites_an_edited_function(repo, ollama):
    worker = _worker()

    async def scenario():
        _, functions = await _analyze(worker, "edit", [str(repo / "app.py")], root=str(repo))
        old = functions[0]
        with worker._writing("edit"):  # the slow backfill is still running
            (repo / "app.py").write_text(SOURCE.replace("smtp.send", "mail.post"))
            await _analyze(worker, "edit", [str(repo / "app.py")], root=str(repo))
            worker._write_vector("edit", old, [9.0, 9.0], worker.embedder.tag)  # arrives late
            assert worker.store.get("edit", old.id, 2, worker.embedder.tag) != pytest.approx(
                [0.7071, 0.7071], abs=1e-3
            )
        with worker._writing("edit"):  # a write still on its way when the project is deleted
            await worker.drop_project("edit")
            worker._write_vector("edit", functions[1], [1.0, 0.0], worker.embedder.tag)
        assert worker.store.indexed_ids("edit", worker.embedder.tag) == set()

    asyncio.run(scenario())


def test_shutdown_cancels_background_indexing(repo, ollama, monkeypatch):
    worker = _worker()

    async def forever(*_args, **_kw):
        await asyncio.sleep(3600)

    async def scenario():
        monkeypatch.setattr(worker, "_unindexed", forever)
        await worker.analyze_paths("stop", [str(repo / "app.py")], root=str(repo))
        await asyncio.sleep(0)
        [task] = worker._backfills.values()
        await worker.aclose()
        assert task.cancelled()

    asyncio.run(scenario())


def test_lexical_index_is_written_in_one_batch(repo, monkeypatch):
    store = VectorStore(memory_only=True)
    batches: list[int] = []
    real = store.upsert_many
    monkeypatch.setattr(
        store, "upsert_many", lambda p, rows, tag: batches.append(len(rows)) or real(p, rows, tag)
    )
    functions = ASTParser().parse_file(str(repo / "app.py"))
    search.index_lexical(Embedder(), store, "p", functions)
    assert batches == [2]


def test_a_hashless_vector_of_a_removed_function_does_not_hide_a_missing_one(repo, ollama):
    worker = _worker()
    args = ("orphan", [str(repo / "app.py")])

    async def scenario():
        _, functions = await _analyze(worker, *args, root=str(repo))
        tag, lost = worker.embedder.tag, functions[0]
        worker.store.delete_functions("orphan", [lost.id])
        worker.store.upsert("orphan", "removed", [1.0, 0.0], {}, tag)
        await _analyze(worker, *args, root=str(repo))
        assert worker.store.get("orphan", lost.id, 2, tag) is not None

    asyncio.run(scenario())


def test_deleted_projects_are_not_remembered_forever(repo, ollama):
    worker = _worker()

    async def scenario():
        await _analyze(worker, "bye", [str(repo / "app.py")], root=str(repo))
        await worker.drop_project("bye")

    asyncio.run(scenario())
    assert worker._deleted == set() and not worker._writers


def test_a_hashless_vector_never_counts_as_present():
    store = VectorStore(memory_only=True)
    for function_id in ("current", "removed"):
        store.upsert("p", function_id, [1.0, 0.0], {}, "tag")
    assert store.indexed_ids("p", "tag", 2, {"current": "h"}) == set()


def test_the_fast_path_compares_ids_not_counts(repo, ollama, monkeypatch):
    worker = _worker()
    args = ("ids", [str(repo / "app.py")])

    async def scenario():
        _, functions = await _analyze(worker, *args, root=str(repo))
        others = {f.id for f in functions[1:]} | {"someone-else"}  # same count, one id wrong
        monkeypatch.setattr(worker.store, "indexed_ids", lambda *_: others)
        missing = await worker._unindexed("ids", worker._states["ids"].files)
        assert [f.id for f in missing] == [functions[0].id]

    asyncio.run(scenario())


def test_a_project_deleted_during_a_write_is_forgotten_once_the_write_lands(repo, ollama):
    worker = _worker()
    arrived, proceed = threading.Event(), threading.Event()
    write = worker._write_vector

    def slow(*a):
        arrived.set()
        assert proceed.wait(10)
        write(*a)

    async def scenario():
        _, functions = await _analyze(worker, "late", [str(repo / "app.py")], root=str(repo))
        worker.store.delete_project("late")
        worker._write_vector = slow
        job = asyncio.create_task(
            worker._embed_functions(
                "late", functions[:1], "", worker._states["late"], progress=False
            )
        )
        assert await asyncio.to_thread(arrived.wait, 10)
        await worker.drop_project("late")
        assert worker._deleted == {"late"}  # the write is still on its way
        proceed.set()
        await job
        assert worker._deleted == set() and not worker._writers
        assert worker.store.indexed_ids("late", worker.embedder.tag) == set()

    asyncio.run(scenario())
