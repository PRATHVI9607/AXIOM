# Optional local-LLM patch proposals (Ollama, loopback only); gated like template patches.
from __future__ import annotations

import logging
import re
import textwrap
import threading

import httpx

from axiom.core.config import get_settings
from axiom.services.embed_service import is_loopback_url

logger = logging.getLogger(__name__)

TIMEOUT_S = 120.0  # CPU inference: ~10 tokens/s, and the first call also loads the model
KEEP_ALIVE: int | None = None  # None: the server default; benchmarks unload with 0
_SLOT = threading.Semaphore(1)  # one inference at a time: a CPU model is slow
_FENCE = re.compile(r"```(?:python|py)?\n(.*?)```", re.S)

_PROMPT = (
    "You are fixing a security finding in a Python function.\n"
    "Pattern: {pattern}\nRisk reasons: {reasons}\n\n"
    "Function source:\n{source}\n\n"
    "Return only the new body of this function: the statements that go under its def line, "
    "without the def line or decorators, with the vulnerability removed and behaviour "
    "otherwise unchanged. No explanation."
)
_REPAIR = "\n\nYour previous answer was rejected.\n{feedback}\nReturn only the corrected body."


def enabled() -> bool:
    """True when LLM patches are on, Ollama is loopback (source stays local) and not air-gapped."""
    s = get_settings()
    return s.llm_patches and not s.air_gapped and is_loopback_url(s.ollama_url)


def suggest(
    pattern: str, reasons: str, source: str, timeout: float = TIMEOUT_S, feedback: str = ""
) -> str | None:
    """Ask Ollama for the patched body of ``source``; None on any failure. ``feedback`` is the
    previous answer and the check it failed, for a repair round."""
    if not enabled():
        return None
    s = get_settings()
    prompt = _PROMPT.format(pattern=pattern, reasons=reasons, source=source)
    if feedback:
        prompt += _REPAIR.format(feedback=feedback)
    try:
        # trust_env=False: source goes to loopback Ollama, never via HTTP(S)_PROXY.
        keep = {} if KEEP_ALIVE is None else {"keep_alive": KEEP_ALIVE}
        with _SLOT, httpx.Client(trust_env=False, timeout=min(timeout, TIMEOUT_S)) as client:
            resp = client.post(
                f"{s.ollama_url.rstrip('/')}/api/generate",
                json={
                    "model": s.llm_patch_model,
                    "prompt": prompt,
                    "stream": False,
                    "options": {"temperature": 0},
                    **keep,
                },
            )
        resp.raise_for_status()
        text = str(resp.json()["response"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("LLM patch request failed: %s", exc)
        return None
    m = _FENCE.search(text)
    return textwrap.dedent(m.group(1) if m else text).strip("\n") or None
