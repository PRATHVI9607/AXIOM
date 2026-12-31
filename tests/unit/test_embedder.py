"""Unit tests for the embedding engine: fallback, privacy routing, batching (PRD §7.2)."""

import json
import math
from types import SimpleNamespace

import httpx
import pytest

from axiom.core.config import get_settings
from axiom.services.embed_service import (
    Embedder,
    hash_embedding,
    is_loopback_url,
    model_prefixes,
    vector_tag,
)
from axiom.services.vector_store import VectorStore


def _settings(**kw):
    base = dict(
        embed_provider="ollama",
        ollama_url="http://localhost:11434",
        ollama_model="m",
        openai_api_key="",
        air_gapped=False,
        embed_cache_path=None,
    )
    return SimpleNamespace(**{**base, **kw})


def _fn(**kw):
    base = dict(
        function_name="charge",
        qualified_name="Billing.charge",
        language="python",
        file_path="b.py",
        source_text="def charge(self, user, amount):\n    SECRET_TOKEN = 'abc'\n    return pay(user)",
        calls=["pay", "log"],
        called_by=["main"],
        imports=["stripe"],
    )
    return SimpleNamespace(**{**base, **kw})


def cos(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_fallback_deterministic_normalized_768():
    a = hash_embedding("hello world")
    assert a == hash_embedding("hello world") == Embedder._embed_fallback("hello world")
    assert len(a) == 768
    assert math.isclose(math.sqrt(sum(v * v for v in a)), 1.0, rel_tol=1e-6)


def test_fallback_similar_code_more_similar():
    base = hash_embedding("def parse_user_name(user): return user.name.strip()")
    near = hash_embedding("def parse_user_email(user): return user.email.strip()")
    far = hash_embedding("socket connect listen accept packet retry timeout")
    assert cos(base, near) > cos(base, far)
    assert hash_embedding("") != hash_embedding("a")


def test_loopback_detection():
    assert is_loopback_url("http://localhost:1/x")
    assert is_loopback_url("http://127.0.0.1:1")
    assert is_loopback_url("http://[::1]:11434")
    assert not is_loopback_url("http://10.0.0.5:11434")
    assert not is_loopback_url("https://ollama.example.com")


def test_local_ollama_sends_source_remote_does_not():
    local = Embedder(_settings())
    assert "SECRET_TOKEN" in local.build_input(_fn())
    remote = Embedder(_settings(ollama_url="http://10.1.2.3:11434"))
    text = remote.build_input(_fn())
    assert "SECRET_TOKEN" not in text and "return pay" not in text
    assert (
        "Billing.charge" in text and "user, amount" in text and "pay" in text and "stripe" in text
    )
    assert "self" not in text.split("parameters:")[1].split("\n")[0]


def test_openai_never_sends_source():
    e = Embedder(_settings(embed_provider="openai", openai_api_key="k"))
    assert not e.sends_source
    assert "SECRET_TOKEN" not in e.build_input(_fn())


def test_air_gapped_never_sends_source():
    assert not Embedder(_settings(air_gapped=True)).sends_source


def test_prompt_includes_context_and_truncates():
    e = Embedder(_settings())
    p = e.build_prompt("def f(): pass", "x.py", "python", ["caller_a"])
    assert "x.py" in p and "python" in p and "caller_a" in p
    long = e.build_prompt("\n".join(f"l{i}" for i in range(200)), "x.py", "python", [])
    assert "truncated" in long


async def test_air_gapped_uses_fallback_without_network():
    e = Embedder(_settings(air_gapped=True))
    vecs = await e.embed_batch_with_source(["a", "b"])
    assert [t for _, t in vecs] == ["fallback"] * 2 and len(vecs[0][0]) == 768


async def test_provider_down_falls_back_and_trips_breaker():
    e = Embedder(_settings(ollama_url="http://127.0.0.1:1"))
    vec, tag = await e.embed_with_source("x")
    assert tag == "fallback" and len(vec) == 768
    assert e._degraded_until > 0
    await e.aclose()


async def test_openai_real_batch_and_order():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(req.content)
        seen.append(body["input"])
        data = [
            {"index": i, "embedding": [float(i)] * 4} for i in reversed(range(len(body["input"])))
        ]
        return httpx.Response(200, json={"data": data})

    e = Embedder(_settings(embed_provider="openai", openai_api_key="k"))
    e._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = await e.embed_batch(["a", "b", "c"], batch_size=2)
    assert seen == [["a", "b"], ["c"]]  # honors batch_size, one request per batch
    assert out == [[0.0] * 4, [1.0] * 4, [0.0] * 4]
    await e.aclose()


async def test_openai_missing_key_falls_back():
    e = Embedder(_settings(embed_provider="openai"))
    _, tag = await e.embed_with_source("x")
    assert tag == "fallback"


async def test_ollama_batches_through_api_embed():
    seen: list[tuple[str, list[str]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append((req.url.path, body["input"]))
        return httpx.Response(200, json={"embeddings": [[1.0, 2.0]] * len(body["input"])})

    e = Embedder(_settings())
    e._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = await e.embed_batch_with_source(["a", "b", "c"])
    assert out == [([1.0, 2.0], e.tag)] * 3
    assert seen == [("/api/embed", ["a", "b", "c"])]  # one request for the whole batch
    assert await e.embed_batch([]) == []
    await e.aclose()


# ── vector store (memory fallback) ───────────────────
@pytest.fixture
def store():
    return VectorStore(_settings(chroma_url="http://127.0.0.1:1"), memory_only=True)


def test_store_query_namespacing_and_delete(store):
    a, b = hash_embedding("alpha beta"), hash_embedding("zeta omega")
    store.upsert("p1", "f1", a, {"k": "v", "skip": [1]})
    store.upsert("p1", "f2", b, {})
    store.upsert("p2", "f1", a, {})
    res = store.query_similar("p1", a, top_k=2)
    assert [r["function_id"] for r in res] == ["f1", "f2"]
    assert res[0]["distance"] < 1e-5 and res[0]["metadata"]["project_id"] == "p1"
    assert store.get("p1", "f1", 768) is not None and store.get("p1", "nope", 768) is None
    store.delete_functions("p1", ["f1"])
    assert [r["function_id"] for r in store.query_similar("p1", a)] == ["f2"]
    store.delete_project("p1")
    assert store.query_similar("p1", a) == []
    assert len(store.query_similar("p2", a)) == 1  # other project untouched


def test_store_separates_dimensions_and_providers(store):
    store.upsert("p", "f", [1.0, 0.0], {}, provider="openai")
    store.upsert("p", "f", [1.0, 0.0, 0.0], {}, provider="openai")
    assert store.query_similar("p", [1.0, 0.0], provider="openai")[0]["function_id"] == "f"
    assert store.query_similar("p", [1.0, 0.0], provider="ollama") == []


def test_store_chroma_failure_degrades():
    class Boom:
        def get_or_create_collection(self, **_):
            raise RuntimeError("down")

    s = VectorStore(_settings(chroma_url="http://127.0.0.1:1"))
    s._client, s._chroma_ok = Boom(), True
    s.upsert("p", "f", [1.0, 0.0], {})
    assert s._chroma_ok is False
    assert s.query_similar("p", [1.0, 0.0])[0]["function_id"] == "f"


def test_chroma_metadata_never_has_source(store):
    meta = {"id": "i", "source_text": "SECRET", "docstring": "d", "lines": 3, "file_path": "a.py"}
    store.upsert("p", "f", [1.0, 0.0], meta)
    stored = store.query_similar("p", [1.0, 0.0])[0]["metadata"]
    assert "source_text" not in stored and "docstring" not in stored
    assert stored["lines"] == 3 and stored["project_id"] == "p"


def test_loopback_ollama_client_ignores_proxy_env():
    assert Embedder(_settings())._client_().trust_env is False
    assert Embedder(_settings(embed_provider="openai"))._client_().trust_env is True


async def test_ollama_404_falls_back_to_legacy_endpoint():
    paths: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        paths.append(req.url.path)
        if req.url.path == "/api/embed":
            return httpx.Response(404)
        return httpx.Response(200, json={"embedding": [3.0, 4.0]})

    e = Embedder(_settings())
    e._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = await e.embed_batch_with_source(["a", "b"])
    assert out == [([3.0, 4.0], e.tag)] * 2
    await e.embed_batch_with_source(["c"])
    assert paths == ["/api/embed", "/api/embeddings", "/api/embeddings", "/api/embeddings"]
    await e.aclose()


async def test_cold_timeout_only_for_first_request():
    timeouts: list[float | None] = []

    def handler(req: httpx.Request) -> httpx.Response:
        timeouts.append(req.extensions["timeout"]["read"])
        return httpx.Response(200, json={"embeddings": [[1.0]]})

    e = Embedder(_settings())
    e._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await e.embed_batch_with_source(["a"])
    await e.embed_batch_with_source(["b"])
    assert timeouts == [120.0, 20.0]
    await e.aclose()


# ── prefixes, query routing and vector-space identity ────────────────
def _recorder(embedder):
    sent: list[list[str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        sent.append(body["input"])
        data = [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0]] * len(data), "data": data})

    embedder._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return sent


@pytest.mark.parametrize("model", ["nomic-embed-text", "qwen3-embedding:0.6b", "embeddinggemma"])
async def test_query_and_document_prefixes(model):
    e = Embedder(_settings(ollama_model=model))
    sent = _recorder(e)
    query, document = model_prefixes(model)
    await e.embed_batch_with_source(["doc"])
    vec, tag = await e.embed_query("find it")
    assert sent == [[document + "doc"], [query + "find it"]]
    assert query and tag == e.tag and vec == [1.0, 0.0]
    await e.aclose()


async def test_unknown_model_and_openai_get_no_prefix():
    for kw in ({"ollama_model": "other"}, {"embed_provider": "openai", "openai_api_key": "k"}):
        e = Embedder(_settings(**kw))
        sent = _recorder(e)
        await e.embed_query("q")
        assert sent == [["q"]]
        await e.aclose()


@pytest.mark.parametrize(
    "kw",
    [
        {"embed_provider": "openai", "openai_api_key": "k"},
        {"ollama_url": "http://gpu.example.com:11434", "ollama_model": "nomic-embed-text"},
    ],
)
async def test_remote_provider_never_receives_source(kw):
    e = Embedder(_settings(**kw))
    sent = _recorder(e)
    await e.embed_with_source(e.build_input(_fn()))
    await e.embed_query("where do we charge users")
    wire = json.dumps(sent)
    assert "SECRET_TOKEN" not in wire and "return pay(user)" not in wire
    assert "where do we charge users" in wire
    await e.aclose()


async def test_air_gapped_query_stays_local():
    e = Embedder(_settings(air_gapped=True))
    sent = _recorder(e)
    _, tag = await e.embed_query("q")
    assert tag == "fallback" and sent == []
    await e.aclose()


def test_vector_tag_separates_models_sharing_a_dimension():
    tags = {
        vector_tag(_settings(ollama_model=m))
        for m in ("nomic-embed-text", "embeddinggemma", "a:b", "a-b")
    }
    assert len(tags) == 4
    assert vector_tag(_settings(ollama_model="m:latest")) == vector_tag(_settings())
    assert vector_tag(_settings(air_gapped=True)) == "fallback"


def test_model_switch_never_queries_the_old_collection():
    """Regression: collections were named by provider and size only, so two 768-d models mixed."""
    old = _settings(ollama_model="nomic-embed-text", chroma_url="http://127.0.0.1:1")
    new = _settings(ollama_model="embeddinggemma", chroma_url="http://127.0.0.1:1")
    store = VectorStore(old, memory_only=True)
    store.upsert("p", "f", [1.0, 0.0], {}, vector_tag(old))
    store.upsert("p", "g", [1.0, 0.0], {}, "ollama")  # pre-upgrade collection name
    assert [h["function_id"] for h in store.similar("p", "f")[0]] == ["f"]
    store.settings = new
    assert store.similar("p", "f") == ([], False) == store.similar("p", "g")
    assert store.search("p", [1.0, 0.0], 5, vector_tag(new)) == []
    assert store.indexed_ids("p", vector_tag(new)) == set()
    store.delete_project("p")  # cleanup still reaches every collection
    store.settings = old
    assert store.similar("p", "f") == ([], False)


async def test_missing_model_is_not_mistaken_for_an_old_ollama(caplog):
    """Regression: any 404 switched to the legacy endpoint for good, even a model not yet pulled."""
    paths: list[str] = []
    pulled = False

    def handler(req: httpx.Request) -> httpx.Response:
        paths.append(req.url.path)
        if pulled:
            return httpx.Response(200, json={"embeddings": [[1.0]]})
        return httpx.Response(404, json={"error": "model 'm' not found"})

    e = Embedder(_settings())
    e._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    _, tag = await e.embed_with_source("a")
    assert tag == "fallback" and "ollama pull m" in caplog.text
    pulled, e._degraded_until = True, 0.0
    _, tag = await e.embed_with_source("a")
    assert tag == e.tag and paths == ["/api/embed", "/api/embed"]
    await e.aclose()


def test_the_removed_similar_edges_switch_still_loads_and_does_nothing(set_env):
    """An old deployment's AXIOM_SEMANTIC_EDGES must not stop the server from starting."""
    set_env(AXIOM_SEMANTIC_EDGES="1")
    assert not hasattr(get_settings(), "semantic_edges")
