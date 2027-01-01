"""Natural-language code search: GET /api/v1/search/{project_id} and `axiom search`."""

from __future__ import annotations

import pytest

from axiom import cli
from axiom.core.config import environment_settings
from axiom.services.ast_service import ASTParser
from axiom.services.embed_service import Embedder
from axiom.services.gnn_service import get_gnn
from axiom.services.search import bm25, fuse, search_functions
from axiom.services.vector_store import VectorStore

SOURCE = """def send_invoice_email(customer):
    return smtp.send(customer.email)


def parse_config_file(path):
    return yaml.safe_load(open(path))
"""


def _project(client, make_user, make_project, worker):
    _, headers = make_user()
    pid = make_project(headers)
    fns = ASTParser().parse_file("/p/app.py", SOURCE)
    worker.graphs[pid] = get_gnn().build_graph(fns)
    worker.functions[pid] = fns
    worker.embedder = Embedder()
    worker.store = VectorStore(memory_only=True)
    return pid, headers


def _ollama(monkeypatch, set_env, fail=False):
    """Provider on, with a fake model: a text about email points one way, everything else another."""
    set_env(AXIOM_EMBED_PROVIDER="ollama")

    async def embed(self, texts):
        if fail:
            raise RuntimeError("down")
        return [[1.0, 0.0] if "email" in t else [0.0, 1.0] for t in texts]

    monkeypatch.setattr(Embedder, "_embed_ollama", embed)


def test_search_lexical_fallback_answers_and_says_so(client, make_user, make_project, worker):
    pid, headers = _project(client, make_user, make_project, worker)
    body = client.get(f"/api/v1/search/{pid}?q=parse config file&k=1", headers=headers).json()
    assert body["semantic"] is False and body["indexed"] == body["total"] == 2
    [hit] = body["results"]
    assert hit["label"] == "parse_config_file" and hit["start_line"] == 5
    assert set(hit) == {"function_id", "label", "file_path", "start_line", "score", "risk_score"}


def test_search_semantic_uses_indexed_vectors(
    client, make_user, make_project, worker, monkeypatch, set_env
):
    _ollama(monkeypatch, set_env)
    pid, headers = _project(client, make_user, make_project, worker)
    url = f"/api/v1/search/{pid}?q=who sends email"
    early = client.get(url, headers=headers).json()  # backfill not there yet: match words
    assert early["semantic"] is False and early["indexed"] == 0 and early["hint"]
    assert [r["label"] for r in early["results"]] == ["send_invoice_email"]
    first = worker.functions[pid][0]
    meta = {"content_hash": first.content_hash}
    worker.store.upsert(pid, first.id, [1.0, 0.0], meta, worker.embedder.tag)
    worker.store.upsert(pid, "deleted-function", [1.0, 0.0], {}, worker.embedder.tag)
    body = client.get(url, headers=headers).json()
    assert body["semantic"] is True and body["indexed"] == 1
    assert [r["function_id"] for r in body["results"]] == [first.id]
    assert body["results"][0]["score"] == 1.0


def test_search_auth_ownership_and_not_analyzed(client, make_user, make_project, worker):
    pid, headers = _project(client, make_user, make_project, worker)
    assert client.get(f"/api/v1/search/{pid}?q=x").status_code == 401
    _, other = make_user()
    assert client.get(f"/api/v1/search/{pid}?q=x", headers=other).status_code == 404
    worker.graphs.clear()
    assert client.get(f"/api/v1/search/{pid}?q=x", headers=headers).status_code == 409


@pytest.mark.parametrize(
    "qs", ["", "q=", "q=%20%20", "q=" + "a" * 501, "q=x&k=0", "q=x&k=51", "q=x&k=abc"]
)
def test_search_bad_input(client, make_user, make_project, worker, qs):
    pid, headers = _project(client, make_user, make_project, worker)
    assert client.get(f"/api/v1/search/{pid}?{qs}", headers=headers).status_code == 422


@pytest.fixture
def cli_repo(tmp_path):
    (tmp_path / "app.py").write_text(SOURCE)
    yield tmp_path
    environment_settings.cache_clear()


def test_cli_search_lexical(cli_repo, capsys):
    assert cli.main(["search", "parse config file", "--path", str(cli_repo), "-k", "1"]) == 0
    out = capsys.readouterr()
    where, name, score = out.out.split()
    assert (where, name) == ("app.py:5", "parse_config_file") and float(score) > 0
    assert "shared words only" in out.err


def test_cli_search_semantic(cli_repo, capsys, monkeypatch, set_env):
    _ollama(monkeypatch, set_env)
    assert cli.main(["search", "email a customer", "--path", str(cli_repo)]) == 0
    out = capsys.readouterr()
    assert out.out.splitlines()[0] == "app.py:1  send_invoice_email  1.000"
    assert out.err == ""


def test_cli_search_provider_down_is_lexical(cli_repo, capsys, monkeypatch, set_env):
    _ollama(monkeypatch, set_env, fail=True)
    assert cli.main(["search", "parse config", "--path", str(cli_repo)]) == 0
    out = capsys.readouterr()
    assert "parse_config_file" in out.out.splitlines()[0] and "shared words only" in out.err


@pytest.mark.parametrize("args", [[" "], ["x" * 501], ["q", "-k", "0"], ["q", "--path", "/nope"]])
def test_cli_search_bad_input(args, capsys):
    assert cli.main(["search", *args]) == 2
    assert "error:" in capsys.readouterr().err


async def test_outdated_vectors_are_left_out_of_the_hits():
    old = ASTParser().parse_file("/p/app.py", SOURCE)
    new = ASTParser().parse_file("/p/app.py", SOURCE.replace("smtp.send", "mail.post"))
    embedder, store = Embedder(), VectorStore(memory_only=True)

    async def embed_query(_):
        return [1.0, 0.0], "model"

    embedder.embed_query = embed_query  # type: ignore[method-assign]
    for before, now, vector in zip(old, new, ([1.0, 0.0], [0.0, 1.0]), strict=True):
        store.upsert("p", now.id, vector, {"content_hash": before.content_hash}, "model")
    found = await search_functions(embedder, store, "p", new, "zzz", 2)
    assert [f.id for f, _ in found.hits] == [new[1].id] and found.indexed == 1


def test_bm25_ranks_by_the_words_a_function_is_written_with():
    functions = ASTParser().parse_file("/p/app.py", SOURCE)
    assert [i for i, _ in bm25(functions, "parse the config file")] == [functions[1].id]
    assert bm25(functions, "zzz") == []


def test_fusion_keeps_the_best_embedding_hit_first_and_lets_words_reorder_the_rest():
    ranked = fuse(["a", "b", "c"], ["c", "d"])
    assert [i for i, _ in ranked] == ["a", "c", "b", "d"]
    assert ranked[0][1] == 1.0 and all(0 < score < 1 for _, score in ranked[1:])
    assert fuse([], ["x"])[0][0] == "x"
