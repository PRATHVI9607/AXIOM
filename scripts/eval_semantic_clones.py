"""Evaluate semantic clones: BigCloneBench pairs by type, cost, and a blind hand-label sample.

BigCloneBench type labels come from the ASTNN release (zhangj111/astnn, clone/data/java:
bcb_pair_ids.pkl and bcb_funcs_all.tsv). See eval/clones/README.md.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import pickle
import re
import subprocess
import sys
import time
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parent)]  # the shared sheet format

from eval_clones import SHEET, parse_sheet, render_sheet  # noqa: E402

from axiom.cli import is_test_path  # noqa: E402
from axiom.services import clone_verify as cv  # noqa: E402
from axiom.services import insights  # noqa: E402
from axiom.services.ast_service import (  # noqa: E402
    ASTParser,
    ParsedFunction,
    ParseError,
    collect_source_files,
)

TYPES = ("T1", "T2", "ST3", "MT3", "T4")  # labels 1..5; 0 is a BigCloneBench false positive
ROOT = Path(__file__).resolve().parents[1]
# the bands of the sampled pairs would unblind the labeller: kept outside git, its hash inside
KEY = Path.home() / ".cache" / "axiom-eval" / "clones" / "semantic_key.json"
KEY_HASH = ROOT / "eval" / "clones" / "semantic_key.sha256"
THRESHOLDS = ROOT / "eval" / "clones" / "thresholds.json"
MAX_DEV_FPR = 0.001  # the tuning rule: most dev recall with at most this false-positive rate
GRID = tuple(round(0.5 + 0.05 * n, 2) for n in range(10))  # 0.50 .. 0.95
# the only constructors the ASTNN pickle needs: a downloaded pickle can run any code
ALLOWED = {
    ("builtins", "slice"),
    ("numpy", "dtype"),
    ("numpy", "ndarray"),
    ("numpy.core.multiarray", "_reconstruct"),
    ("pandas.core.frame", "DataFrame"),
    ("pandas.core.indexes.base", "Index"),
    ("pandas.core.indexes.base", "_new_Index"),
    ("pandas.core.indexes.range", "RangeIndex"),
    ("pandas.core.internals", "BlockManager"),
    ("pandas.core.internals.managers", "BlockManager"),
}


class _Restricted(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:
        if (module, name) not in ALLOWED:
            raise pickle.UnpicklingError(f"blocked {module}.{name}")
        return super().find_class(module, name)


def prepare(data: Path) -> None:
    """ASTNN's pickle and TSV -> pairs.tsv and funcs.json. Needs pandas (not a dependency)."""
    import pandas as pd  # type: ignore[import-untyped]

    with (data / "bcb_pair_ids.pkl").open("rb") as fh:
        pairs = _Restricted(fh).load()
    funcs = pd.read_csv(data / "bcb_funcs_all.tsv", sep="\t", header=None)
    source = dict(zip(funcs[0].tolist(), funcs[1].tolist(), strict=True))
    have = pairs.id1.isin(source) & pairs.id2.isin(source)
    print(f"{(~have).sum()} of {len(pairs)} pairs name a function the release does not include")
    pairs = pairs[have]
    pairs.to_csv(data / "pairs.tsv", sep="\t", index=False)
    need = set(pairs.id1) | set(pairs.id2)
    (data / "funcs.json").write_text(json.dumps({int(i): source[i] for i in need}))


def normalised(source: str) -> str:
    """Code without comments and layout: copies under different ids read the same."""
    bare = re.sub(r"//[^\n]*|/\*.*?\*/", " ", source, flags=re.S)
    return "".join(bare.split())


def split(source: dict[int, str]) -> dict[int, int]:
    """id -> 0 (dev) or 1 (test), by content: identical code is never on both sides."""
    return {i: zlib.crc32(normalised(code).encode()) % 2 for i, code in source.items()}


def load_bcb(data: Path, side: int) -> tuple[dict[int, str], np.ndarray]:
    """Sources and the pairs whose two functions are both in ``side`` of the split."""
    source = {int(k): v for k, v in json.loads((data / "funcs.json").read_text()).items()}
    pairs = np.loadtxt(data / "pairs.tsv", delimiter="\t", skiprows=1, dtype=np.int64)
    of = split(source)
    keep = [of[int(a)] == side and of[int(b)] == side for a, b, _ in pairs]
    return source, pairs[keep]


def pick_thresholds(lcs: np.ndarray, tree: np.ndarray, label: np.ndarray) -> dict[str, float]:
    """(MIN_LCS, MIN_TREE) with the most recall at a false-positive rate of MAX_DEV_FPR or less.

    Ties go to the stricter cut-offs.
    """
    best: tuple[float, float, float] | None = None
    for low_lcs in GRID:
        for low_tree in GRID:
            hit = (lcs >= low_lcs) & (tree >= low_tree)
            if hit[label == 0].mean() > MAX_DEV_FPR:
                continue
            found = (float(hit[label > 0].mean()), low_lcs, low_tree)
            best = max(best or found, found)
    if best is None:
        raise SystemExit(f"no cut-off keeps the false-positive rate at {MAX_DEV_FPR}")
    return {"MIN_LCS": best[1], "MIN_TREE": best[2]}


def bcb_tune(data: Path) -> None:
    """Pick the verifier's cut-offs on the dev half and record them."""
    source, pairs = load_bcb(data, 0)
    profiles = {int(i): cv.profile(source[int(i)], "java") for i in np.unique(pairs[:, :2])}
    features = np.array([cv.similarity(profiles[int(a)], profiles[int(b)]) for a, b, _ in pairs])
    lcs, tree = features[:, cv.FEATURES.index("lcs")], features[:, cv.FEATURES.index("tree")]
    chosen = pick_thresholds(lcs, tree, pairs[:, 2])
    hit = (lcs >= chosen["MIN_LCS"]) & (tree >= chosen["MIN_TREE"])
    a, b = np.unique(pairs[:, :2], return_inverse=True)[1].reshape(-1, 2).T
    print(f"dev pairs {len(pairs)}; precision {bootstrap(hit & (pairs[:, 2] > 0), hit, a, b)}")
    THRESHOLDS.write_text(json.dumps(chosen, indent=1) + "\n")
    print(f"{chosen} -> {THRESHOLDS}; copy into axiom/services/clone_verify.py")


def bootstrap(num: np.ndarray, den: np.ndarray, a: np.ndarray, b: np.ndarray) -> str:
    """num/den with a 95 % CI that resamples functions (pairs sharing one are not independent)."""
    rng = np.random.default_rng(0)
    n = int(max(a.max(), b.max())) + 1
    ratios = []
    for _ in range(1000):
        w = rng.poisson(1.0, n)
        pair = w[a] * w[b]
        ratios.append(float((pair * num).sum()) / max(1.0, float((pair * den).sum())))
    low, high = np.percentile(ratios, (2.5, 97.5))
    return f"{float(num.sum()) / max(1.0, float(den.sum())):.3f} [{low:.3f}, {high:.3f}]"


def shingle_near(a: list[str], b: list[str]) -> bool:
    """The detector AXIOM ships today, per pair: 5-token shingle Jaccard >= 0.85."""
    x = {tuple(a[i : i + 5]) for i in range(len(a) - 4)}
    y = {tuple(b[i : i + 5]) for i in range(len(b) - 4)}
    return a == b or len(x & y) >= 0.85 * max(1, len(x | y))


def bcb(data: Path) -> None:
    """Per-type recall, precision and FPR on the held-out half of the functions."""
    source, pairs = load_bcb(data, 1)
    ids, flat = np.unique(pairs[:, :2], return_inverse=True)
    a, b = flat.reshape(-1, 2).T
    label = pairs[:, 2]

    start = time.process_time()
    profiles = [cv.profile(source[int(i)], "java") for i in ids]
    profile_s = time.process_time() - start
    start = time.process_time()
    found = cv.candidates(profiles)
    candidate_s = time.process_time() - start
    start = time.process_time()
    features = np.array(
        [cv.similarity(profiles[i], profiles[j]) for i, j in zip(a, b, strict=True)]
    )
    pair_s = (time.process_time() - start) / len(pairs)

    tokens = [insights._tokens(source[int(i)]) for i in ids]
    retrieved = np.array([(min(i, j), max(i, j)) in found for i, j in zip(a, b, strict=True)])
    lcs = features[:, cv.FEATURES.index("lcs")] >= cv.MIN_LCS
    tree = features[:, cv.FEATURES.index("tree")] >= cv.MIN_TREE
    shipped = np.array([shingle_near(tokens[i], tokens[j]) for i, j in zip(a, b, strict=True)])
    stages = {
        "shipped (exact + 5-shingle)": shipped,
        "candidates only": retrieved,
        "verify: LCS only": lcs,
        "verify: tree only": tree,
        "verify: LCS and tree": lcs & tree,
        "candidates + verify": retrieved & lcs & tree,
        "shipped or new": shipped | (retrieved & lcs & tree),
    }
    print(f"test pairs {len(pairs)} over {len(ids)} functions; by label {np.bincount(label)}")
    for name, hit in stages.items():
        true = hit & (label > 0)
        print(f"\n{name}\n  precision {bootstrap(true, hit, a, b)}")
        print(f"  false-positive rate {bootstrap(hit & (label == 0), label == 0, a, b)}")
        for kind, title in enumerate(TYPES, 1):
            of_kind = label == kind
            precision = bootstrap(hit & of_kind, hit & (of_kind | (label == 0)), a, b)
            print(f"  {title}: recall {bootstrap(hit & of_kind, of_kind, a, b)} P {precision}")
    per_10k = profile_s / len(ids) * 10_000
    print(
        f"\n1 CPU: profiles {per_10k:.0f} s per 10k functions, candidates {candidate_s:.1f} s for"
        f" {len(ids)} functions ({len(found)} pairs), verify {pair_s * 1e6:.0f} us per pair"
    )


def poj(data: Path, per_problem: int = 100) -> None:
    """Proxy on POJ-104 (C): same problem = positive; other problems, lexically close = negative.

    A problem's solutions differ in algorithm, so this bounds neither recall nor precision on
    real code. It does show how often similar-looking, different-purpose code passes.
    """
    rows = [json.loads(line) for line in (data / "poj_test.jsonl").read_text().splitlines()]
    by_problem: dict[int, list[str]] = {}
    for row in rows:
        by_problem.setdefault(int(row["label"]), []).append(row["code"])
    codes, problem = [], []
    for label, group in sorted(by_problem.items()):
        codes += group[:per_problem]
        problem += [label] * len(group[:per_problem])
    profiles = [cv.profile(code, "c") for code in codes]
    pairs = np.array(sorted(cv.candidates(profiles)))
    a, b = pairs.T
    same = np.array(problem)[a] == np.array(problem)[b]
    hit = np.array([cv.is_clone(profiles[i], profiles[j]) for i, j in pairs])
    sizes = np.bincount(problem)
    print(f"POJ-104 proxy: {len(codes)} programs, {len(by_problem)} problems")
    print(f"  retrieved {len(pairs)} pairs, {(~same).sum()} of them across problems")
    print(f"  reported {hit.sum()}; same problem {bootstrap(hit & same, hit, a, b)}")
    print(f"  cross-problem look-alikes passed {bootstrap(hit & ~same, ~same, a, b)}")
    print(f"  same-problem pairs found {(hit & same).sum() / (sizes * (sizes - 1) // 2).sum():.4f}")


def _band(lcs: float, tree: float) -> str | None:
    if lcs >= 0.9 and tree >= 0.85:
        return "strong"
    if lcs >= cv.MIN_LCS and tree >= cv.MIN_TREE:
        return "verified"
    if lcs >= cv.MIN_LCS - 0.1 and tree >= cv.MIN_TREE - 0.1:
        return "below"  # not reported: shows whether the cut-off is in the right place
    return None


def _side(repo: Path, fn: ParsedFunction) -> str | None:
    """``file:line of def``, how the sheet names a function; None if it cannot show it."""
    path = Path(fn.file_path)
    try:
        nodes = ast.walk(ast.parse(path.read_text()))
    except (SyntaxError, UnicodeDecodeError, ValueError):
        return None
    lines = [
        n.lineno
        for n in nodes
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
        and fn.start_line <= n.lineno <= fn.end_line
    ]
    return f"{path.relative_to(repo).as_posix()}:{min(lines)}" if lines else None


def detect(repo: Path) -> list[dict[str, Any]]:
    """Clone pairs of one repository by band: what ships today, then what the verifier adds."""
    parser = ASTParser()
    functions = []
    for file in collect_source_files(str(repo)):
        try:
            functions += parser.parse_file(file)
        except (ParseError, OSError):
            continue
    functions = [
        f
        for f in functions
        if f.language == "python"  # the sheet prints functions with `ast`
        and not is_test_path(f.file_path.removeprefix(str(repo)))
    ]
    profiles = [cv.profile(f.source_text, f.language) for f in functions]
    shipped: set[frozenset[str]] = set()
    for group in insights.clones(functions):
        members = [m["function_id"] for m in group["members"]]
        shipped |= {frozenset((x, y)) for x in members for y in members}
    index = {f.id: n for n, f in enumerate(functions)}
    pairs = cv.candidates(profiles) | {
        (min(i, j), max(i, j))
        for x, y in map(tuple, (p for p in shipped if len(p) == 2))
        for i, j in [(index[x], index[y])]
    }
    out = []
    for i, j in sorted(pairs):
        x, y = functions[i], functions[j]
        if x.file_path == y.file_path and not (
            x.end_line < y.start_line or y.end_line < x.start_line
        ):
            continue  # one is nested in the other
        values = dict(zip(cv.FEATURES, cv.similarity(profiles[i], profiles[j]), strict=True))
        band = "shipped" if frozenset((x.id, y.id)) in shipped else None
        band = band or _band(values["lcs"], values["tree"])
        if band:
            sides = [_side(repo, f) for f in (x, y)]
            if all(sides):
                out.append({"repo": repo.name, "band": band, "a": sides[0], "b": sides[1]})
    return out


def stratify(pairs: list[dict[str, Any]], size: int, seed: int = 0) -> list[dict[str, Any]]:
    """``size`` pairs, shared as evenly as possible between bands, then shuffled."""
    rng = np.random.default_rng(seed)
    bands: dict[str, list[dict[str, Any]]] = {}
    for pair in pairs:
        bands.setdefault(pair["band"], []).append(pair)
    picked: list[dict[str, Any]] = []
    left = sorted(bands.values(), key=len)
    for n, group in enumerate(left):
        take = min(len(group), (size - len(picked)) // (len(left) - n))
        picked += [group[i] for i in rng.permutation(len(group))[:take]]
    return [picked[i] for i in rng.permutation(len(picked))]


def append_sections(existing: str, picked: list[dict[str, Any]], snap: Path) -> str:
    """``existing`` sheet plus ``picked``, every section shuffled so none shows its origin."""
    head, *old = re.split(r"(?=^## \w+\nverdict:)", existing, flags=re.M)
    have = parse_sheet(existing)
    new = [p for p in picked if p["id"] not in have]
    added = re.split(r"(?=^## \w+\nverdict:)", render_sheet(new, snap), flags=re.M)[1:]
    sections = [part.rstrip("\n") + "\n" for part in (*old, *added)]
    order = np.random.default_rng(0).permutation(len(sections))
    return "\n".join([head.rstrip("\n") + "\n", *(sections[i] for i in order)])


def sheet(repos: list[Path], size: int) -> None:
    """Add this detector's pairs to the blind sheet and write the hidden key."""
    if KEY_HASH.exists():
        raise SystemExit(f"{KEY_HASH} exists: the pairs are already in {SHEET}")
    snap = repos[0].resolve().parent
    if any(r.resolve().parent != snap for r in repos):
        raise SystemExit("repositories must be checkouts side by side in one folder")
    pairs, revisions = [], {}
    for repo in repos:
        revisions[repo.name] = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        found = detect(repo.resolve())
        print(f"{repo.name}: " + str(Counter(p["band"] for p in found)))
        pairs += found
    picked = stratify(pairs, size)
    for pair in picked:
        ident = f"{pair['repo']} {pair['a']} {pair['b']}"
        pair["id"] = hashlib.sha256(ident.encode()).hexdigest()[:8]
    existing = SHEET.read_text() if SHEET.exists() else "# Clone pairs to label\n"
    key = {
        "revisions": revisions,
        "population": Counter(p["band"] for p in pairs),
        "pairs": {p["id"]: p["band"] for p in picked},
    }
    SHEET.write_text(append_sections(existing, picked, snap))
    KEY.parent.mkdir(parents=True, exist_ok=True)
    KEY.write_text(json.dumps(key, indent=1) + "\n")
    KEY_HASH.write_text(hashlib.sha256(KEY.read_bytes()).hexdigest() + "\n")
    print(f"added {len(picked)} of {len(pairs)} pairs to {SHEET}")


def wilson(hits: int, n: int) -> tuple[float, float]:
    """95 % Wilson interval of a proportion."""
    z, p = 1.96, hits / n
    mid = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (mid - half) / (1 + z * z / n), (mid + half) / (1 + z * z / n)


def precision_report(labels: dict[str, str], key: dict[str, Any]) -> list[str]:
    """Precision per band, and over what is reported weighted by each band's real size."""
    hits: Counter[str] = Counter()
    seen: Counter[str] = Counter()
    for pair, label in labels.items():
        band = key["pairs"].get(pair)
        if band is None or label not in ("clone", "not"):  # another sample's pair, or unsure
            continue
        seen[band] += 1
        hits[band] += label == "clone"
    lines = []
    for band in sorted(seen):
        low, high = wilson(hits[band], seen[band])
        lines.append(
            f"{band:9s} {hits[band] / seen[band]:.3f} [{low:.3f}, {high:.3f}] n={seen[band]}"
        )
    for name, bands in (("new detector", ("strong", "verified")), ("shipped", ("shipped",))):
        have = [b for b in bands if seen[b]]
        total = sum(key["population"][b] for b in have)
        if not total:
            continue
        rng = np.random.default_rng(0)
        share = np.array([key["population"][b] / total for b in have])
        draws = np.array([rng.beta(hits[b] + 0.5, seen[b] - hits[b] + 0.5, 20_000) for b in have])
        low, high = np.percentile(share @ draws, (2.5, 97.5))
        point = sum(w * hits[b] / seen[b] for w, b in zip(share, have, strict=True))
        lines.append(f"{name}: precision {point:.3f} [{low:.3f}, {high:.3f}] (weighted)")
    return lines


def read_key() -> dict[str, Any]:
    """The hidden bands, only if they are the ones the sheet was drawn with."""
    if not KEY.exists():
        raise SystemExit(f"{KEY} is missing: it holds the bands of the sampled pairs")
    raw = KEY.read_bytes()
    if hashlib.sha256(raw).hexdigest() != KEY_HASH.read_text().strip():
        raise SystemExit(f"{KEY} does not match {KEY_HASH}")
    key: dict[str, Any] = json.loads(raw)
    return key


def score() -> None:
    """Precision of this detector from the verdicts in the sheet."""
    labels = {i: v for i, v in parse_sheet(SHEET.read_text()).items() if v}
    lines = precision_report(labels, read_key())
    if not lines:
        raise SystemExit(f"no verdicts yet in {SHEET}")
    print("\n".join(lines))


def main() -> None:
    """Command line."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "bcb", "bcb-tune", "poj"):
        sub.add_parser(name).add_argument("data", type=Path)
    drawn = sub.add_parser("sheet")
    drawn.add_argument("repos", type=Path, nargs="+")
    drawn.add_argument("--size", type=int, default=150)
    sub.add_parser("score")
    args = ap.parse_args()
    if args.cmd == "prepare":
        prepare(args.data)
    elif args.cmd == "bcb":
        bcb(args.data)
    elif args.cmd == "bcb-tune":
        bcb_tune(args.data)
    elif args.cmd == "poj":
        poj(args.data)
    elif args.cmd == "sheet":
        sheet(args.repos, args.size)
    else:
        score()


if __name__ == "__main__":
    main()
