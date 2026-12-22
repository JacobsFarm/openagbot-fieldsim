"""Nieuwe boerderij uit aangetikte percelen (wizard "Nieuwe boerderij", api/setup_api.py).

Schrijft world.json met alleen de gekozen velden, het erf en het land. Daarna kan de wereldbouwer er wegen, water,
gebouwen en reliëf bij halen; de velden blijven dan staan ("velden": "gekozen", zie world/builder.py).
"""
from __future__ import annotations

import datetime
import math
import os
import re
import unicodedata
from collections import Counter

from openagbot_fieldsim.world.model import Field, Hole, Pose, World
from openagbot_fieldsim.world.sources.parcels import SOURCES, ring_area_m2

MAX_SPAN_M = 6000.0            # groter wordt te zwaar voor het 3D-beeld en de luchtfoto
AREA_MARGIN_M = 40.0


def slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")[:32].strip("_")
    return s if len(s) >= 2 else "boerderij"


def free_name(worlds_dir: str, label: str) -> str:
    base = slug(label)
    name, n = base, 1
    while os.path.exists(os.path.join(worlds_dir, name)):
        n += 1
        name = f"{base}_{n}"
    return name


def _ring(pts) -> list[tuple[float, float]]:
    ring = [(float(p[0]), float(p[1])) for p in pts]
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()
    if len(ring) < 3 or not all(49.0 <= la <= 54.0 and 2.0 <= lo <= 7.5 for la, lo in ring):
        raise ValueError("een veld heeft geen geldige grens in Nederland of België")
    return ring


def farm_world(name: str, label: str, parcels: list[dict], yard: tuple[float, float] | None = None) -> World:
    """World uit gekozen percelen: [{name, crop, source, year, polygon [[lat, lon]], holes}]. Bewaart nog niets."""
    if not parcels:
        raise ValueError("kies eerst minstens één veld")
    fields, seen = [], set()
    for n, p in enumerate(parcels, 1):
        fname = str(p.get("name") or "").strip()[:60] or f"Veld {n}"
        k, i = fname, 1
        while k.lower() in seen:                 # twee keer dezelfde naam is in de missielijst niet te onderscheiden
            i += 1
            k = f"{fname} ({i})"
        seen.add(k.lower())
        fields.append(Field(f"perceel_{n}", k, _ring(p["polygon"]), str(p.get("crop") or ""),
                            [Hole(_ring(h)) for h in p.get("holes") or []]))
    pts = [q for f in fields for q in f.polygon]
    if yard is not None:
        pts.append(_point(yard))
    la0, la1 = min(p[0] for p in pts), max(p[0] for p in pts)
    lo0, lo1 = min(p[1] for p in pts), max(p[1] for p in pts)
    lat, lon = (la0 + la1) / 2.0, (lo0 + lo1) / 2.0
    ky, kx = 111320.0, 111320.0 * math.cos(math.radians(lat))
    span = max((la1 - la0) * ky, (lo1 - lo0) * kx)
    if span > MAX_SPAN_M:
        raise ValueError(f"de velden liggen {span / 1000:.1f} km uit elkaar; één boerderij mag {MAX_SPAN_M / 1000:.0f} km "
                         "groot zijn. Maak van de verre velden een tweede boerderij.")
    dla, dlo = AREA_MARGIN_M / ky, AREA_MARGIN_M / kx
    a, b, c, d = la0 - dla, la1 + dla, lo0 - dlo, lo1 + dlo
    lands = Counter(p.get("source") for p in parcels if p.get("source") in SOURCES)
    land = lands.most_common(1)[0][0] if lands else "NL"
    today = datetime.date.today().isoformat()
    years = sorted({int(p["year"]) for p in parcels if str(p.get("year") or "").isdigit()})
    extra: dict = {"land": land, "velden": "gekozen"}
    if yard is not None:
        extra["erf"] = [round(v, 9) for v in _point(yard)]
        pose = Pose(*_point(yard), 0.0)
    else:
        big = max(fields, key=lambda f: ring_area_m2([list(q) for q in f.polygon]))
        pose = _inside(big)
    return World(name=name, label=label.strip()[:80] or name, origin=(round(lat, 9), round(lon, 9), 0.0),
                 area=[(a, c), (a, d), (b, d), (b, c)], margin_m=50.0, terrain={"type": "flat"}, fields=fields,
                 start_pose=pose, extra=extra,
                 sources={"created": "openagbot_fieldsim wizard", "start_pose": "erf" if yard is not None else "auto",
                          "fields": {"source": " + ".join(SOURCES[s]["label"] for s in sorted(lands)) or "eigen",
                                     "year": years[-1] if years else None, "downloaded": today}})


def _point(p) -> tuple[float, float]:
    la, lo = float(p[0]), float(p[1])
    if not (49.0 <= la <= 54.0 and 2.0 <= lo <= 7.5):
        raise ValueError("het erf ligt niet in Nederland of België")
    return la, lo


def _inside(f: Field) -> Pose:
    from shapely.geometry import Polygon
    p = Polygon([(lo, la) for la, lo in f.polygon]).buffer(0).representative_point()
    return Pose(p.y, p.x, 0.0)
