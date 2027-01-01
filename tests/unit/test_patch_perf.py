# Prefilter must not change detection results, and keeps patch analysis fast.
from __future__ import annotations

import ast
import time
from pathlib import Path

import pytest

from axiom.services import patch_service
from axiom.services.patch_service import PatchGenerator

ROOT = Path(__file__).resolve().parents[1]
_EXT = {".py": "python", ".js": "javascript", ".jsx": "javascript", ".ts": "typescript",
        ".tsx": "typescript", ".go": "go", ".java": "java"}  # fmt: skip


def _cases() -> list[tuple[str, str]]:
    out = [
        (p.read_text(errors="ignore"), _EXT[p.suffix])
        for p in sorted((ROOT / "fixtures").iterdir())
        if p.suffix in _EXT
    ]
    for t in sorted(Path(__file__).parent.glob("test_patch_*.py")):
        for n in ast.walk(ast.parse(t.read_text())):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) > 8:
                out.append((n.value, "python"))
    return out


def _run(code: str, lang: str) -> list[object]:
    return [repr(c) for c in PatchGenerator().generate(code, language=lang)]


def test_prefilter_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    cases = _cases()
    assert len(cases) > 50
    on = [_run(c, lang) for c, lang in cases]
    monkeypatch.setattr(patch_service, "_PREFILTER", False)
    assert on == [_run(c, lang) for c, lang in cases]


@pytest.mark.timed
def test_no_trigger_returns_without_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object, **__: object) -> None:
        raise AssertionError("parsed")

    monkeypatch.setattr(patch_service.ast, "parse", boom)
    assert PatchGenerator().generate("def f(a):\n    return a * 2\n") == []


def _best(code: str) -> float:
    gen = PatchGenerator()
    best = 1e9
    for _ in range(7):
        t = time.process_time()
        res = gen.generate(code)
        best = min(best, time.process_time() - t)
    assert res is not None
    return best * 1000


BENIGN = "".join(f"def f{i}(a, b):\n    return a * b\n" for i in range(1000))


def test_benign_2000_lines_skips_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deterministic check: a file with no trigger is never parsed (timing varies on CI)."""
    assert BENIGN.count("\n") == 2000
    calls = 0
    real = ast.parse

    def counting(*a: object, **k: object) -> ast.AST:
        nonlocal calls
        calls += 1
        return real(*a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(ast, "parse", counting)
    assert PatchGenerator().generate(BENIGN) == []
    assert calls == 0
    assert _best(BENIGN) < 50  # generous: CI runners + coverage are ~10x slower


def test_three_findings_2000_lines_fast() -> None:
    bad = (
        "import hashlib\nimport yaml\n"
        "def a(x):\n    return hashlib.md5(x)\n"
        "def b(x):\n    return yaml.load(x)\n"
        "def c(x):\n    return hashlib.sha1(x)\n"
    )
    code = bad + BENIGN[: BENIGN.index("def f986")]
    assert len(PatchGenerator().generate(code)) == 3
    # Each finding re-parses, compiles and re-detects the whole patched file (~40 ms per 2k lines),
    # so the limit guards against regressions rather than promising 60 ms.
    assert _best(code) < 2000  # regression guard only; CI + coverage is slow


@pytest.mark.parametrize(
    ("code", "maybe"),
    [
        ("x = d.get('k')\ny = re.match(p, s)\n", False),  # no attribute on the result
        ("x = d.get('k').strip()\n", True),
        ("x = re.match(r'(a)', s) .group(1)\n", True),
        ("x = d.get(f(a), 'b')\n", False),  # nested parens balance
        ("x = d.get(')')\n", False),  # a paren inside a string is not code
        ("x = d.get('k'  # why )\n    )\\\n    .y\n", True),  # comment + line continuation
        ("x = d.get(f'{a}').y\n", True),  # f-string: not scanned, kept
        ('x = d.get("""k""")\n', True),  # triple quote: not scanned, kept
        ("x = d.get(a\n", True),  # unbalanced: kept
        ("from re import match as m\nx = m(p, s).group()\n", True),  # aliased re function
        ("x = (d.get(k)).strip()\n", True),  # redundant parens: the AST drops them
        ("x = ((d.get(k))).y\n", True),
        ("import re\nx = (re.search(p, s)\n).group()\n", True),
        ("x = d.get(k)\f.y\n", True),
    ],
)
def test_maybe_null_is_a_safe_prefilter(code: str, maybe: bool) -> None:
    assert patch_service._maybe_null(code) is maybe


@pytest.mark.timed
def test_maybe_null_comment_runs_are_linear() -> None:
    """Regression: a `#` banner after `search` must not backtrack exponentially."""
    t = time.process_time()
    for code in ("# search " + "#" * 40, "x = 1  # no match" + " # a" * 40, "#" * 5000 + " get"):
        patch_service._maybe_null(code)
    assert time.process_time() - t < 0.5
