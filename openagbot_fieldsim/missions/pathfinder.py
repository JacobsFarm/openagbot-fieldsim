"""Padzoeker voor waar een losse Dubins-bocht of een kopakkerring niet past: door een kromme hals naar het volgende
deel van een veld, of om een obstakel heen naar de volgende baan.

Hybride A*: vanaf de stand van de robot steeds een kort stukje (rechtdoor, of links of rechts met de draaicirkel of
een ruimere bocht), geleid door de kortste weg over een raster van het rijgebied. Komt een Dubins-pad naar het doel
binnen het gebied uit, dan is hij klaar. Elk stukje wordt exact tegen het rijgebied getoetst; het raster stuurt alleen
de volgorde van zoeken. Daarna worden omwegen rechtgetrokken. Alleen vooruit.

Lokale meters, theta wiskundig (tegen de klok in vanaf oost), zelfde als dubins.py.
"""
from __future__ import annotations

import heapq
import math

import numpy as np
import shapely
from shapely import prepare
from shapely.geometry import LineString, Point

from openagbot_fieldsim.missions.dubins import dubins_all

STEP_M = 1.2                  # lengte van een stukje
CELL_M = 1.0                  # raster voor de schatting van de resterende weg
MAX_NODES = 12000


def _length(pts) -> float:
    return sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(pts, pts[1:]))


class PathFinder:
    def __init__(self, region, radius: float, point_step_m: float = 0.5):
        """`region`: waar het regelpunt mag komen (Polygon of MultiPolygon)."""
        self.R = radius
        self.step = point_step_m
        self.region = region
        prepare(self.region)
        self.parts = [g for g in getattr(region, "geoms", [region]) if g.area > 0]
        for g in self.parts:
            prepare(g)
        self._free = None
        self._fields: dict = {}
        self._room: dict = {}
        # Stukjes in het robotframe: per kromming de punten (x vooruit, y links, dtheta)
        self._moves = []
        n = max(2, int(math.ceil(STEP_M / point_step_m)))
        for k in (0.0, 1.0 / radius, -1.0 / radius, 0.4 / radius, -0.4 / radius):
            pts = []
            for i in range(1, n + 1):
                s = STEP_M * i / n
                pts.append((s, 0.0, 0.0) if k == 0.0 else
                           (math.sin(k * s) / k, (1.0 - math.cos(k * s)) / k, k * s))
            self._moves.append((k, pts))

    # ------------------------------------------------------------------ gebied
    def part_of(self, p) -> int | None:
        q = Point(p[0], p[1])
        return next((i for i, g in enumerate(self.parts) if g.covers(q)), None)

    def connected(self, a, b) -> bool:
        """Liggen a en b in hetzelfde aaneengesloten stuk rijgebied? Zo niet, dan is er zeker geen pad."""
        i = self.part_of(a)
        return i is not None and i == self.part_of(b)

    def fits(self, pts) -> bool:
        return self.region.contains(LineString([(p[0], p[1]) for p in pts]))

    def _raster(self):
        if self._free is None:
            x0, y0, x1, y1 = self.region.bounds
            nx, ny = int((x1 - x0) / CELL_M) + 3, int((y1 - y0) / CELL_M) + 3
            self._x0, self._y0 = x0 - CELL_M, y0 - CELL_M
            xs = self._x0 + (np.arange(nx) + 0.5) * CELL_M
            ys = self._y0 + (np.arange(ny) + 0.5) * CELL_M
            wide = self.region.buffer(0.7 * CELL_M)              # ruim: een smalle hals mag niet uit het raster vallen
            prepare(wide)
            gx, gy = np.meshgrid(xs, ys, indexing="ij")
            self._free = shapely.contains_xy(wide, gx, gy)
        return self._free

    def _cell(self, p):
        return int((p[0] - self._x0) / CELL_M), int((p[1] - self._y0) / CELL_M)

    def _to_go(self, goal, start) -> dict:
        """Kortste weg over het raster naar het doel, voor de cellen waar een pad vanaf de start langs kan komen: A*
        van het doel naar de start, en dan door tot alles wat hooguit wat om is ook bekend is."""
        free = self._raster()
        g, st = self._cell(goal), self._cell(start)
        have = self._fields.get((g, st))
        if have is not None:
            return have
        nx, ny = free.shape
        ok = free.tobytes()                                       # sneller per cel op te vragen dan een numpy-array
        sx, sy = st
        diag = math.sqrt(2.0)
        nbs = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0), (1, 1, diag), (1, -1, diag), (-1, 1, diag),
               (-1, -1, diag)]
        dist = {g: 0.0}
        done: dict = {}
        limit = math.inf                                          # in cellen
        pq = [(math.hypot(g[0] - sx, g[1] - sy), 0.0, g)]
        while pq:
            f, d, c = heapq.heappop(pq)
            if f > limit:
                break
            if c in done:
                continue
            done[c] = d * CELL_M
            if c == st:
                limit = 1.15 * d + 10.0 / CELL_M
            cx, cy = c
            for dx, dy, w in nbs:
                x, y = cx + dx, cy + dy
                if not (0 <= x < nx and 0 <= y < ny) or not ok[x * ny + y]:
                    continue
                q, nd = (x, y), d + w
                if nd < dist.get(q, math.inf):
                    dist[q] = nd
                    heapq.heappush(pq, (nd + math.hypot(x - sx, y - sy), nd, q))
        if len(self._fields) >= 4:                                # groot: alleen de laatste paar bewaren
            self._fields.pop(next(iter(self._fields)))
        self._fields[(g, st)] = done
        return done

    # ------------------------------------------------------------------ zoeken
    def _shot(self, a, b, longest: float):
        for p in dubins_all(a, b, self.R)[:4]:
            if p.length > longest:
                break
            pts = p.sample(self.step)
            if self.fits(pts):
                return pts
        return None

    def has_room(self, p) -> bool:
        """Kan de robot vanuit deze stand vooruit wegkomen (een paar draaicirkels ver), of staat hij vast, bv. met de
        neus in een hoek? Snel: zo ver mogelijk weg eerst."""
        k0 = (round(p[0], 1), round(p[1], 1), round(p[2], 2))
        if k0 in self._room:
            return self._room[k0]
        pq, seen, n, res = [(0.0, 0, tuple(p[:3]))], set(), 0, False
        while pq:
            far, _, pose = heapq.heappop(pq)
            if -far > 4.0 * self.R or len(seen) > 400:
                res = True                                       # weg, of zoveel mogelijkheden dat hij niet vast staat
                break
            c, s = math.cos(pose[2]), math.sin(pose[2])
            for _, move in self._moves:
                pts = [(pose[0] + x * c - y * s, pose[1] + x * s + y * c, pose[2] + dt) for x, y, dt in move]
                e = pts[-1]
                k = (round(e[0] / 0.7), round(e[1] / 0.7), round((e[2] % (2.0 * math.pi)) / (math.pi / 12.0)) % 24)
                if k in seen or not self.fits([pose, *pts]):
                    continue
                seen.add(k)
                n += 1
                heapq.heappush(pq, (-math.hypot(e[0] - p[0], e[1] - p[1]), n, e))
        self._room[k0] = res
        return res

    def find(self, a, b, max_nodes: int = MAX_NODES) -> list | None:
        """Pad van stand a naar stand b als punten (x, y, theta), of None."""
        if not self.connected(a, b):
            return None
        a, b = tuple(a[:3]), tuple(b[:3])
        # Een pad vooruit van a naar b is achterstevoren een pad vooruit van b (omgedraaid) naar a: kan hij daar niet
        # weg, dan kan hij er ook niet in
        if not self.has_room(a) or not self.has_room((b[0], b[1], b[2] + math.pi)):
            return None
        togo = self._to_go(b, a)

        def h(p):
            return togo.get(self._cell(p), math.inf)

        def key(p):
            return (round(p[0] / 0.7), round(p[1] / 0.7), round((p[2] % (2.0 * math.pi)) / (math.pi / 12.0)) % 24)

        if h(a) == math.inf:
            return None
        nodes = [(a, None, None, 0.0)]                           # (stand, vorige, punten van het stukje, kromming)
        best_g = {key(a): 0.0}
        pq = [(h(a), 0, 0.0)]
        closed = set()
        n = 0
        while pq and n < max_nodes:
            _, i, g = heapq.heappop(pq)
            pose, _, _, k0 = nodes[i]
            kk = key(pose)
            if kk in closed:
                continue
            closed.add(kk)
            n += 1
            left = h(pose)
            if left < 10.0 * self.R and (n % 4 == 1 or left < 2.0 * self.R):
                shot = self._shot(pose, b, 1.5 * left + 2.0 * math.pi * self.R)
                if shot is not None:
                    pts = list(shot)
                    while nodes[i][1] is not None:
                        pts = [nodes[nodes[i][1]][0], *nodes[i][2][:-1], *pts]
                        i = nodes[i][1]
                    return self._shorten(pts)
            c, s = math.cos(pose[2]), math.sin(pose[2])
            for k, move in self._moves:
                pts = [(pose[0] + x * c - y * s, pose[1] + x * s + y * c, pose[2] + dt) for x, y, dt in move]
                end = pts[-1]
                ek = key(end)
                if ek in closed:
                    continue
                he = h(end)
                ng = g + STEP_M + 0.3 * abs(k - k0) * self.R
                if he == math.inf or ng >= best_g.get(ek, math.inf) or not self.fits([pose, *pts]):
                    continue
                best_g[ek] = ng
                nodes.append((end, i, pts, k))
                heapq.heappush(pq, (ng + 1.3 * he, len(nodes) - 1, ng))
        return None

    def _shorten(self, pts: list) -> list:
        """Van een stand zo ver mogelijk vooruit met één Dubins-pad dat past en korter is: haalt het slingeren eruit."""
        out = [pts[0]]
        acc = [0.0]
        for p, q in zip(pts, pts[1:]):
            acc.append(acc[-1] + math.hypot(q[0] - p[0], q[1] - p[1]))
        i, last = 0, len(pts) - 1
        while i < last:
            jump = None
            span = last - i
            while span > 4:
                j = i + span
                shot = self._shot(pts[i], pts[j], acc[j] - acc[i] + 0.01)
                if shot is not None:
                    jump = (j, shot)
                    break
                span = int(span * 0.7)
            if jump is None:
                i += 1
                out.append(pts[i])
            else:
                i, shot = jump
                out.extend(shot[1:])
        return out
