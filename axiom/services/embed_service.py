"""LLM semantic embedding engine with Ollama / OpenAI / local fallback (PRD §7.2).

Privacy (Critical Rule #1): raw source text is only ever sent to a LOOPBACK
Ollama. For any non-loopback endpoint (OpenAI always; Ollama when its URL host is
not localhost/127.0.0.1/::1) a source-free structural descriptor is embedded
instead: language, qualified name, parameter names, called identifiers, imported
modules and size counts. Docstrings and bodies are never included. With
``air_gapped`` set only the offline hashing fallback runs.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import time
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlparse

import httpx

from axiom.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

FALLBACK_DIM = 768
FALLBACK_TAG = "fallback"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_LOCAL_LINES = 50
BREAKER_COOLDOWN_S = 30.0
OPENAI_URL = "https://api.openai.com/v1/embeddings"
OPENAI_MODEL = "text-embedding-3-small"

PROMPT_TEMPLATE = (
    "You are analyzing source code. Describe the semantic purpose and behavior of this "
    "function in terms of: (1) what it does, (2) what external systems it touches, "
    "(3) preconditions, (4) postconditions.\n\n"
    "Function source:\n{source}\n\nFile: {file_path} ({language})\nCalled by: {callers}"
)

# model family -> (query prefix, document prefix), from each model's card
PREFIXES: dict[str, tuple[str, str]] = {
    "nomic-embed-text": ("search_query: ", "search_document: "),
    "qwen3-embedding": (
        "Instruct: Given a natural language description, retrieve the code function that"
        " implements it\nQuery:",
        "",
    ),
    "embeddinggemma": ("task: code retrieval | query: ", "title: none | text: "),
}

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")
_CAMEL_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")
_PARAMS_RE = re.compile(r"\(([^)]*)\)")
_LITERAL_RE = re.compile(r"""(["'`])(?:\\.|(?!\1).)*(?:\1|$)""")


def is_loopback_url(url: str) -> bool:
    """True when the URL's host is a loopback address."""
    return (urlparse(url).hostname or "").lower() in LOOPBACK_HOSTS


def _tokens(text: str) -> list[str]:
    """Lower-cased sub-word tokens (snake/camel split) of identifiers in text."""
    out: list[str] = []
    for ident in _TOKEN_RE.findall(text):
        parts = [p.lower() for p in _CAMEL_RE.findall(ident)] or [ident.lower()]
        out.extend(parts)
    return out


def hash_embedding(text: str, dim: int = FALLBACK_DIM) -> list[float]:
    """Deterministic L2-normalised feature-hashing embedding over token 1-/2-grams.

    Offline and not truly semantic, but texts sharing identifiers get similar vectors.
    """
    vec = [0.0] * dim
    toks = _tokens(text)
    grams = toks + [f"{a} {b}" for a, b in zip(toks, toks[1:], strict=False)]
    for g in grams:
        h = int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "big")
        vec[h % dim] += 1.0 if (h >> 63) & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:  # empty text: stable non-zero unit vector
        vec[0] = 1.0
        return vec
    return [v / norm for v in vec]


def model_prefixes(model: str) -> tuple[str, str]:
    """(query prefix, document prefix) for an Ollama model name; empty for unknown models."""
    family = model.rsplit("/", 1)[-1].split(":", 1)[0]
    return PREFIXES.get(family, ("", ""))


def vector_tag(settings: Settings) -> str:
    """Identity of the configured vector space; names the collection its vectors live in.

    Changes with the provider, the model or the document prefix, so vectors from different
    spaces are never compared (two models may well share a dimension).
    """
    if settings.embed_provider == "local" or settings.air_gapped:
        return FALLBACK_TAG
    if settings.embed_provider == "openai":
        model, prefix = OPENAI_MODEL, ""
    else:
        model = settings.ollama_model.removesuffix(":latest")
        prefix = model_prefixes(model)[1]
    slug = re.sub(r"[^A-Za-z0-9.-]", "-", model)[-24:]
    digest = hashlib.blake2b(f"{model}\0{prefix}".encode(), digest_size=4).hexdigest()
    return f"{settings.embed_provider}-{slug}-{digest}"


def _ollama_error(resp: httpx.Response) -> str | None:
    """Ollama's JSON error message; None for a plain-text body (an unknown route)."""
    try:
        return str(resp.json()["error"])
    except (ValueError, KeyError, TypeError):
        return None


class Embedder:
    """Generates semantic embeddings for functions with safe fallbacks."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.provider = self.settings.embed_provider
        self._client: httpx.AsyncClient | None = None
        # Circuit breaker: after a provider failure, use the fallback until this time.
        self._degraded_until = 0.0
        self._warm = False  # True after the first successful Ollama request (model loaded)
        self._legacy_ollama = False  # Ollama < 0.3.4 has no /api/embed

    # ── routing ─────────────────────────────────────────
    @property
    def sends_source(self) -> bool:
        """True only when the active provider is a local Ollama that may see raw source."""
        return (
            self.provider == "ollama"
            and not self.settings.air_gapped
            and is_loopback_url(self.settings.ollama_url)
        )

    @property
    def tag(self) -> str:
        """Collection tag of the configured vector space (see :func:`vector_tag`)."""
        return vector_tag(self.settings)

    @property
    def degraded(self) -> bool:
        """True while the circuit breaker routes everything to the hashing fallback."""
        return time.monotonic() < self._degraded_until

    def _client_(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(20.0, connect=2.0),
                # Source goes to loopback Ollama: never via HTTP(S)_PROXY.
                trust_env=not self.sends_source,
            )
        return self._client

    async def aclose(self) -> None:
        """Close the shared HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ── prompts ─────────────────────────────────────────
    def build_prompt(self, source: str, file_path: str, language: str, callers: list[str]) -> str:
        """Full-source prompt (LOCAL providers only); long functions are truncated."""
        if source.count("\n") > MAX_LOCAL_LINES:
            source = "\n".join(source.splitlines()[:MAX_LOCAL_LINES]) + "\n# ...(truncated)"
        return PROMPT_TEMPLATE.format(
            source=source,
            file_path=file_path,
            language=language,
            callers=", ".join(callers) or "none",
        )

    @staticmethod
    def build_descriptor(fn: Any) -> str:
        """Source-free structural description, safe to send to external APIs."""
        # `public_name`: the parser's spelling without titles, routes and string keys
        name = (
            getattr(fn, "public_name", "") or getattr(fn, "qualified_name", "") or fn.function_name
        )
        header = _LITERAL_RE.sub("", (fn.source_text or "").split("\n", 1)[0])
        m = _PARAMS_RE.search(header)
        parts = m.group(1).split(",") if m else []
        param_names = [
            ids[0]
            for ids in (_TOKEN_RE.findall(x) for x in parts)
            if ids and ids[0] not in ("self", "cls")
        ]
        lines = (fn.source_text or "").count("\n") + 1
        return (
            f"language: {fn.language}\nfunction: {name}\n"
            f"parameters: {', '.join(param_names) or 'none'}\n"
            f"calls: {', '.join(sorted(set(fn.calls))[:40]) or 'none'}\n"
            f"imports: {', '.join(sorted(set(fn.imports))[:20]) or 'none'}\n"
            f"counts: lines={lines} calls={len(fn.calls)} callers={len(fn.called_by)}"
        )

    def build_input(self, fn: Any) -> str:
        """Text to embed for a function, honouring the source-privacy rule."""
        if self.sends_source:
            return self.build_prompt(fn.source_text, fn.file_path, fn.language, fn.called_by)
        return self.build_descriptor(fn)

    # ── embedding ───────────────────────────────────────
    async def embed_with_source(self, text: str) -> tuple[list[float], str]:
        """Embed one string; returns (vector, provider tag actually used)."""
        res = await self.embed_batch_with_source([text])
        return res[0]

    async def embed_query(self, text: str) -> tuple[list[float], str]:
        """Embed a search query with the model's query prefix; returns (vector, tag used).

        Routed like documents. With a remote provider the query text does leave the machine:
        it is what the user typed, never project source.
        """
        res = await self.embed_batch_with_source([text], query=True)
        return res[0]

    async def embed_batch(self, texts: Sequence[str], batch_size: int = 32) -> list[list[float]]:
        """Embed many strings, preserving order."""
        return [v for v, _ in await self.embed_batch_with_source(texts, batch_size)]

    async def embed_batch_with_source(
        self, texts: Sequence[str], batch_size: int = 32, *, query: bool = False
    ) -> list[tuple[list[float], str]]:
        """Embed many strings; each result carries the vector-space tag that produced it.

        Texts are documents unless ``query``; the model prefix goes to the provider only,
        never into the hashing fallback.
        """
        if not texts:
            return []
        if self.provider == "local" or self.settings.air_gapped or self.degraded:
            return [(hash_embedding(t), FALLBACK_TAG) for t in texts]
        out: list[tuple[list[float], str]] = []
        for i in range(0, len(texts), max(1, batch_size)):
            chunk = list(texts[i : i + batch_size])
            try:
                if self.provider == "openai":
                    vecs = await self._embed_openai(chunk)
                else:
                    prefix = model_prefixes(self.settings.ollama_model)[0 if query else 1]
                    vecs = await self._embed_ollama([prefix + t for t in chunk])
                out.extend((v, self.tag) for v in vecs)
            except (httpx.HTTPError, RuntimeError, KeyError, ValueError, IndexError) as exc:
                self._degraded_until = time.monotonic() + BREAKER_COOLDOWN_S
                logger.warning(
                    "Embedding provider '%s' failed; using fallback: %r", self.provider, exc
                )
                out.extend((hash_embedding(t), FALLBACK_TAG) for t in chunk)
        return out

    # ── providers ───────────────────────────────────────
    async def _embed_ollama(self, texts: list[str]) -> list[list[float]]:
        """One /api/embed request per batch (Ollama >= 0.3): far fewer round trips than one call
        per text, and the first call can wait for the model to load."""
        client = self._client_()
        base = self.settings.ollama_url.rstrip("/")
        model = self.settings.ollama_model
        # A cold Ollama loads the model before answering the first request: wait up to 120 s once.
        timeout = httpx.Timeout(20.0 if self._warm else 120.0, connect=2.0)
        if not self._legacy_ollama:
            resp = await client.post(
                f"{base}/api/embed", json={"model": model, "input": texts}, timeout=timeout
            )
            missing = _ollama_error(resp) if resp.status_code == 404 else None
            if missing:  # the model is not pulled: the endpoint exists
                raise RuntimeError(f"Ollama: {missing}; run `ollama pull {model}`")
            if resp.status_code != 404:
                resp.raise_for_status()
                vecs = [list(v) for v in resp.json()["embeddings"]]
                if len(vecs) != len(texts):
                    raise ValueError(
                        f"Ollama returned {len(vecs)} embeddings for {len(texts)} inputs"
                    )
                self._warm = True
                return vecs
            self._legacy_ollama = True  # Ollama < 0.3.4: one call per text
        vecs = []
        for t in texts:
            r = await client.post(
                f"{base}/api/embeddings", json={"model": model, "prompt": t}, timeout=timeout
            )
            r.raise_for_status()
            vecs.append(list(r.json()["embedding"]))
            timeout = httpx.Timeout(20.0, connect=2.0)
        self._warm = True
        return vecs

    async def _embed_openai(self, texts: list[str]) -> list[list[float]]:
        if not self.settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY not set")
        resp = await self._client_().post(
            OPENAI_URL,
            headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
            json={"model": OPENAI_MODEL, "input": texts},
        )
        resp.raise_for_status()
        data = sorted(resp.json()["data"], key=lambda d: d["index"])
        if len(data) != len(texts):
            raise RuntimeError("OpenAI returned wrong number of embeddings")
        return [list(d["embedding"]) for d in data]

    @staticmethod
    def _embed_fallback(text: str, dim: int = FALLBACK_DIM) -> list[float]:
        """Offline token n-gram hashing embedding (kept for compatibility)."""
        return hash_embedding(text, dim)


_embedder: Embedder | None = None


def get_embedder() -> Embedder:
    """Process-wide Embedder singleton."""
    global _embedder
    if _embedder is None:
        _embedder = Embedder()
    return _embedder
