"""Cascading failure predictor: damped max-product impact propagation to callers (PRD §7.5)."""

from __future__ import annotations

import heapq
import threading
from collections import OrderedDict
from itertools import chain
from typing import TYPE_CHECKING, Any

from axiom.services.gnn_service import GraphNode, IntentGraph, _Index

if TYPE_CHECKING:
    from axiom.services.recorded_calls import Observed

MIN_IMPACT = 0.001  # a caller less likely to fail than this is not listed
DECAY = 0.85
_CACHE_SIZE = 32


class FailurePredictor:
    """Computes which functions break (transitively, via callers) when a target fails.

    impact(target)=1; impact(caller) = max over callees c of impact(c) * DECAY * w(caller->c).
    This is exact max-product (Dijkstra, impacts only shrink) so the best path doubles as the
    explanation: every reported `failure_path` is a real chain of call edges.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()  # cache is shared across executor threads
        # (graph version, target, min_impact, guessed) -> {pos: (impact, hops, parent_pos)}
        self._cache: OrderedDict[tuple[Any, ...], dict[int, tuple[float, int, int]]] = OrderedDict()

    def predict_blast_radius(
        self,
        graph: IntentGraph,
        target_id: str,
        top_k: int = 10,
        min_impact: float = MIN_IMPACT,
        include_guessed: bool = False,
    ) -> list[dict[str, Any]]:
        """Rank affected callers of `target_id`. Raises KeyError for an unknown target.

        Follows calls and function references; guess-confidence edges only if `include_guessed`.
        """
        if target_id not in graph.nodes:
            raise KeyError(target_id)
        idx = graph.index(include_guessed)
        reach = self._propagate(graph, idx.pos[target_id], min_impact, include_guessed)
        nodes = idx.nodes
        scored = [
            (min(1.0, max(0.0, imp * (0.5 + 0.5 * nodes[p].risk_score))), imp, p)
            for p, (imp, _h, _par) in reach.items()
        ]
        top = heapq.nsmallest(max(top_k, 0), scored, key=lambda t: (-t[0], idx.ids[t[2]]))
        results: list[dict[str, Any]] = []
        for risk, impact, p in top:
            node = graph.nodes[idx.ids[p]]
            chain = self._chain(reach, p, idx.pos[target_id])
            path_ids = [idx.ids[q] for q in chain]
            labels = [graph.nodes[i].label for i in path_ids]
            results.append(
                {
                    "function_id": node.id,
                    "function_name": node.label,
                    "file_path": node.file_path,
                    "risk_score": round(risk, 4),
                    "failure_path": labels,
                    "failure_reason": self._reason(node, labels),
                    "hops": reach[p][1],
                    "impact": round(impact, 4),
                    "path_ids": path_ids,
                }
            )
        return results

    def affected(self, graph: IntentGraph, target_id: str) -> int:
        """Size of the blast radius of `target_id`, without ranking or explaining it."""
        start = graph.index().pos[target_id]
        return len(self._propagate(graph, start, MIN_IMPACT, False))

    def _propagate(
        self, graph: IntentGraph, start: int, min_impact: float, include_guessed: bool
    ) -> dict[int, tuple[float, int, int]]:
        """Best-impact (impact, hops, parent) for every node reaching `start`; start excluded."""
        observed = graph.observed
        seen = observed.digest if observed else ""
        key = (*graph.version_key, seen, start, min_impact, include_guessed)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
        idx = graph.index(include_guessed)
        in_ptr, in_idx, in_w = idx.in_ptr, idx.in_idx, idx.in_w
        extra, ruled_out = self._evidence(idx, start, observed) if observed else ({}, set())
        best: dict[int, tuple[float, int, int]] = {start: (1.0, 0, -1)}
        done: set[int] = set()
        heap: list[tuple[float, int]] = [(-1.0, start)]
        while heap:
            neg, v = heapq.heappop(heap)
            if v in done:
                continue
            done.add(v)
            imp_v, hops_v, _ = best[v]
            decayed = imp_v * DECAY
            span = range(in_ptr[v], in_ptr[v + 1])  # in_idx[k] calls v
            for u, w in chain(((in_idx[k], in_w[k]) for k in span), extra.get(v, ())):
                cand = decayed * (w if w < 1.0 else 1.0)
                if cand < min_impact or u in done or u in ruled_out:
                    continue
                cur = best.get(u)
                if cur is None or cand > cur[0]:
                    best[u] = (cand, hops_v + 1, v)
                    heapq.heappush(heap, (-cand, u))
        del best[start]
        with self._lock:
            self._cache[key] = best
            while len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)
        return best

    @staticmethod
    def _evidence(
        idx: _Index, start: int, observed: Observed
    ) -> tuple[dict[int, list[tuple[int, float]]], set[int]]:
        """What the recorded tests say about the callers of `start`.

        Returns the calls seen on a stack that led to it, and the callers they rule out. A caller
        that can reach it through code edited since the recording is not ruled out.
        """
        ids, pos, target = idx.ids, idx.pos, idx.ids[start]
        above = {i for i in observed.above.get(target, ()) if i in pos}
        extra = {
            pos[i]: [(pos[c], 1.0) for c in sorted(observed.callers.get(i, set()) & above)]
            for i in above | {target}
        }

        def reach(todo: list[int]) -> set[int]:
            found = set(todo)
            while todo:
                v = todo.pop()
                near = list(idx.in_idx[idx.in_ptr[v] : idx.in_ptr[v + 1]])
                for u in near + [c for c, _ in extra.get(v, ())]:
                    if u not in found:
                        found.add(u)
                        todo.append(u)
            return found

        callers = reach([start]) - {start}
        edited = reach([u for u in callers if ids[u] not in observed.current])
        return extra, {u for u in callers - edited if observed.rules_out(ids[u], target)}

    @staticmethod
    def _chain(reach: dict[int, tuple[float, int, int]], p: int, start: int) -> list[int]:
        """Positions from target down to p along parent pointers."""
        out = [p]
        while out[-1] != start:
            out.append(reach[out[-1]][2])
        out.reverse()
        return out

    @staticmethod
    def _reason(node: GraphNode, labels: list[str]) -> str:
        """Human explanation from the real path and the node's matched risk signals."""
        hops = len(labels) - 1
        if hops <= 1:
            how = f"calls {labels[0]} directly"
        else:
            how = f"depends on {labels[0]} through {hops} calls ({' -> '.join(reversed(labels))})"
        signals = node.features.get("signals") or []
        taint = node.features.get("taint") or {}
        tagged = [
            f"{s} (user-controlled input)" if taint.get(s) == "tainted" else s for s in signals
        ]
        extra = f"; risk signals: {', '.join(tagged)}" if signals else ""
        return f"{node.label} {how}{extra} (node risk {node.risk_score:.2f})"


_predictor: FailurePredictor | None = None


def get_predictor() -> FailurePredictor:
    """Process-wide predictor instance."""
    global _predictor
    if _predictor is None:
        _predictor = FailurePredictor()
    return _predictor
