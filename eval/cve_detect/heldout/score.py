"""Score the held-out set: CVE recall per fix commit and findings on clean repos.

Usage: python -I eval/cve_detect/heldout/score.py DATA_DIR [OUT.json]
DATA_DIR comes from fetch.py; click and requests come from the eval_corpus cache. To score
another revision, run the copy of this script inside a checkout of that revision.
"""

from __future__ import annotations

import collections
import json
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import eval_corpus as E  # noqa: E402

CACHE = Path.home() / ".cache" / "axiom-eval"


def security(path: Path) -> list[dict[str, Any]]:
    """Security findings at risk >= 0.5 from a fresh (uncached) scan."""
    shutil.rmtree(path / ".axiom", ignore_errors=True)
    return [f for f in E.run_check(path, 0.5) if f["risk"] >= 0.5 - 1e-9 and E.classes_of(f)]


def key(f: dict[str, Any]) -> str:
    """Stable identity of a finding, for diffing two result files."""
    return f"{f['file']}:{f['line']}:{f['function']}:{sorted(E.classes_of(f))}"


def fixed(f: dict[str, Any], row: dict[str, Any]) -> bool:
    """Is ``f`` of the CVE's class and overlapping a line the fix removed or changed?"""
    end = max(f.get("end_line") or 0, f["line"])
    return row["class"] in E.classes_of(f) and any(
        f["line"] <= start + max(n, 1) - 1 and end >= start
        for start, n in row["hunks"].get(f["file"], [])
    )


def main() -> int:
    """Print the summary; write per-finding keys to OUT.json when given."""
    data = Path(sys.argv[1]).resolve()
    rows = json.loads(Path(__file__).with_name("manifest.json").read_text())
    with ThreadPoolExecutor(6) as pool:
        found = list(pool.map(lambda r: security(data / "cve" / str(r["i"])), rows))
    cve = {
        str(r["i"]): {"tp": [key(f) for f in fs if fixed(f, r)], "all": [key(f) for f in fs]}
        for r, fs in zip(rows, found, strict=True)
    }
    repos = (CACHE / "click", CACHE / "requests", data / "flask")
    clean = {p.name: [key(f) for f in security(p)] for p in repos}
    hit: collections.Counter[str] = collections.Counter()
    total = collections.Counter(r["class"] for r in rows)
    for r in rows:
        hit[r["class"]] += bool(cve[str(r["i"])]["tp"])
    n = sum(hit.values())
    print(f"CVE recall {n}/{len(rows)}={n / len(rows):.3f}")
    print({k: f"{hit[k]}/{total[k]}" for k in total})
    print(
        f"findings in CVE files {sum(len(c['all']) for c in cve.values())}, "
        f"on a fixed hunk {sum(len(c['tp']) for c in cve.values())}, "
        f"on clean repos { {k: len(v) for k, v in clean.items()} }"
    )
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps({"cve": cve, "clean": clean}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
