"""Reeds-Shepp-paden: kortste paden tussen twee standen (x, y, koers) voor een voertuig met een minimale draaicirkel
R dat ook ACHTERUIT mag (Dubins = alleen vooruit, zie dubins.py). Nodig voor 'hoek steken' en K-bochten: in een
hoek of punt van het veld insteken tot de rand, terugsteken en de volgende kant op.

De formules zijn die van Reeds & Shepp (1990), in de vorm van PythonRobotics: twaalf basiswoorden (CSC, CCC, CCCC,
CCSC, CSCC, CCSCC) plus hun spiegelingen in tijd en richting. Elke oplossing wordt na het uitrekenen nagelopen: komt
de bemonsterde baan niet op de doelstand uit, dan valt hij weg (zo kan een rekenfout in één woord nooit een verkeerd
pad opleveren).

Hoeken wiskundig: theta in radialen tegen de klok in vanaf de x-as. Lengtes in een pad hebben een teken: + = vooruit,
- = achteruit.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

PI = math.pi
TAU = 2.0 * PI


def _m2pi(x: float) -> float:
    """Naar (-pi, pi]."""
    v = math.fmod(x, TAU)
    if v <= -PI:
        v += TAU
    elif v > PI:
        v -= TAU
    return v


def _polar(x: float, y: float):
    return math.hypot(x, y), math.atan2(y, x)


# ------------------------------------------------------------------------------------- basiswoorden (eenheid R)
def _LSL(x, y, phi):
    u, t = _polar(x - math.sin(phi), y - 1.0 + math.cos(phi))
    if 0.0 <= t <= PI:
        v = _m2pi(phi - t)
        if 0.0 <= v <= PI:
            return [t, u, v], "LSL"
    return None


def _LSR(x, y, phi):
    u1, t1 = _polar(x + math.sin(phi), y - 1.0 - math.cos(phi))
    u1 = u1 * u1
    if u1 >= 4.0:
        u = math.sqrt(u1 - 4.0)
        theta = math.atan2(2.0, u)
        t = _m2pi(t1 + theta)
        v = _m2pi(t - phi)
        if t >= 0.0 and v >= 0.0:
            return [t, u, v], "LSR"
    return None


def _LxRxL(x, y, phi):
    u1, theta = _polar(x - math.sin(phi), y - 1.0 + math.cos(phi))
    if u1 <= 4.0:
        a = math.acos(0.25 * u1)
        t = _m2pi(a + theta + PI / 2.0)
        u = _m2pi(PI - 2.0 * a)
        v = _m2pi(phi - t - u)
        return [t, -u, v], "LRL"
    return None


def _LxRL(x, y, phi):
    u1, theta = _polar(x - math.sin(phi), y - 1.0 + math.cos(phi))
    if u1 <= 4.0:
        a = math.acos(0.25 * u1)
        t = _m2pi(a + theta + PI / 2.0)
        u = _m2pi(PI - 2.0 * a)
        v = _m2pi(-phi + t + u)
        return [t, -u, -v], "LRL"
    return None


def _LRxL(x, y, phi):
    u1, theta = _polar(x - math.sin(phi), y - 1.0 + math.cos(phi))
    if 1e-9 < u1 <= 4.0:
        u = math.acos(max(-1.0, min(1.0, 1.0 - u1 * u1 * 0.125)))
        s = 2.0 * math.sin(u) / u1
        if abs(s) > 1.0:
            return None
        a = math.asin(s)
        t = _m2pi(-a + theta + PI / 2.0)
        v = _m2pi(t - u - phi)
        return [t, u, -v], "LRL"
    return None


def _LRxLR(x, y, phi):
    u1, theta = _polar(x + math.sin(phi), y - 1.0 - math.cos(phi))
    if u1 <= 2.0:
        a = math.acos((u1 + 2.0) * 0.25)
        t = _m2pi(theta + a + PI / 2.0)
        u = _m2pi(a)
        v = _m2pi(phi - t + 2.0 * u)
        if t >= 0.0 and u >= 0.0 and v >= 0.0:
            return [t, u, -u, -v], "LRLR"
    return None


def _LxRLxR(x, y, phi):
    u1, theta = _polar(x + math.sin(phi), y - 1.0 - math.cos(phi))
    u2 = (20.0 - u1 * u1) / 16.0
    if 0.0 <= u2 <= 1.0 and u1 > 1e-9:
        u = math.acos(u2)
        s = 2.0 * math.sin(u) / u1
        if abs(s) > 1.0:
            return None
        a = math.asin(s)
        t = _m2pi(theta + a + PI / 2.0)
        v = _m2pi(t - phi)
        if t >= 0.0 and v >= 0.0:
            return [t, -u, -u, v], "LRLR"
    return None


def _LxR90SL(x, y, phi):
    u1, theta = _polar(x - math.sin(phi), y - 1.0 + math.cos(phi))
    if u1 >= 2.0:
        r = math.sqrt(u1 * u1 - 4.0)
        u = r - 2.0
        a = math.atan2(2.0, r)
        t = _m2pi(theta + a + PI / 2.0)
        v = _m2pi(t - phi + PI / 2.0)
        if t >= 0.0 and v >= 0.0:
            return [t, -PI / 2.0, -u, -v], "LRSL"
    return None


def _LSR90xL(x, y, phi):
    u1, theta = _polar(x - math.sin(phi), y - 1.0 + math.cos(phi))
    if u1 >= 2.0:
        r = math.sqrt(u1 * u1 - 4.0)
        u = r - 2.0
        a = math.atan2(r, 2.0)
        t = _m2pi(theta - a + PI / 2.0)
        v = _m2pi(t - phi - PI / 2.0)
        if t >= 0.0 and v >= 0.0:
            return [t, u, PI / 2.0, -v], "LSRL"
    return None


def _LxR90SR(x, y, phi):
    u1, theta = _polar(x + math.sin(phi), y - 1.0 - math.cos(phi))
    if u1 >= 2.0:
        t = _m2pi(theta + PI / 2.0)
        u = u1 - 2.0
        v = _m2pi(phi - t - PI / 2.0)
        if t >= 0.0 and v >= 0.0:
            return [t, -PI / 2.0, -u, -v], "LRSR"
    return None


def _LSL90xR(x, y, phi):
    u1, theta = _polar(x + math.sin(phi), y - 1.0 - math.cos(phi))
    if u1 >= 2.0:
        t = _m2pi(theta)
        u = u1 - 2.0
        v = _m2pi(phi - t - PI / 2.0)
        if t >= 0.0 and v >= 0.0:
            return [t, u, PI / 2.0, -v], "LSLR"
    return None


def _LxR90SL90xR(x, y, phi):
    u1, theta = _polar(x + math.sin(phi), y - 1.0 - math.cos(phi))
    if u1 >= 4.0:
        r = math.sqrt(u1 * u1 - 4.0)
        u = r - 4.0
        a = math.atan2(2.0, r)
        t = _m2pi(theta + a + PI / 2.0)
        v = _m2pi(t - phi)
        if t >= 0.0 and v >= 0.0:
            return [t, -PI / 2.0, -u, -PI / 2.0, v], "LRSLR"
    return None


_WORDS = (_LSL, _LSR, _LxRxL, _LxRL, _LRxL, _LRxLR, _LxRLxR, _LxR90SL, _LSR90xL, _LxR90SR, _LSL90xR, _LxR90SL90xR)
_FLIP = str.maketrans("LR", "RL")


# ------------------------------------------------------------------------------------------------------ pad
@dataclass
class RSPath:
    word: str              # bv. "LRL"
    lengths: tuple         # per stuk, in meters, met teken (+ vooruit, - achteruit)
    start: tuple           # (x, y, theta)
    radius: float

    @property
    def length(self) -> float:
        return sum(abs(v) for v in self.lengths)

    @property
    def reverse_length(self) -> float:
        return sum(-v for v in self.lengths if v < 0)

    @property
    def cusps(self) -> int:
        """Aantal keer van rijrichting wisselen."""
        signs = [1 if v > 0 else -1 for v in self.lengths if abs(v) > 1e-6]
        return sum(1 for a, b in zip(signs, signs[1:]) if a != b)

    def pieces(self, step: float = 0.25) -> list[tuple[int, list[tuple[float, float, float]]]]:
        """Het pad in stukken met één rijrichting: [(richting +1/-1, [(x, y, theta), ...]), ...]. theta is de koers
        van de ROBOT (ook als hij achteruit rijdt)."""
        x, y, th = self.start
        r = self.radius
        out: list = []
        for kind, seg in zip(self.word, self.lengths):
            if abs(seg) <= 1e-6:
                continue
            d = 1 if seg > 0 else -1
            if not out or out[-1][0] != d:
                out.append((d, [(x, y, th)]))
            pts = out[-1][1]
            n = max(1, int(math.ceil(abs(seg) / step)))
            ds = seg / n
            for _ in range(n):
                if kind == "S":
                    x += ds * math.cos(th)
                    y += ds * math.sin(th)
                else:
                    k = 1.0 if kind == "L" else -1.0
                    dth = k * ds / r
                    x += r * k * (math.sin(th + dth) - math.sin(th))
                    y += r * k * (-math.cos(th + dth) + math.cos(th))
                    th += dth
                pts.append((x, y, th))
        return out

    def end(self):
        p = self.pieces(1.0)
        return p[-1][1][-1] if p else self.start


def rs_all(start, goal, radius: float, tol: float = 1e-3) -> list[RSPath]:
    """Alle Reeds-Shepp-paden van start naar goal (elk (x, y, theta)), kortste eerst. Alleen paden die echt op de
    doelstand uitkomen (binnen `tol` m en rad)."""
    x0, y0, th0 = start
    dx, dy = goal[0] - x0, goal[1] - y0
    c, s = math.cos(th0), math.sin(th0)
    x = (c * dx + s * dy) / radius
    y = (-s * dx + c * dy) / radius
    phi = _m2pi(goal[2] - th0)
    found = []
    for fn in _WORDS:
        for tx, ty, tphi, timeflip, reflect in ((x, y, phi, False, False), (-x, y, -phi, True, False),
                                                (x, -y, -phi, False, True), (-x, -y, phi, True, True)):
            res = fn(tx, ty, tphi)
            if res is None:
                continue
            lengths, word = res
            if timeflip:
                lengths = [-v for v in lengths]
            if reflect:
                word = word.translate(_FLIP)
            found.append((word, tuple(v * radius for v in lengths)))
    out = []
    seen = set()
    for word, lengths in found:
        key = (word, tuple(round(v, 4) for v in lengths))
        if key in seen:
            continue
        seen.add(key)
        p = RSPath(word, lengths, (x0, y0, th0), radius)
        ex, ey, eth = p.end()
        if math.hypot(ex - goal[0], ey - goal[1]) <= tol and abs(_m2pi(eth - goal[2])) <= tol:
            out.append(p)
    out.sort(key=lambda p: p.length)
    return out
