# RiskGNN: 2 GraphSAGE-mean layers + 1 GAT layer + sigmoid node head, plain torch.
from __future__ import annotations

import torch
from torch import Tensor, nn


def _both(ei: Tensor) -> Tensor:
    """Messages flow along calls in both directions (callers and callees both matter)."""
    return torch.cat([ei, ei.flip(0)], dim=1)


class SageLayer(nn.Module):
    """h' = relu(W_self h + W_nb mean_{j->i} h_j), mean via index_add_ / degree."""

    def __init__(self, i: int, o: int, dropout: float) -> None:
        super().__init__()
        self.self_lin, self.nb_lin = nn.Linear(i, o), nn.Linear(i, o, bias=False)
        self.drop = nn.Dropout(dropout)

    def forward(self, h: Tensor, ei: Tensor) -> Tensor:
        src, dst = ei
        agg = torch.zeros_like(h).index_add_(0, dst, h[src])
        deg = torch.zeros(h.size(0), device=h.device).index_add_(
            0, dst, torch.ones(dst.size(0), device=h.device)
        )
        agg = agg / deg.clamp(min=1.0).unsqueeze(1)
        out: Tensor = self.drop(torch.relu(self.self_lin(h) + self.nb_lin(agg)))
        return out


class GATLayer(nn.Module):
    """Multi-head attention (self-loops added), manual segment softmax, concat -> linear."""

    def __init__(self, i: int, o: int, heads: int = 4) -> None:
        super().__init__()
        self.heads, self.d = heads, o // heads
        self.w = nn.Linear(i, heads * self.d, bias=False)
        self.a_src = nn.Parameter(torch.randn(heads, self.d) * 0.1)
        self.a_dst = nn.Parameter(torch.randn(heads, self.d) * 0.1)
        self.out = nn.Linear(heads * self.d, o)

    def forward(self, h: Tensor, ei: Tensor) -> Tensor:
        n = h.size(0)
        loops = torch.arange(n, device=h.device)
        src = torch.cat([ei[0], loops])
        dst = torch.cat([ei[1], loops])
        z = self.w(h).view(n, self.heads, self.d)
        e = torch.nn.functional.leaky_relu(
            (z * self.a_src).sum(-1)[src] + (z * self.a_dst).sum(-1)[dst], 0.2
        )  # [E, H]
        idx = dst.unsqueeze(1).expand_as(e)
        mx = torch.full((n, self.heads), float("-inf"), device=h.device)
        mx = mx.scatter_reduce(0, idx, e, "amax", include_self=True)
        ex = torch.exp(e - mx[dst])
        den = torch.zeros(n, self.heads, device=h.device).index_add_(0, dst, ex)
        alpha = ex / den[dst].clamp(min=1e-16)
        msg = z[src] * alpha.unsqueeze(-1)
        agg = torch.zeros_like(z).index_add_(0, dst, msg)
        return torch.relu(self.out(agg.reshape(n, -1)))


class RiskGNN(nn.Module):
    """Per-function risk in (0, 1). Input X [N, in_dim], edge_index [2, E] (caller -> callee)."""

    def __init__(self, in_dim: int, hidden: int = 128, dropout: float = 0.3) -> None:
        super().__init__()
        self.s1 = SageLayer(in_dim, hidden, dropout)
        self.s2 = SageLayer(hidden, hidden, dropout)
        self.gat = GATLayer(hidden, hidden, heads=4)
        self.head = nn.Linear(hidden, 1)

    def logits(self, x: Tensor, edge_index: Tensor) -> Tensor:
        """Pre-sigmoid scores [N] (use with BCEWithLogitsLoss)."""
        ei = _both(edge_index)
        h = self.s2(self.s1(x, ei), ei)
        out: Tensor = self.head(self.gat(h, ei)).squeeze(-1)
        return out

    def forward(self, x: Tensor, edge_index: Tensor) -> Tensor:
        """Risk probabilities [N]."""
        return torch.sigmoid(self.logits(x, edge_index))
