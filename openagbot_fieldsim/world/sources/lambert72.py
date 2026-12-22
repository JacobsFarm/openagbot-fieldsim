"""Belgisch Lambert 72 (EPSG:31370) -> ETRS89 lat/lon. Nodig voor de Vlaamse hoogtekaart, die alleen in Lambert 72 is.

Kegelprojectie op de internationale ellipsoïde (Hayford) plus de officiële verschuiving in zeven parameters (NGI).
Gecontroleerd met punten die de Vlaamse en Waalse overheid zelf in beide stelsels geven: verschil onder 1 cm
(tests/test_setup.py)."""
from __future__ import annotations

import math

A, F = 6378388.0, 1.0 / 297.0
E2 = F * (2.0 - F)
E = math.sqrt(E2)
X0, Y0 = 150000.013, 5400088.438
SHIFT = (-106.8686, 52.2978, -103.7239)
ROT = tuple(math.radians(v / 3600.0) for v in (0.3366, -0.457, 1.8422))
SCALE = 1.0 - 1.2747e-6


def _dms(d, m, s):
    return math.radians(d + m / 60.0 + s / 3600.0)


def _m(p):
    return math.cos(p) / math.sqrt(1.0 - E2 * math.sin(p) ** 2)


def _t(p):
    return math.tan(math.pi / 4 - p / 2) / ((1 - E * math.sin(p)) / (1 + E * math.sin(p))) ** (E / 2)


P1, P2, LON0 = _dms(51, 10, 0.00204), _dms(49, 50, 0.00204), _dms(4, 22, 2.952)
N = (math.log(_m(P1)) - math.log(_m(P2))) / (math.log(_t(P1)) - math.log(_t(P2)))
G = _m(P1) / (N * _t(P1) ** N)


def to_latlon(x: float, y: float) -> tuple[float, float]:
    from openagbot_fieldsim.geo import ecef_to_geodetic
    dx, dy = x - X0, Y0 - y
    lon = math.atan2(dx, dy) / N + LON0
    t = (math.hypot(dx, dy) / (A * G)) ** (1.0 / N)
    lat = math.pi / 2 - 2 * math.atan(t)
    for _ in range(8):
        lat = math.pi / 2 - 2 * math.atan(t * ((1 - E * math.sin(lat)) / (1 + E * math.sin(lat))) ** (E / 2))
    n = A / math.sqrt(1.0 - E2 * math.sin(lat) ** 2)
    u, v, w = n * math.cos(lat) * math.cos(lon), n * math.cos(lat) * math.sin(lon), n * (1 - E2) * math.sin(lat)
    rx, ry, rz = ROT
    la, lo, _ = ecef_to_geodetic(SHIFT[0] + SCALE * (u - rz * v + ry * w), SHIFT[1] + SCALE * (rz * u + v - rx * w),
                                 SHIFT[2] + SCALE * (-ry * u + rx * v + w))
    return la, lo


def from_latlon(lat: float, lon: float) -> tuple[float, float]:
    """Omgekeerd, door to_latlon op te lossen (Newton met een vaste schaal; na een paar stappen onder 1 mm)."""
    ky, kx = 111200.0, 111320.0 * math.cos(math.radians(lat))
    x, y = 150000.0 + (lon - 4.3675) * kx, 165000.0 + (lat - 50.8) * ky
    for _ in range(12):
        la, lo = to_latlon(x, y)
        x, y = x + (lon - lo) * kx, y + (lat - la) * ky
    return x, y
