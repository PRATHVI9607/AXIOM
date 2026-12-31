# Verified-acceptance rate of local-LLM patches on every Python finding of the eval corpus.
"""Corpus and EXTRA repos. Each finding is sent to the model (also those a template already fixes, so the LLM is measured
on its own) and judged by the product's own gates: one function with the same signature, compiles,
finding gone, no new finding, and `verified` only when the differential property check passed.

    AXIOM_LLM_PATCHES=1 python scripts/eval_llm_patch.py

Needs a loopback Ollama with AXIOM_LLM_PATCH_MODEL. Without it, records why and exits 0.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

os.environ["AXIOM_LLM_PATCHES"] = "1"
os.environ["AXIOM_PROPERTY_CHECKS"] = "1"

import httpx  # noqa: E402
import yaml  # noqa: E402
from eval_corpus import CLASS_OF, checkout  # noqa: E402
from evalcommon import CACHE, ROOT, clustered, write_result  # noqa: E402

from axiom.cli import is_test_path  # noqa: E402
from axiom.core.config import get_settings  # noqa: E402
from axiom.services import llm_patch, patch_service  # noqa: E402
from axiom.services.ast_service import IGNORE_DIRS  # noqa: E402

# Pinned deliberately vulnerable Python apps, added to the corpus findings so that the interval
# means something. No ground truth is needed: each case is judged by the product's own gates.
EXTRA = {
    "vulpy": ("fportantier/vulpy", "5249cc8b05a1c37f6b2f757b1cf16a509c327122"),
    "dvpwa": ("anxolerd/dvpwa", "4a8f4a43fafcc1b304f1b97d0f0a8dea755a7756"),
    "VAmPI": ("erev0s/VAmPI", "9d79f9dc3cdab2ed27028d52586bf2368cff3aa6"),
    "django.nV": ("nVisium/django.nV", "a48901f106da4888417339b7b44b8ed56b64c63f"),
    "Tiredful-API": ("payatu/Tiredful-API", "0134124496b3c4f1b969e51a24fd8a059104fb98"),
    "Vulnerable-API": ("michealkeines/Vulnerable-API", "f7797964e1cd63a1cbcc8ced721fa41db674c8e0"),
    "vulnerable-api": ("jorritfolmer/vulnerable-api", "562fb3473f8222857f972a29f6d52459a0c58237"),
    "DjangoGoat": ("red-and-black/DjangoGoat", "5e6aaa6d0497bf24abd179304e6ca51295a8091d"),
    "DSVPWA": ("sgabe/DSVPWA", "2e2abd644c39ad0d82a6a02f0e9d944f7bc123a0"),
    "DVGA": (
        "dolevf/Damn-Vulnerable-GraphQL-Application",
        "a961308c02d1fb462b192681c336b0739e432da7",
    ),
    "secDevLabs": ("globocom/secDevLabs", "10be438496e928c66567749f0aaf0bb976052bc9"),
}

PRODUCT_TIMEOUT_S = llm_patch.TIMEOUT_S
# Acceptance is a quality measure: do not let a loaded machine turn slow answers into rejections.
# How many answers would have met the product's own limit is reported separately.
llm_patch.TIMEOUT_S = 600.0
llm_patch.KEEP_ALIVE = 0  # the Ollama server is shared: give the memory back after each answer
MIN_AVAILABLE_GB = 6


def available_gb() -> float:
    """MemAvailable of this machine in GiB (Linux); unlimited where it cannot be read."""
    try:
        info = Path("/proc/meminfo").read_text()
    except OSError:
        return float("inf")
    return int(info.split("MemAvailable:")[1].split()[0]) / 1024**2


def model_missing() -> str | None:
    """Why the benchmark cannot run, or None."""
    s = get_settings()
    if not llm_patch.enabled():
        return "LLM patches disabled (air-gapped or non-loopback Ollama)"
    if available_gb() < MIN_AVAILABLE_GB:
        return f"less than {MIN_AVAILABLE_GB} GB of memory available to load the model"
    try:
        with httpx.Client(trust_env=False, timeout=5) as client:
            tags = client.get(f"{s.ollama_url.rstrip('/')}/api/tags").json()["models"]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return f"Ollama not reachable: {type(exc).__name__}"
    names = {m["name"] for m in tags}
    return None if s.llm_patch_model in names else f"model {s.llm_patch_model} not pulled"


def _checked(cand: Any, why: str) -> str | None:
    """The property-check result of one attempt, None when it never got that far."""
    if why.startswith("property check "):
        return why.removeprefix("property check ")
    return str(cand.test_results.get("property_check")) if cand and cand.test_results else None


def _judged(cand: Any, why: str) -> tuple[bool, bool]:
    """(passed the gates, verified) of one attempt."""
    gates = cand is not None or why.startswith("property check ")
    return gates, cand is not None and cand.verified


def measure(cache: Path) -> list[dict[str, Any]]:
    """One LLM attempt per Python security finding of the vulnerable corpus repos."""
    spec = yaml.safe_load((ROOT / "eval" / "corpus.yaml").read_text())["repos"]
    gen = patch_service.PatchGenerator()
    attempt = gen._llm_attempt
    attempts: list[tuple[Any, str, str | None]] = []

    def recording(*args: Any) -> tuple[Any, str, str | None]:
        attempts.append(attempt(*args))
        return attempts[-1]

    gen._llm_attempt = recording  # type: ignore[method-assign]
    rows: list[dict[str, Any]] = []
    spec |= {
        name: {"url": f"https://github.com/{slug}", "commit": commit}
        for name, (slug, commit) in EXTRA.items()
    }
    for name, r in spec.items():
        if r.get("clean"):
            continue
        root = checkout(name, r, cache)
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            if set(path.relative_to(root).parts) & set(IGNORE_DIRS) or is_test_path(rel):
                continue
            code = path.read_text(encoding="utf-8", errors="replace")
            ctx, findings = gen._findings(code, "python")
            if ctx is None:
                continue
            before = Counter(f.pattern for f in findings)
            starts = [0] + [i + 1 for i, ch in enumerate(code) if ch == "\n"]
            # like the product: one call per function and file, whatever the findings in it
            tried: set[int] = set()
            for f in findings:
                if f.pattern not in CLASS_OF:  # not a security finding (eval_corpus's rule)
                    continue
                found = patch_service._enclosing_function(ctx, f.line)
                a, b = patch_service._snippet(code, starts, f.line, f.end_line)
                base = patch_service.PatchCandidate(
                    pattern=f.pattern, original=code[a:b], patched="", confidence=f.confidence,
                    line=f.line, end_line=f.end_line, description=f.description, file_path=str(path),
                )  # fmt: skip
                state = patch_service._LlmState(time.monotonic() + 2 * llm_patch.TIMEOUT_S)
                state.tried = tried
                start = time.monotonic()
                attempts.clear()
                cand, why = gen._llm_candidate(ctx, f, base, before[f.pattern], (a, b), state)
                asked = bool(attempts)
                if cand is not None:
                    result = "verified" if cand.verified else "unverified"
                else:
                    result = "rejected"
                tries = [_judged(c, w) for c, w, _ in attempts]
                rows.append(
                    {"repo": name, "file": rel, "line": f.line, "pattern": f.pattern,
                     "function": found[1] if found else None, "asked": asked,
                     "outcome": result, "rejected_by": why or None,
                     # (1)+(2) and (1)+(2)+(3), on the first answer and with the repair round
                     "first_gates": asked and tries[0][0], "first_verified": asked and tries[0][1],
                     "gates": any(g for g, _ in tries), "verified": any(v for _, v in tries),
                     "attempts": [
                         {"rejected_by": w or None, "property_check": _checked(c, w), "reply": r}
                         for c, w, r in attempts
                     ],
                     "seconds": round(time.monotonic() - start, 1),
                     "property_check": _checked(cand, why)}
                )  # fmt: skip
                print(json.dumps(rows[-1]), flush=True)
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--cache", type=Path, default=CACHE)
    ap.add_argument("--out", type=Path, default=ROOT / "eval" / "llm_patch" / "results.json")
    a = ap.parse_args(argv)
    model = get_settings().llm_patch_model
    if reason := model_missing():
        print(f"skipped: {reason}")
        return 0
    rows = measure(a.cache)
    asked = [r for r in rows if r["asked"]]
    write_result(
        a.out,
        {
            "model": model,
            "findings": len(rows),
            "not_asked": dict(Counter(r["rejected_by"] for r in rows if not r["asked"])),
            "within_product_timeout": clustered(asked, lambda r: r["seconds"] <= PRODUCT_TIMEOUT_S),
            # (1)+(2): compiles, names resolve, finding gone from the function, no new finding
            "first_gates": clustered(asked, lambda r: r["first_gates"]),
            "gates": clustered(asked, lambda r: r["gates"]),
            # (1)+(2)+(3): and equal behaviour on inputs that reach no sink
            "first_verified": clustered(asked, lambda r: r["first_verified"]),
            "verified": clustered(asked, lambda r: r["verified"]),
            "property_check": dict(
                Counter((r["property_check"] or "").split(":")[0] for r in asked if r["gates"])
            ),
            "cases": rows,
        },
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
