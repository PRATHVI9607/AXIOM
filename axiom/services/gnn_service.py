"""GNN intent-graph engine (PRD §7.4).

Builds a call graph of functions with accurate call resolution and scores per-node
risk from token-level signals, structure and one-hop neighbourhood aggregation using
the bundled numpy MLP (heuristic fallback when weights are absent or mismatched).
All passes are O(V+E) and vectorised with numpy.
"""

from __future__ import annotations

import itertools
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from axiom.services.ast_service import ParsedFunction

logger = logging.getLogger(__name__)

NPZ_WEIGHTS_PATH = Path(__file__).resolve().parent.parent / "models" / "gnn_v1.npz"
FEATURE_DIM = 8
MAX_AMBIGUOUS = 5

_ALL = ("python", "javascript", "typescript", "go", "cpp", "rust", "java")
_JS = ("javascript", "typescript")
_SQL = r"(?:select|insert\s+into|update|delete\s+from)\b"

# name -> (weight, languages, compiled regex). Token/word-boundary based: no bare substrings.
_SIGNAL_DEFS: list[tuple[str, float, tuple[str, ...], str]] = [
    ("eval_call", 0.35, ("python", *_JS), r"(?<![\w.])eval\s*\("),
    ("exec_call", 0.35, ("python",), r"(?<![\w.])exec\s*\("),
    ("os_system", 0.30, ("python",), r"\bos\.(?:system|popen)\s*\("),
    (
        "shell_true",
        0.40,
        ("python",),
        r"\bsubprocess\.(?:run|call|Popen|check_output|check_call)\s*\((?s:.){0,300}?shell\s*=\s*True",
    ),
    ("pickle_load", 0.30, ("python",), r"\b(?:pickle|cPickle|marshal|dill)\.loads?\s*\("),
    (
        "yaml_unsafe_load",
        0.30,
        ("python",),
        r"\byaml\.load\s*\((?!.*Loader\s*=\s*(?:yaml\.)?(?:Safe|CSafe)Loader)",
    ),
    (
        "sql_format",
        0.35,
        ("python",),
        rf"""(?i)\.execute(?:many)?\s*\(\s*(?:f["']\s*{_SQL}|["']\s*{_SQL}[^"']*["']\s*(?:%|\+|\.format\s*\())""",
    ),
    (
        "sql_concat",
        0.30,
        (*_JS, "go", "java", "rust", "cpp"),
        rf"""(?i)["'`]\s*{_SQL}[^"'`]*(?:["'`]\s*\+|%[sdv]|\$\{{|\{{\}})""",
    ),
    ("weak_hash", 0.20, ("python",), r"\bhashlib\.(?:md5|sha1)\s*\("),
    (
        "weak_hash",
        0.20,
        (*_JS, "java", "go", "rust", "cpp"),
        r"""(?i)(?:createHash\s*\(\s*["'](?:md5|sha1)|getInstance\s*\(\s*["'](?:md5|sha-?1)|\b(?:md5|sha1)\.(?:New|Sum)\b)""",
    ),
    (
        "hardcoded_secret",
        0.25,
        _ALL,
        r"""(?i)\b(?:\w+_)?(?:password|passwd|secret|api_?key|token)\s*(?::|=|:=)\s*[r]?["'][^"'\s]{6,}["']""",
    ),
    ("path_traversal", 0.15, _ALL, r"""["'][^"'\n]*\.\./"""),
    ("tls_verify_off", 0.25, ("python",), r"\bverify\s*=\s*False\b"),
    ("js_dynamic_code", 0.35, _JS, r"\bnew\s+Function\s*\("),
    ("js_child_process", 0.30, _JS, r"\b(?:child_process\.)?(?:exec|execSync)\s*\(\s*[^)\s]"),
    (
        "js_inner_html",
        0.25,
        _JS,
        r"\.(?:innerHTML|outerHTML)\s*=(?!=)|\bdocument\.write\s*\(|\bdangerouslySetInnerHTML\b",
    ),
    ("go_exec_command", 0.25, ("go",), r"\bexec\.Command\s*\("),
    ("c_unsafe_string", 0.35, ("cpp",), r"(?<![\w.])(?:strcpy|strcat|sprintf|gets)\s*\("),
    ("c_system", 0.30, ("cpp",), r"(?<![\w.:])system\s*\("),
    (
        "java_exec",
        0.30,
        ("java",),
        r"\bRuntime\.getRuntime\s*\(\)\s*\.exec\b|\bnew\s+ProcessBuilder\b",
    ),
    ("java_deserialize", 0.25, ("java",), r"\bnew\s+ObjectInputStream\b"),
    ("rust_unsafe", 0.20, ("rust",), r"\bunsafe\s*\{"),
    ("rust_command", 0.20, ("rust",), r"\bCommand::new\s*\("),
]
_SIGNALS: dict[str, list[tuple[str, float, re.Pattern[str]]]] = {lang: [] for lang in _ALL}
for _name, _w, _langs, _rx in _SIGNAL_DEFS:
    _pat = re.compile(_rx)
    for _lang in _langs:
        _SIGNALS[_lang].append((_name, _w, _pat))

_BRANCH_RE = re.compile(r"\b(?:if|elif|for|while|case|catch|except|match)\b|&&|\|\||\band\b|\bor\b")
_COMMON_METHODS = frozenset(
    [
        "get",
        "set",
        "add",
        "update",
        "items",
        "keys",
        "values",
        "append",
        "extend",
        "pop",
        "remove",
        "clear",
        "copy",
        "join",
        "split",
        "strip",
        "format",
        "read",
        "write",
        "close",
        "open",
        "run",
        "start",
        "stop",
        "send",
        "resolve",
        "exists",
        "load",
        "dump",
        "dumps",
        "loads",
        "parse",
        "encode",
        "decode",
        "lower",
        "upper",
        "replace",
        "find",
        "sort",
        "filter",
        "map",
        "then",
        "catch",
        "push",
        "slice",
        "forEach",
        "toString",
        "equals",
        "hashCode",
        "len",
        "size",
        "String",
        "Error",
        "apply",
        "call",
        "bind",
        "next",
        "emit",
        "on",
        "info",
        "debug",
        "warning",
        "error",
        "exception",
        "log",
        "commit",
        "execute",
        "fetchall",
        "fetchone",
        "query",
        "delete",
        "insert",
        "save",
        "flush",
        "wait",
        "cancel",
        "result",
        "done",
        "list",
        "dict",
        "str",
        "int",
    ]
)
_ASSIGN_RE: dict[str, re.Pattern[str]] = {}


def _assign_re(var: str) -> re.Pattern[str]:
    """Regex for `var = Name(` / `var := Name(` / `var = new Name(` (cached)."""
    pat = re.compile(rf"\b{re.escape(var)}\s*:?=\s*(?:new\s+)?([A-Z]\w*)\s*\(")
    return _ASSIGN_RE.setdefault(var, pat)


_SELF_RECV = frozenset({"self", "this", "cls", "super", "super()", "Self"})
# Receivers that are stdlib/runtime namespaces, never project code.
_EXTERNAL_RECV = frozenset(
    {"console", "Math", "JSON", "Object", "Array", "Promise", "String", "Number", "window",
     "document", "fmt", "os", "sys", "re", "json", "time", "logging", "logger", "log", "std",
     "System", "Arrays", "Collections", "Objects", "path", "fs", "str", "dict", "list", "np",
     "math", "random", "itertools", "functools", "collections"}
)  # fmt: skip


@dataclass
class GraphNode:
    id: str
    label: str
    language: str
    file_path: str
    start_line: int = 0
    end_line: int = 0
    risk_score: float = 0.0
    features: dict[str, Any] = field(default_factory=dict)


@dataclass
class GraphEdge:
    source: str
    target: str
    type: str
    weight: float = 1.0


class _Index:
    """CSR adjacency over node positions; edge s->t means "s calls t"."""

    __slots__ = ("ids", "nodes", "pos", "out_ptr", "out_idx", "out_w", "in_ptr", "in_idx", "in_w")

    def __init__(
        self,
        nodes: dict[str, GraphNode],
        edges: list[GraphEdge],
        arrays: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None,
    ) -> None:
        self.ids = list(nodes)
        self.nodes = list(nodes.values())
        self.pos = {nid: i for i, nid in enumerate(self.ids)}
        n = len(self.ids)
        if arrays is None:
            pos = self.pos
            keep = [
                (pos[e.source], pos[e.target], e.weight)
                for e in edges
                if e.source in pos and e.target in pos
            ]
            src = np.fromiter((k[0] for k in keep), np.int64, len(keep))
            dst = np.fromiter((k[1] for k in keep), np.int64, len(keep))
            w = np.fromiter((k[2] for k in keep), np.float64, len(keep))
        else:
            src, dst, w = arrays
        self.out_ptr, self.out_idx, self.out_w = self._csr(src, dst, w, n)
        self.in_ptr, self.in_idx, self.in_w = self._csr(dst, src, w, n)

    @staticmethod
    def _csr(
        key: np.ndarray, other: np.ndarray, w: np.ndarray, n: int
    ) -> tuple[list[int], list[int], list[float]]:
        order = np.argsort(key, kind="stable")
        ptr = np.zeros(n + 1, np.int64)
        np.cumsum(np.bincount(key, minlength=n), out=ptr[1:])
        return ptr.tolist(), other[order].tolist(), w[order].tolist()


_uid = itertools.count(1)


@dataclass
class IntentGraph:
    """Function call graph; in-place edits are detected by size, else call `touch()`."""

    nodes: dict[str, GraphNode] = field(default_factory=dict)
    edges: list[GraphEdge] = field(default_factory=list)
    version: int = 0
    uid: int = field(default_factory=lambda: next(_uid), init=False, repr=False, compare=False)
    _rev: int = field(default=0, init=False, repr=False, compare=False)
    _idx: _Index | None = field(default=None, init=False, repr=False, compare=False)
    _idx_key: tuple[int, int, int] = field(
        default=(-1, -1, -1), init=False, repr=False, compare=False
    )

    def touch(self) -> None:
        """Invalidate cached indexes/predictions after in-place mutation."""
        self._rev += 1

    @property
    def version_key(self) -> tuple[int, int, int, int]:
        """Changes whenever the graph is mutated (size change or touch())."""
        return (self.uid, len(self.nodes), len(self.edges), self._rev)

    def index(self) -> _Index:
        """Lazily built adjacency index."""
        key = self.version_key[1:]
        if self._idx is None or self._idx_key != key:
            self._idx = _Index(self.nodes, self.edges)
            self._idx_key = key
        return self._idx

    def neighbors(self, node_id: str) -> list[tuple[str, float]]:
        """Outgoing (callee id, weight) pairs in O(out-degree)."""
        idx = self.index()
        i = idx.pos.get(node_id)
        if i is None:
            return []
        a, b = idx.out_ptr[i], idx.out_ptr[i + 1]
        return [(idx.ids[j], w) for j, w in zip(idx.out_idx[a:b], idx.out_w[a:b], strict=False)]

    def callees(self, node_id: str) -> list[str]:
        """Ids of functions called by `node_id`."""
        return [n for n, _ in self.neighbors(node_id)]

    def callers(self, node_id: str) -> list[str]:
        """Ids of functions that call `node_id`."""
        idx = self.index()
        i = idx.pos.get(node_id)
        if i is None:
            return []
        return [idx.ids[j] for j in idx.in_idx[idx.in_ptr[i] : idx.in_ptr[i + 1]]]

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe representation."""
        return {
            "version": self.version,
            "nodes": [
                {
                    "id": n.id,
                    "label": n.label,
                    "language": n.language,
                    "file_path": n.file_path,
                    "start_line": n.start_line,
                    "end_line": n.end_line,
                    "risk_score": n.risk_score,
                    "features": n.features,
                }
                for n in self.nodes.values()
            ],
            "edges": [
                {"source": e.source, "target": e.target, "type": e.type, "weight": e.weight}
                for e in self.edges
            ],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> IntentGraph:
        """Inverse of `to_dict`."""
        g = cls(version=int(d.get("version", 0)))
        for n in d.get("nodes", []):
            g.nodes[n["id"]] = GraphNode(
                id=n["id"],
                label=n.get("label", ""),
                language=n.get("language", ""),
                file_path=n.get("file_path", ""),
                start_line=int(n.get("start_line", 0)),
                end_line=int(n.get("end_line", 0)),
                risk_score=float(n.get("risk_score", 0.0)),
                features=dict(n.get("features", {})),
            )
        for e in d.get("edges", []):
            g.edges.append(
                GraphEdge(
                    e["source"], e["target"], e.get("type", "CALLS"), float(e.get("weight", 1.0))
                )
            )
        return g


def _module_match(file_segs: list[str], module: str) -> bool:
    """True if the dotted `module` plausibly names a file/dir with these path segments."""
    m = module.split(".")
    k = min(len(m), len(file_segs), 2)
    return k > 0 and file_segs[-k:] == m[-k:]


def _file_segs(path: str) -> tuple[list[str], list[str]]:
    """Dotted segments of a file stem and of its directory ('a/b/c.py' -> [a,b,c], [a,b])."""
    parts = [p for p in re.split(r"[/\\]", path) if p]
    if parts:
        parts[-1] = parts[-1].rsplit(".", 1)[0]
    stem = parts if parts[-1:] not in (["__init__"], ["index"], ["mod"]) else parts[:-1]
    return stem, parts[:-1]


class GNNEngine:
    """Constructs intent graphs and produces node risk scores."""

    def __init__(self) -> None:
        self._weights: dict[str, np.ndarray] | None = None
        self._model_ready = self._try_load_model()

    def _try_load_model(self) -> bool:
        """Load bundled numpy weights; require shapes matching the 2*FEATURE_DIM MLP."""
        if not NPZ_WEIGHTS_PATH.exists():
            logger.info("GNN weights %s missing - heuristic scorer.", NPZ_WEIGHTS_PATH.name)
            return False
        try:
            with np.load(NPZ_WEIGHTS_PATH) as data:
                w = {k: np.asarray(data[k], dtype=np.float32) for k in ("w1", "b1", "w2", "b2")}
        except (OSError, KeyError, ValueError) as exc:
            logger.warning("Failed to load GNN weights, heuristic fallback: %s", exc)
            return False
        h = w["w1"].shape[1] if w["w1"].ndim == 2 else -1
        if w["w1"].shape != (2 * FEATURE_DIM, h) or w["b1"].shape != (h,) or w["w2"].size != h:
            logger.warning("GNN weight shapes mismatch, heuristic fallback")
            return False
        w["w2"] = w["w2"].reshape(h)
        self._weights = w
        return True

    # ── graph construction ──────────────────────────────
    def build_graph(
        self,
        functions: list[ParsedFunction],
        runtime: dict[str, dict[str, Any]] | None = None,
    ) -> IntentGraph:
        """Build nodes + resolved CALLS edges, fill `called_by`, and score risk."""
        runtime = runtime or {}
        n = len(functions)
        graph = IntentGraph()
        sig_scores = np.zeros(n, np.float32)
        loc = np.zeros(n, np.float32)
        branches = np.zeros(n, np.float32)
        rt = np.zeros((n, 4), np.float32)
        rt_keys = ("file_access_count", "net_connect_count", "spawn_count", "priv_esc_count")
        signal_names: list[list[str]] = []
        for i, fn in enumerate(functions):
            names, total = self._signals(fn)
            signal_names.append(names)
            sig_scores[i] = total
            loc[i] = fn.end_line - fn.start_line + 1
            branches[i] = len(_BRANCH_RE.findall(fn.source_text)) if fn.source_text else 0
            extra = runtime.get(fn.id) or {}
            for c, key in enumerate(rt_keys):
                rt[i, c] = float(extra.get(key, 0) or 0)
            graph.nodes[fn.id] = GraphNode(
                id=fn.id,
                label=fn.function_name,
                language=fn.language,
                file_path=fn.file_path,
                start_line=fn.start_line,
                end_line=fn.end_line,
                features={
                    "loc": int(loc[i]),
                    "branches": int(branches[i]),
                    "signals": names,
                    **extra,
                },
            )

        edge_w = self._resolve_calls(functions)
        src = np.fromiter((s for s, _ in edge_w), np.int64, len(edge_w))
        dst = np.fromiter((t for _, t in edge_w), np.int64, len(edge_w))
        wts = np.fromiter(edge_w.values(), np.float32, len(edge_w))
        ids = [f.id for f in functions]
        graph.edges = [GraphEdge(ids[s], ids[t], "CALLS", float(w)) for (s, t), w in edge_w.items()]
        callers: list[list[str]] = [[] for _ in range(n)]
        for s, t in edge_w:
            callers[t].append(ids[s])
        for i, fn in enumerate(functions):
            fn.called_by = sorted(callers[i])

        fan_in = np.bincount(dst, minlength=n).astype(np.float32)
        fan_out = np.bincount(src, minlength=n).astype(np.float32)
        for i, fn in enumerate(functions):
            f = graph.nodes[fn.id].features
            f["fan_in"] = int(fan_in[i])
            f["fan_out"] = int(fan_out[i])

        risk = self._score(sig_scores, loc, branches, fan_in, fan_out, rt, src, dst, wts)
        for i, fn in enumerate(functions):
            graph.nodes[fn.id].risk_score = float(risk[i])
        if len(graph.nodes) == n:  # unique ids: positions line up with `functions`
            graph._idx = _Index(graph.nodes, graph.edges, (src, dst, wts.astype(np.float64)))
            graph._idx_key = graph.version_key[1:]
        return graph

    @staticmethod
    def _signals(fn: ParsedFunction) -> tuple[list[str], float]:
        """Matched risk-signal names and summed weight for a function."""
        rules = _SIGNALS.get(fn.language)
        text = fn.source_text
        if not rules or not text:
            return [], 0.0
        seen: dict[str, float] = {}
        for name, weight, pat in rules:
            if name not in seen and pat.search(text):
                seen[name] = weight
        return list(seen), sum(seen.values())

    @staticmethod
    def _resolve_calls(functions: list[ParsedFunction]) -> dict[tuple[int, int], float]:
        """Resolve call refs to (caller_idx, callee_idx) -> weight. Never crosses languages."""
        by_name: dict[tuple[str, str], list[int]] = {}
        by_file_name: dict[tuple[str, str], list[int]] = {}
        by_qname: dict[tuple[str, str], list[int]] = {}
        segs: dict[str, tuple[list[str], list[str]]] = {}
        for i, f in enumerate(functions):
            by_name.setdefault((f.language, f.function_name), []).append(i)
            by_file_name.setdefault((f.file_path, f.function_name), []).append(i)
            by_qname.setdefault((f.language, f.qualified_name), []).append(i)
            if f.file_path not in segs:
                segs[f.file_path] = _file_segs(f.file_path)

        def in_module(idxs: list[int], module: str) -> list[int]:
            return [
                j
                for j in idxs
                if _module_match(segs[functions[j].file_path][0], module)
                or _module_match(segs[functions[j].file_path][1], module)
            ]

        edges: dict[tuple[int, int], float] = {}

        def link(i: int, cands: list[int]) -> bool:
            cands = [j for j in cands if j != i]
            if not cands or len(cands) > MAX_AMBIGUOUS:
                return bool(cands)  # too ambiguous: consumed but skipped
            w = 1.0 / len(cands)
            for j in cands:
                if edges.get((i, j), 0.0) < w:
                    edges[(i, j)] = w
            return True

        for i, f in enumerate(functions):
            lang, imports = f.language, f.imports
            method_lang = lang in ("java", "cpp", "rust")
            refs = f.call_refs or [[c, ""] for c in f.calls]
            for name, recv in refs:
                cands_all = by_name.get((lang, name), [])
                if not cands_all and (recv or name not in imports):
                    continue
                if recv in _SELF_RECV:
                    same_cls = [
                        j for j in cands_all
                        if f.class_name and functions[j].class_name == f.class_name
                    ]  # fmt: skip
                    local = [j for j in same_cls if functions[j].file_path == f.file_path]
                    if link(i, local or same_cls):
                        continue
                    continue  # bases unknown: never guess across classes
                if recv == "new":
                    link(
                        i,
                        [j for j in cands_all if functions[j].class_name == name] or cands_all[:0],
                    )
                    continue
                if recv:
                    head = recv.split(".")[0]
                    q = by_qname.get((lang, f"{recv}.{name}"))
                    if q:  # Foo.bar where Foo is a project class
                        link(i, q)
                        continue
                    target = imports.get(recv) or imports.get(head)
                    if target is not None:  # module alias or imported symbol
                        mod = imports.get(recv) or target
                        hit = in_module(cands_all, mod) or in_module(
                            cands_all, mod.rsplit(".", 1)[0]
                        )
                        link(i, hit)  # external module: nothing to link
                        continue
                    if head in _EXTERNAL_RECV:
                        continue
                    m = _ASSIGN_RE.get(recv) or _assign_re(recv)
                    ctor = m.search(f.source_text) if recv.isidentifier() else None
                    if ctor:  # x = Foo(); x.bar()
                        link(i, by_qname.get((lang, f"{ctor.group(1)}.{name}"), []))
                        continue
                    if name in _COMMON_METHODS or len(cands_all) != 1:
                        continue
                    j = cands_all[0]
                    if j != i and edges.get((i, j), 0.0) < 0.5:
                        edges[(i, j)] = 0.5
                    continue
                # plain call
                same = by_file_name.get((f.file_path, name), [])
                if method_lang:
                    pick = (
                        [
                            j
                            for j in same
                            if f.class_name and functions[j].class_name == f.class_name
                        ]
                        or [j for j in same if not functions[j].class_name]
                        or same
                    )
                else:
                    pick = [j for j in same if not functions[j].class_name]
                if link(i, pick):
                    continue
                target = imports.get(name)
                if target is not None:
                    mod, _, real = target.rpartition(".")
                    hit = in_module(by_name.get((lang, real), []), mod) if mod else []
                    link(i, hit or in_module(cands_all, target))
                    continue
                pool = (
                    cands_all
                    if method_lang
                    else [j for j in cands_all if not functions[j].class_name]
                )
                link(i, pool)
        return edges

    # ── scoring ─────────────────────────────────────────
    def _score(
        self,
        sig: np.ndarray,
        loc: np.ndarray,
        branches: np.ndarray,
        fan_in: np.ndarray,
        fan_out: np.ndarray,
        rt: np.ndarray,
        src: np.ndarray,
        dst: np.ndarray,
        wts: np.ndarray,
    ) -> np.ndarray:
        """Risk in [0,1] per node from the MLP (or heuristic) over self + neighbour features."""
        n = len(sig)
        if n == 0:
            return np.zeros(0, np.float32)
        feats = np.stack(
            [
                np.minimum(sig, 2.0) / 2.0,
                np.maximum(np.minimum(loc / 100.0, 1.0), np.minimum(branches / 15.0, 1.0)),
                np.minimum(fan_in / 10.0, 1.0),
                np.minimum(fan_out / 10.0, 1.0),
                np.minimum(rt[:, 0] / 10.0, 1.0),
                np.minimum(rt[:, 1] / 10.0, 1.0),
                np.minimum(rt[:, 2] / 5.0, 1.0),
                np.minimum(rt[:, 3] / 3.0, 1.0),
            ],
            axis=1,
        ).astype(np.float32)
        if self._weights is not None:
            # undirected one-hop mean aggregation
            agg = np.zeros_like(feats)
            deg = np.bincount(src, minlength=n) + np.bincount(dst, minlength=n)
            for c in range(FEATURE_DIM):
                agg[:, c] = np.bincount(src, weights=feats[dst, c], minlength=n) + np.bincount(
                    dst, weights=feats[src, c], minlength=n
                )
            agg /= np.maximum(deg, 1)[:, None]
            w = self._weights
            h = np.maximum(np.concatenate([feats, agg], axis=1) @ w["w1"] + w["b1"], 0.0)
            logit = h @ w["w2"] + w["b2"].reshape(-1)[0]
            out: np.ndarray = np.round(1.0 / (1.0 + np.exp(-np.clip(logit, -30, 30))), 4)
            return out
        raw = (
            sig
            + np.minimum(fan_in * 0.03, 0.2)
            + 0.1 * (branches > 15)
            + 0.1 * (loc > 100)
            + 0.3 * feats[:, 4:].max(axis=1)
        )
        sq: np.ndarray = np.round(1.0 / (1.0 + np.exp(-3.0 * (raw - 0.5))), 4)
        return sq.astype(np.float32)

    @staticmethod
    def codebase_health(graph: IntentGraph) -> float:
        """Overall health = 1 - mean(risk). Higher is healthier."""
        if not graph.nodes:
            return 1.0
        mean_risk = sum(n.risk_score for n in graph.nodes.values()) / len(graph.nodes)
        return round(1 - mean_risk, 4)


_engine: GNNEngine | None = None


def get_gnn() -> GNNEngine:
    """Process-wide engine instance."""
    global _engine
    if _engine is None:
        _engine = GNNEngine()
    return _engine
