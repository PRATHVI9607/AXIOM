"""Embedding cache and a not-yet-pulled model, against a fake Ollama (CLI, worker and API)."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from pathlib import Path

import httpx
import numpy as np
import pytest

from axiom import cli
from axiom.core.config import get_settings
from axiom.services import embed_cache, embed_service, search
from axiom.services.ast_service import ASTParser
from axiom.services.embed_service import Embedder
from axiom.services.gnn_service import get_gnn, semantic_edges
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


# ── SIMILAR-edge thresholds ──────────────────────────
def test_threshold_table_matches_the_calibration():
    path = Path(__file__).parents[2] / "eval" / "embed" / "thresholds.json"
    calibrated = json.loads(path.read_text())
    table = {
        (model, mode): row["threshold"]
        for mode in ("source", "descriptor")
        for model, row in calibrated[mode].items()
    }
    assert table == embed_service.SIMILAR_THRESHOLDS


@pytest.mark.parametrize(
    "env,expected",
    [
        ({"AXIOM_OLLAMA_MODEL": "nomic-embed-text:latest"}, ("nomic-embed-text", "source")),
        ({"AXIOM_OLLAMA_URL": "http://gpu.example:11434"}, ("qwen3-embedding:0.6b", "descriptor")),
        ({"AXIOM_OLLAMA_MODEL": "qwen3-embedding:8b"}, None),
        ({"AXIOM_EMBED_PROVIDER": "openai"}, None),
    ],
)
def test_threshold_is_per_model_and_input_form(set_env, env, expected):
    set_env(**{"AXIOM_EMBED_PROVIDER": "ollama", **env})
    want = embed_service.SIMILAR_THRESHOLDS[expected] if expected else None
    assert Embedder().similar_threshold == want


def test_uncalibrated_model_keeps_nearest_neighbours_and_warns(repo, ollama, set_env, caplog):
    set_env(AXIOM_OLLAMA_MODEL="other-model", AXIOM_SEMANTIC_EDGES="1")
    worker = AnalysisWorker()
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    with caplog.at_level(logging.WARNING, logger="axiom.workers.analysis_worker"):
        graph, _ = asyncio.run(
            worker.analyze_paths("unk", [str(repo / "app.py")], root=str(repo), full=True)
        )
    assert [e.type for e in graph.edges] == ["SEMANTICALLY_SIMILAR"]
    assert "No calibrated similarity threshold" in caplog.text


@pytest.mark.parametrize("model,linked", [("qwen3-embedding:0.6b", False), ("other-model", True)])
def test_the_worker_applies_the_model_table(repo, ollama, set_env, monkeypatch, model, linked):
    """Cosine 0.92 is under qwen3's cut-off; an uncalibrated model has none (top-k bounds it)."""
    set_env(AXIOM_OLLAMA_MODEL=model, AXIOM_SEMANTIC_EDGES="1")
    vectors = iter([[1.0, 0.0], [0.92, 0.3919]])

    async def embed(self, texts):
        return [next(vectors) for _ in texts]

    monkeypatch.setattr(Embedder, "_embed_ollama", embed)
    worker = AnalysisWorker()
    worker.embedder, worker.store = Embedder(), VectorStore(memory_only=True)
    graph, _ = asyncio.run(
        worker.analyze_paths(model, [str(repo / "app.py")], root=str(repo), full=True)
    )
    assert bool([e for e in graph.edges if e.type == "SEMANTICALLY_SIMILAR"]) is linked


def test_edges_are_bounded_even_without_a_cut_off():
    """The cut-off has no default: every caller says which one, and top-k always bounds."""
    assert (
        inspect.signature(semantic_edges).parameters["threshold"].default is inspect.Parameter.empty
    )
    n = 50
    edges = semantic_edges([f"{i:02d}" for i in range(n)], np.ones((n, 4)), None)
    assert 0 < len(edges) <= 3 * n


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
    for function_id in graph.nodes:
        worker.store.upsert("dim", function_id, [1.0], {}, tag)
    asyncio.run(_analyze(worker, *args, root=str(repo)))
    assert worker.store.indexed_ids("dim", tag, 2) == set(graph.nodes)


def test_model_switch_does_not_delay_the_health_update(repo, ollama, set_env, monkeypatch):
    """Regression: the whole project was re-embedded under its lock before anything was sent."""
    set_env(AXIOM_SEMANTIC_EDGES="1")
    events: list[tuple[str, int]] = []

    async def broadcast(_project, message):
        events.append((message["type"], message.get("edges", 0)))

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
        assert [t for t, _ in events].count("health_update") == 1
        assert not worker._states["slow"].lock.locked()
        before = worker._states["slow"].version
        release.set()
        await asyncio.gather(*worker._backfills.values())
        assert worker._states["slow"].version == before + 1  # the edges came back
        assert events[-1] == ("health_update", 1)

    asyncio.run(scenario())


def test_slow_backfill_never_overwrites_an_edited_function(repo, ollama):
    worker = _worker()

    async def scenario():
        _, functions = await _analyze(worker, "edit", [str(repo / "app.py")], root=str(repo))
        old = functions[0]
        (repo / "app.py").write_text(SOURCE.replace("smtp.send", "mail.post"))
        await _analyze(worker, "edit", [str(repo / "app.py")], root=str(repo))
        worker._write_vector("edit", old, [9.0, 9.0], worker.embedder.tag)  # arrives late
        assert worker.store.get("edit", old.id, 2, worker.embedder.tag) != pytest.approx(
            [0.7071, 0.7071], abs=1e-3
        )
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


@pytest.mark.parametrize(
    "model,measured",
    [
        ("embeddinggemma:300m", "embeddinggemma"),
        ("embeddinggemma:latest", "embeddinggemma"),
        ("nomic-embed-text:v1.5", "nomic-embed-text"),
        ("qwen3-embedding:0.6b-q8_0", "qwen3-embedding:0.6b"),
        ("qwen3-embedding:0.6b-fp16", None),  # other weights: never measured
        ("qwen3-embedding:latest", None),  # that is the 8b model
    ],
)
def test_threshold_aliases_name_the_measured_weights(set_env, model, measured):
    set_env(AXIOM_EMBED_PROVIDER="ollama", AXIOM_OLLAMA_MODEL=model)
    want = embed_service.SIMILAR_THRESHOLDS[(measured, "source")] if measured else None
    assert Embedder().similar_threshold == want


def test_uncalibrated_model_is_warned_about_once(repo, ollama, set_env, caplog):
    set_env(AXIOM_OLLAMA_MODEL="other-model", AXIOM_SEMANTIC_EDGES="1")
    worker = _worker()

    async def scenario():
        await _analyze(worker, "a", [str(repo / "app.py")], root=str(repo), full=True)
        await _analyze(worker, "b", [str(repo / "app.py")], root=str(repo), full=True)

    with caplog.at_level(logging.WARNING, logger="axiom.workers.analysis_worker"):
        asyncio.run(scenario())
    assert caplog.text.count("No calibrated similarity threshold") == 1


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
