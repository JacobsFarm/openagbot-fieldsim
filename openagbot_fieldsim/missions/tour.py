"""Volgorde van bezoeken: de kortste rit langs een aantal velden vanaf een begin, met of zonder terugreis.

Afstanden zijn gericht (een doorgang met één richting maakt heen en terug verschillend) en mogen oneindig zijn.
Tot EXACT velden wordt de echte kortste volgorde uitgerekend (Held-Karp); daarboven het dichtstbijzijnde veld als
begin en dan verbeteren tot niets meer helpt (stuk omkeren, stukje van een paar velden verplaatsen).
"""
from __future__ import annotations

import math

EXACT = 10


def tour_cost(order, start, d, end) -> float:
    if not order:
        return 0.0
    return start[order[0]] + sum(d[a][b] for a, b in zip(order, order[1:])) + end[order[-1]]


def _nearest(start, d) -> list[int]:
    left, out, row = set(range(len(start))), [], start
    while left:
        i = min(left, key=lambda j: (row[j], j))
        out.append(i)
        left.remove(i)
        row = d[i]
    return out


def _exact(start, d, end) -> list[int]:
    n = len(start)
    best = {(1 << i, i): (start[i], None) for i in range(n)}
    for mask in range(1, 1 << n):
        for i in range(n):
            here = best.get((mask, i))
            if here is None or here[0] == math.inf:
                continue
            for j in range(n):
                if mask >> j & 1:
                    continue
                c, key = here[0] + d[i][j], (mask | 1 << j, j)
                if key not in best or c < best[key][0]:
                    best[key] = (c, i)
    full = (1 << n) - 1
    last = min((i for i in range(n) if (full, i) in best), key=lambda i: best[(full, i)][0] + end[i], default=None)
    if last is None:
        return _nearest(start, d)
    out, mask = [], full
    while last is not None:
        out.append(last)
        prev = best[(mask, last)][1]
        mask ^= 1 << last
        last = prev
    return out[::-1]


def _improve(order, start, d, end) -> list[int]:
    n, cost = len(order), tour_cost(order, start, d, end)
    better = True
    while better:
        better = False
        for i in range(n):
            for j in range(i + 1, n):
                tries = [order[:i] + order[i:j + 1][::-1] + order[j + 1:]]
                if j - i <= 3:                                   # stukje van 1 tot 3 velden ergens anders neerzetten
                    part, rest = order[i:j], order[:i] + order[j:]
                    tries += [rest[:k] + part + rest[k:] for k in range(len(rest) + 1) if k != i]
                for t in tries:
                    c = tour_cost(t, start, d, end)
                    if c < cost - 1e-6:
                        order, cost, better = t, c, True
    return order


def best_tour(start: list[float], d: list[list[float]], end: list[float] | None = None) -> list[int]:
    """Volgorde van 0..n-1. `start[i]`: van het begin naar i; `d[i][j]`: van i naar j; `end[i]`: van i terug (None =
    geen terugreis)."""
    n = len(start)
    end = end if end is not None else [0.0] * n
    if n <= 1:
        return list(range(n))
    return _exact(start, d, end) if n <= EXACT else _improve(_nearest(start, d), start, d, end)
