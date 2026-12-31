"""LLM semantic embedding engine with Ollama / OpenAI / local fallback (PRD §7.2).

Privacy (Critical Rule #1): raw source text is only ever sent to a LOOPBACK
Ollama. For any non-loopback endpoint (OpenAI always; Ollama when its URL host is
not localhost/127.0.0.1/::1) a source-free structural descriptor is embedded
instead: language, qualified name, parameter names, called identifiers, imported
modules and size counts. Docstrings and bodies are never included. With
``air_gapped`` set only the offline hashing fallback runs.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import math
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from axiom.core.config import Settings, get_settings
from axiom.services import embed_cache, scan_cache

logger = logging.getLogger(__name__)

FALLBACK_DIM = 768
FALLBACK_TAG = "fallback"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_LOCAL_LINES = 50
BREAKER_COOLDOWN_S = 30.0
PRUNE_EVERY_BYTES = 10 * 1024 * 1024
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

# Cosine cut-off for SIMILAR edges per (model, input form): best F1 on near-clone pairs, see
# eval/embed/README.md (`scripts/eval_embed.py --calibrate` writes thresholds.json).
SIMILAR_THRESHOLDS: dict[tuple[str, str], float] = {
    ("nomic-embed-text", "source"): 0.99,
    ("qwen3-embedding:0.6b", "source"): 0.9475,
    ("embeddinggemma", "source"): 0.97,
    ("nomic-embed-text", "descriptor"): 0.975,
    ("qwen3-embedding:0.6b", "descriptor"): 0.95,
    ("embeddinggemma", "descriptor"): 0.9575,
}

# Other names of the exact weights the thresholds were measured on. Anything else (another size,
# version or quantisation) is uncalibrated and gets no cut-off.
MODEL_ALIASES: dict[str, str] = {
    "nomic-embed-text:latest": "nomic-embed-text",
    "nomic-embed-text:v1.5": "nomic-embed-text",
    "nomic-embed-text:137m-v1.5-fp16": "nomic-embed-text",
    "embeddinggemma:latest": "embeddinggemma",
    "embeddinggemma:300m": "embeddinggemma",
    "embeddinggemma:300m-bf16": "embeddinggemma",
    "qwen3-embedding:0.6b-q8_0": "qwen3-embedding:0.6b",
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


def input_form(settings: Settings) -> str:
    """``source`` (full function text, loopback Ollama only) or ``descriptor`` (source-free)."""
    local = (
        settings.embed_provider == "ollama"
        and not settings.air_gapped
        and is_loopback_url(settings.ollama_url)
    )
    return "source" if local else "descriptor"


def vector_tag(settings: Settings) -> str:
    """Identity of the configured vector space; names the collection its vectors live in.

    Changes with the provider, the model, the document prefix or the input form (source or
    descriptor), so vectors from different spaces are never
    compared (two models may well share a dimension).
    """
    if settings.embed_provider == "local" or settings.air_gapped:
        return FALLBACK_TAG
    if settings.embed_provider == "openai":
        model, prefix = OPENAI_MODEL, ""
    else:
        model = settings.ollama_model.removesuffix(":latest")
        prefix = model_prefixes(model)[1]
    slug = re.sub(r"[^A-Za-z0-9.-]", "-", model)[-24:]
    space = f"{model}\0{prefix}\0{input_form(settings)}"
    digest = hashlib.blake2b(space.encode(), digest_size=4).hexdigest()
    return f"{settings.embed_provider}-{slug}-{digest}"


def _ollama_error(resp: httpx.Response) -> str | None:
    """Ollama's JSON error message; None for a plain-text body (an unknown route)."""
    try:
        return str(resp.json()["error"])
    except (ValueError, KeyError, TypeError):
        return None


class ModelMissingError(RuntimeError):
    """The configured Ollama model is not pulled; the message says how to fix it."""


class Embedder:
    """Generates semantic embeddings for functions with safe fallbacks."""

    def __init__(self, settings: Settings | None = None, *, use_cache: bool = True) -> None:
        self.settings = settings or get_settings()
        self.provider = self.settings.embed_provider
        self._client: httpx.AsyncClient | None = None
        # Circuit breaker: after a provider failure, use the fallback until this time.
        self._degraded_until = 0.0
        self._warm = False  # True after the first successful Ollama request (model loaded)
        self._legacy_ollama = False  # Ollama < 0.3.4 has no /api/embed
        self._use_cache = use_cache
        self._unpruned = PRUNE_EVERY_BYTES  # so the first write of a process prunes
        #: what the user must do to get the model working, while it is missing
        self.hint: str | None = None

    # ── routing ─────────────────────────────────────────
    @property
    def sends_source(self) -> bool:
        """True only when the active provider is a local Ollama that may see raw source."""
        return self.provider == "ollama" and input_form(self.settings) == "source"

    @property
    def tag(self) -> str:
        """Collection tag of the configured vector space (see :func:`vector_tag`)."""
        return vector_tag(self.settings)

    @property
    def degraded(self) -> bool:
        """True while the circuit breaker routes everything to the hashing fallback."""
        return time.monotonic() < self._degraded_until

    @property
    def similar_threshold(self) -> float | None:
        """Calibrated SIMILAR-edge cosine for this model and input form; None if there is none."""
        if self.provider != "ollama":
            return None
        model = self.settings.ollama_model
        model = MODEL_ALIASES.get(model, model)
        return SIMILAR_THRESHOLDS.get((model, input_form(self.settings)))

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
        view = copy.copy(fn)
        view.called_by = (
            []
        )  # the graph fills this after the first embed: text must not vary with it
        if self.sends_source:
            return self.build_prompt(view.source_text, view.file_path, view.language, [])
        return self.build_descriptor(view)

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
        never into the hashing fallback. Document vectors are cached on disk.
        """
        if not texts:
            return []
        if self.provider == "local" or self.settings.air_gapped:
            return [(hash_embedding(t), FALLBACK_TAG) for t in texts]
        prefix = ""
        if self.provider == "ollama":
            prefix = model_prefixes(self.settings.ollama_model)[0 if query else 1]
        wire = [prefix + t for t in texts]
        tag = self.tag
        cache = self.settings.embed_cache_path if self._use_cache and not query else None
        loop = asyncio.get_running_loop()
        found: list[list[float] | None] = [None] * len(wire)
        if cache:
            found = await loop.run_in_executor(None, embed_cache.load, cache, tag, wire)
        out = [([], tag) if v is None else (v, tag) for v in found]
        todo = [i for i, v in enumerate(found) if v is None]
        for start in range(0, len(todo), max(1, batch_size)):
            chunk = todo[start : start + batch_size]
            vecs = await self._request([wire[i] for i in chunk])
            if vecs is None:
                for i in chunk:
                    out[i] = (hash_embedding(texts[i]), FALLBACK_TAG)
                continue
            for i, v in zip(chunk, vecs, strict=True):
                out[i] = (v, tag)
            if cache:
                items = [(wire[i], v) for i, v in zip(chunk, vecs, strict=True)]
                await loop.run_in_executor(None, self._remember, cache, tag, items)
        return out

    async def _request(self, texts: list[str]) -> list[list[float]] | None:
        """One provider call; None (use the fallback) while the provider is failing."""
        if time.monotonic() < self._degraded_until:
            return None
        try:
            if self.provider == "openai":
                vecs = await self._embed_openai(texts)
            else:
                vecs = await self._embed_ollama(texts)
        except ModelMissingError as exc:
            self._degraded_until = time.monotonic() + BREAKER_COOLDOWN_S
            if self.hint != str(exc):  # say it once, not once per request
                self.hint = str(exc)
                logger.warning("%s. Matching words only until then.", exc)
            return None
        except (httpx.HTTPError, RuntimeError, KeyError, ValueError, IndexError) as exc:
            self._degraded_until = time.monotonic() + BREAKER_COOLDOWN_S
            logger.warning("Embedding provider '%s' failed; using fallback: %r", self.provider, exc)
            return None
        self.hint = None
        return vecs

    def _remember(self, cache: Path, tag: str, items: list[tuple[str, list[float]]]) -> None:
        """Cache new vectors and keep the cache under its size cap. Blocking."""
        self._unpruned += embed_cache.store(cache, tag, items)
        if self._unpruned >= PRUNE_EVERY_BYTES:
            self._unpruned = 0
            scan_cache.prune(cache)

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
                raise ModelMissingError(f"Ollama: {missing}; run `ollama pull {model}`")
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
