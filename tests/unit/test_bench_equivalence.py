# Golden-snapshot guard: perf work must not change parse, signals, risk scores or patches.
"""Record with `AXIOM_RECORD_GOLDEN=1 pytest tests/unit/test_bench_equivalence.py`."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from axiom.services.ast_service import ASTParser, detect_language
from axiom.services.gnn_service import get_gnn, mask_source
from axiom.services.patch_service import PatchGenerator

FIX = Path(__file__).parent.parent / "fixtures"
GOLDEN = FIX / "golden" / "snapshot.json"
GEN = {  # small generated inputs: edge cases for masking and call resolution
    "gen/a.py": "def f(x):\n    '''doc eval(x)'''\n    return g(x)  # exec(y)\n\n\ndef g(y):\n"
    "    s = 'os.system(\"x\")'\n    return eval(y) + len(s)\n",
    "gen/b.py": "class A:\n    def m(self):\n        return self.n()\n\n    def n(self):\n"
    "        import pickle\n        return pickle.loads(b'')\n",
    "gen/c.js": "function f(a) { return /eval\\(/.test(a) || eval(a); }\n"
    "const g = (x) => `${f(x)} exec(y)`;\n",
    "gen/d.py": "def broken(:\n    pass\n",
    "gen/e.py": "def uni():\n    return 'é€' + eval('1')\n",
}


def _h(s: str) -> str:
    return hashlib.md5(s.encode("utf-8", "replace")).hexdigest()


def _sources() -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(FIX.rglob("*")):
        # fixtures/c holds parser-recovery repros with their own assertions (test_ast_parser)
        skip = {"golden", "c"} & set(p.relative_to(FIX).parts[:-1])
        if p.is_file() and not skip and detect_language(str(p)):
            out[p.relative_to(FIX).as_posix()] = p.read_text(encoding="utf-8", errors="replace")
    out.update(GEN)
    return out


def snapshot(files: dict[str, str]) -> dict[str, Any]:
    """Parsed functions, signals, risk and patch candidates for `files` (compact, hashed)."""
    parser, patcher = ASTParser(), PatchGenerator()
    fns = []
    for path, src in files.items():
        fns.extend(parser.parse_file(path, src))
    graph = get_gnn().build_graph(fns)
    func_rows = []
    for f in fns:
        d = f.to_dict()
        d.pop("last_modified")
        d["source_text"] = _h(f.source_text)
        d["mask"] = [_h(m) for m in mask_source(f.source_text, f.language)]
        d["called_by"] = f.called_by
        func_rows.append(d)
    nodes = {
        i: {"risk": n.risk_score, "features": n.features, "lines": [n.start_line, n.end_line]}
        for i, n in graph.nodes.items()
    }
    edges = sorted([e.source, e.target, e.type, e.weight] for e in graph.edges)
    patches: dict[str, Any] = {}
    for path, src in files.items():
        lang = detect_language(path) or "python"
        cands = patcher.generate(src, file_path=path, language=lang)
        patches[path] = [
            {
                "pattern": c.pattern,
                "line": c.line,
                "confidence": c.confidence,
                "verified": c.verified,
                "description": c.description,
                "imports": list(c.imports),
                "needs_helper": c.needs_helper,
                "test_results": c.test_results,
                "original": _h(c.original),
                "patched": _h(c.patched),
                "diff": _h(c.diff),
                "patched_file": _h(c.patched_file),
            }
            for c in cands
        ]
    return {"functions": func_rows, "nodes": nodes, "edges": edges, "patches": patches}


def _close(a: Any, b: Any, path: str = "") -> None:
    """Deep compare; floats to 1e-9."""
    if isinstance(a, float) and isinstance(b, (int, float)):
        assert abs(a - b) <= 1e-9, path
    elif isinstance(a, dict):
        assert isinstance(b, dict) and a.keys() == b.keys(), path
        for k in a:
            _close(a[k], b[k], f"{path}/{k}")
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _close(x, y, f"{path}[{i}]")
    else:
        assert a == b, path


def test_matches_golden() -> None:
    snap = json.loads(json.dumps(snapshot(_sources())))
    if os.environ.get("AXIOM_RECORD_GOLDEN"):
        GOLDEN.write_text(json.dumps(snap, sort_keys=True, indent=0))
        pytest.skip("golden recorded")
    _close(json.loads(GOLDEN.read_text()), snap)
