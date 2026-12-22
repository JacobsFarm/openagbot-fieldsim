"""Volgorde van de velden: kortste rit in plaats van steeds het dichtstbijzijnde veld."""
import itertools
import math
import random

import pytest

from openagbot_fieldsim.missions.tour import EXACT, _nearest, best_tour, tour_cost


def problem(n, seed, home=True):
    r = random.Random(seed)
    pts = [(r.uniform(0, 100), r.uniform(0, 100)) for _ in range(n)]
    start = [math.dist((0, 0), p) for p in pts]
    d = [[math.dist(a, b) * r.uniform(1.0, 1.2) for b in pts] for a in pts]        # gericht: heen is niet terug
    return start, d, list(start) if home else [0.0] * n


@pytest.mark.parametrize("home", [True, False])
def test_small_tours_are_optimal(home):
    for seed in range(5):
        start, d, end = problem(6, seed, home)
        best = min(tour_cost(p, start, d, end) for p in itertools.permutations(range(6)))
        assert tour_cost(best_tour(start, d, end), start, d, end) == pytest.approx(best)


def test_large_tours_beat_the_nearest_field():
    old = new = 0.0
    for seed in range(5):
        start, d, end = problem(EXACT + 12, seed)
        order = best_tour(start, d, end)
        assert sorted(order) == list(range(EXACT + 12))
        a, b = tour_cost(_nearest(start, d), start, d, end), tour_cost(order, start, d, end)
        assert b <= a + 1e-6
        old, new = old + a, new + b
    assert new < 0.92 * old


def test_one_way_and_trivial_cases():
    inf = math.inf
    assert best_tour([], [], []) == [] and best_tour([3.0], [[0.0]]) == [0]
    # 1 is alleen via 0 te bereiken, en van 1 kun je niet naar 0
    assert best_tour([5.0, inf], [[0.0, 1.0], [inf, 0.0]]) == [0, 1]
