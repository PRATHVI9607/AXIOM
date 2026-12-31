# Verified-acceptance rate of local-LLM patches on every Python finding of the eval corpus.
"""Each finding is sent to the model (also those a template already fixes, so the LLM is measured
on its own) and judged by the product's own gates: one function with the same signature, compiles,
finding gone, no new finding, and `verified` only when the differential property check passed.

    AXIOM_LLM_PATCHES=1 python scripts/eval_llm_patch.py

Needs a loopback Ollama with AXIOM_LLM_PATCH_MODEL. Without it, records why and exits 0.
"""

from __future__ import annotations

import argparse
import ast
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
from axiom.services import llm_patch, patch_service, property_check  # noqa: E402
from axiom.services.ast_service import IGNORE_DIRS  # noqa: E402

PRODUCT_TIMEOUT_S = llm_patch.TIMEOUT_S
# Acceptance is a quality measure: do not let a loaded machine turn slow answers into rejections.
# How many answers would have met the product's own limit is reported separately.
llm_patch.TIMEOUT_S = 600.0


def model_missing() -> str | None:
    """Why the benchmark cannot run, or None."""
    s = get_settings()
    if not llm_patch.enabled():
        return "LLM patches disabled (air-gapped or non-loopback Ollama)"
    try:
        with httpx.Client(trust_env=False, timeout=5) as client:
            tags = client.get(f"{s.ollama_url.rstrip('/')}/api/tags").json()["models"]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return f"Ollama not reachable: {type(exc).__name__}"
    names = {m["name"] for m in tags}
    return None if s.llm_patch_model in names else f"model {s.llm_patch_model} not pulled"


def rejection(gen: Any, ctx: Any, fn: Any, reply: str | None, f: Any) -> str:
    """The first of the product's gates an LLM reply does not get through."""
    if reply is None:
        return "no reply (error or timeout)"
    try:
        body = ast.parse(reply).body
    except (SyntaxError, ValueError):
        return "reply is not Python"
    if len(body) != 1 or not patch_service._same_signature(fn, body[0]):
        return "not one function with the same name, signature and decorators"
    s, e = patch_service._top_ranges(ctx, [fn])[0]
    indent = ctx.code[s : s + fn.col_offset]
    text = patch_service._indented(reply.rstrip("\n"), indent)
    applied = patch_service._apply(ctx.code, [patch_service.Edit(s, e, text)])
    assert applied is not None  # one edit cannot overlap
    patched, spans = applied
    before = sum(x.pattern == f.pattern for x in patch_service._detect_all(ctx))
    checks = patch_service._verify(ctx, f, [patch_service.Edit(s, e, text)], patched, spans, before)
    for key in patch_service._GATE_KEYS:
        if not checks[key]:
            return f"gate {key}"
    if patch_service._new_findings(ctx, patched):
        return "introduces a new finding"
    return "property check failed"


def checkable(code: str, fn_name: str, pattern: str) -> bool:
    """Whether the product's property check could run at all for this function and pattern."""
    return (
        pattern in patch_service._BEHAVIOUR_PRESERVING
        and property_check.module_source(ast.parse(code), fn_name) is not None
    )


def measure(cache: Path) -> list[dict[str, Any]]:
    """One LLM attempt per Python security finding of the vulnerable corpus repos."""
    spec = yaml.safe_load((ROOT / "eval" / "corpus.yaml").read_text())["repos"]
    gen = patch_service.PatchGenerator()
    suggest = llm_patch.suggest
    replies: list[str | None] = []

    def recording(*args: Any, **kwargs: Any) -> str | None:
        replies.append(suggest(*args, **kwargs))
        return replies[-1]

    llm_patch.suggest = recording
    rows: list[dict[str, Any]] = []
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
                state = patch_service._LlmState(time.monotonic() + llm_patch.TIMEOUT_S)
                state.tried = tried
                repeat = found is not None and id(found[0]) in tried
                start, asked_before = time.monotonic(), len(replies)
                cand = gen._llm_candidate(ctx, f, base, before[f.pattern], (a, b), state)
                asked = len(replies) > asked_before
                if cand is not None:
                    result = "verified" if cand.verified else "unverified"
                    why = None
                else:
                    result = "rejected"
                    if asked:
                        assert found is not None
                        why = rejection(gen, ctx, found[0], replies[-1], f)
                    else:
                        why = (
                            "module level: no function to rewrite"
                            if found is None
                            else (
                                "function already sent once (product sends one call per function)"
                                if repeat
                                else "not sent"
                            )
                        )
                rows.append(
                    {"repo": name, "file": rel, "line": f.line, "pattern": f.pattern,
                     "function": found[1] if found else None, "asked": asked,
                     "checkable": found is not None and checkable(code, found[1], f.pattern),
                     "outcome": result, "rejected_by": why,
                     "seconds": round(time.monotonic() - start, 1),
                     "property_check": cand.test_results.get("property_check")
                     if cand and cand.test_results else None}
                )  # fmt: skip
                print(json.dumps(rows[-1]), flush=True)
    llm_patch.suggest = suggest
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
    able = [r for r in asked if r["checkable"]]
    write_result(
        a.out,
        {
            "model": model,
            "findings": len(rows),
            "not_asked": dict(Counter(r["rejected_by"] for r in rows if not r["asked"])),
            "within_product_timeout": clustered(asked, lambda r: r["seconds"] <= PRODUCT_TIMEOUT_S),
            # None when the property check cannot run on any of the functions: not measurable
            "verified": clustered(able, lambda r: r["outcome"] == "verified"),
            "gated": clustered(asked, lambda r: r["outcome"] != "rejected"),
            "cases": rows,
        },
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
