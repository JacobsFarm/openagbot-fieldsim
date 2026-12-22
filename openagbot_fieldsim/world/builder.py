"""Wereldbouwer: een echte plek in Nederland als speelwereld (PLAN.md hoofdstuk 4).

Invoer: worlds/<naam>/world.json met alleen het gebied (veelhoek in lat/lon). Uitvoer: dezelfde world.json met
percelen (BRP), vlakken (BGT), gebouwen (BGT-footprint + hoogte uit 3D BAG) en een hoogteraster (AHN DTM) in
terrain.npz. Alles in de FreeCAD-stijl: vlakke kleuren per soort, simpele blokken met plat of zadeldak.

Coördinaten: BGT en BRP komen van PDOK in CRS84 (lon/lat, door PDOK correct uit RD omgerekend). AHN en 3D BAG zijn
in RD. Om RD exact naar de sim te krijgen halen we een paar BGT-objecten in beide stelsels op en passen een affiene
afbeelding RD -> lokaal ENU toe (over een paar km is die op de millimeter; de rest-afwijking wordt gelogd).

  python -m openagbot_fieldsim.world.builder eigen_bedrijf
  python -m openagbot_fieldsim.world.builder eigen_bedrijf --boundaries   (alleen Kadaster + BGT-scheidingen erbij)
"""
from __future__ import annotations

import datetime
import json
import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import numpy as np

from openagbot_fieldsim.world.geometry import ccw, point_in_polygon, polygon_area
from openagbot_fieldsim.world.model import Building, Fence, Field, Roof, Surface, Tree, World, load_world
from openagbot_fieldsim.world.sources import ahn
from openagbot_fieldsim.world.sources.http import fetch, fetch_features, fetch_features_bbox, fetch_json, split_bbox
from openagbot_fieldsim.world.terrain import Terrain, grid_in_polygon

BGT = "https://api.pdok.nl/lv/bgt/ogc/v1/collections/{c}/items?bbox={bbox}&limit=1000&f=json"
BRP = "https://api.pdok.nl/rvo/gewaspercelen/ogc/v1/collections/brpgewas/items?bbox={bbox}&limit=1000&f=json"
BRK = "https://api.pdok.nl/kadaster/brk-kadastrale-kaart/ogc/v1/collections/perceel/items?bbox={bbox}&limit=1000&f=json"
BAG3D = "https://api.3dbag.nl/collections/pand/items?bbox={bbox}&limit=100"
RD = "&crs=http://www.opengis.net/def/crs/EPSG/0/28992"

# BGT-klasse -> soort oppervlak in de sim (kleur in ui/src/theme.js, grip in world/model.py)
BGT_KIND = {
    ("wegdeel", "rijbaan lokale weg"): "road", ("wegdeel", "rijbaan regionale weg"): "road",
    ("wegdeel", "rijbaan autoweg"): "road", ("wegdeel", "rijbaan autosnelweg"): "road",
    ("wegdeel", "inrit"): "paved", ("wegdeel", "fietspad"): "paved", ("wegdeel", "voetpad"): "paved",
    ("wegdeel", "parkeervlak"): "paved", ("wegdeel", "erf"): "yard",
    ("onbegroeidterreindeel", "erf"): "yard", ("onbegroeidterreindeel", "onverhard"): "track",
    ("onbegroeidterreindeel", "half verhard"): "track", ("onbegroeidterreindeel", "open verharding"): "paved",
    ("onbegroeidterreindeel", "gesloten verharding"): "paved",
    ("ondersteunendwegdeel", "*"): "verge",
    ("begroeidterreindeel", "rietland"): "verge", ("begroeidterreindeel", "moeras"): "verge",
    ("begroeidterreindeel", "houtwal"): "verge", ("begroeidterreindeel", "groenvoorziening"): "verge",
    ("waterdeel", "*"): "water",
}
# Percelen uit de wizard (world/new_farm.py): world.json heeft "velden": "gekozen" en houdt die velden; zonder die
# sleutel komen alle BRP-percelen in het gebied erin.
SURFACE_ORDER = ["verge", "track", "yard", "paved", "road", "water"]   # later getekend = bovenop
FIELD_CATEGORIES = ("Bouwland", "Grasland")
WATER_DEPTH_M = 0.8          # sloot onder het maaiveld langs de rand
WATER_LEVEL_M = 0.35         # waterpeil onder het maaiveld langs de rand


class Builder:
    SOURCES = {"terrain": "AHN DTM (PDOK WCS)", "surfaces": "BGT (PDOK OGC API)",
               "buildings": "BGT pand + 3D BAG (api.3dbag.nl)"}

    def __init__(self, folder: str, progress: Callable[[str], None] | None = None):
        self.folder = folder
        self.world = load_world(folder, overlay=False)     # alleen de brondata
        self.cache = os.path.join(folder, "cache")
        self.log = progress or (lambda msg: print(msg, flush=True))
        f = self.world.frame
        x0, y0, x1, y1 = _bbox(self.world.area_xy)
        m = self.world.margin_m
        self.xy_bbox = (x0 - m, y0 - m, x1 + m, y1 + m)
        corners = [f.to_latlon(x, y) for x, y in ((x0 - m, y0 - m), (x1 + m, y0 - m), (x1 + m, y1 + m), (x0 - m, y1 + m))]
        lats, lons = [c[0] for c in corners], [c[1] for c in corners]
        self.ll_bbox = f"{min(lons):.6f},{min(lats):.6f},{max(lons):.6f},{max(lats):.6f}"
        self.rd_to_xy = None

    # ------------------------------------------------------------------ hulp
    def _bgt(self, coll: str) -> list[dict]:
        return fetch_features_bbox(BGT.replace("{c}", coll), self.ll_bbox, self.cache)

    def _xy(self, lonlat_ring):
        f = self.world.frame
        return [f.to_xy(lat, lon) for lon, lat, *_ in lonlat_ring]

    def _ll(self, xy):
        return [self.world.frame.to_latlon(x, y) for x, y in xy]

    def _in_area(self, xy) -> bool:
        x0, y0, x1, y1 = self.xy_bbox
        return any(x0 <= x <= x1 and y0 <= y <= y1 for x, y in xy)

    # ------------------------------------------------------------------ RD -> ENU
    def fit_rd(self):
        """Affiene afbeelding RD -> lokaal xy uit dezelfde BGT-objecten in beide stelsels."""
        def both(coll, boxes, n):
            urls = [BGT.format(c=coll, bbox=b) + crs for crs in ("", RD) for b in boxes]
            with ThreadPoolExecutor(max_workers=4) as pool:
                parts = list(pool.map(lambda u: fetch_features(u, self.cache)[:n], urls))
            half = len(boxes)
            return sum(parts[:half], []), sum(parts[half:], [])

        boxes = split_bbox(self.ll_bbox)
        n = 60
        if len(boxes) > 1:                       # groot gebied: uit het midden en de hoeken, dan klopt de afbeelding overal
            boxes, n = self._sample_boxes(), 25
        ll, rd = both("pand", boxes, n)
        if len(ll) < 3 * len(boxes):
            more = both("waterdeel", boxes, n)
            ll, rd = (ll + more[0], rd + more[1]) if len(boxes) > 1 else more
        # Sleutel = object + registratietijd: de BGT geeft ook oudere versies van hetzelfde object terug
        def key(g):
            p = g["properties"]
            return p.get("lokaal_id"), p.get("tijdstip_registratie")

        by_id = {key(g): g for g in rd}
        src, dst = [], []
        for g in ll:
            other = by_id.get(key(g))
            if other is None:
                continue
            for a, b in zip(_rings(g["geometry"]), _rings(other["geometry"])):
                for p, q in zip(a, b):
                    src.append(q[:2])
                    dst.append(self.world.frame.to_xy(p[1], p[0]))
        if len(src) < 6:
            raise RuntimeError("te weinig BGT-objecten om RD aan de wereld te koppelen")
        A = np.array([[x, y, 1.0] for x, y in src])
        B = np.array(dst)
        keep = np.ones(len(A), dtype=bool)
        for _ in range(4):               # robuust: punten die niet passen (andere versie, volgorde) eruit
            coef, *_ = np.linalg.lstsq(A[keep], B[keep], rcond=None)
            resid = np.sqrt(((A @ coef - B) ** 2).sum(axis=1))
            keep = resid < max(0.05, 3.0 * float(np.median(resid[keep])))
        resid = resid[keep]
        src = [p for p, k in zip(src, keep) if k]
        self._set_rd(coef)
        self.log(f"RD gekoppeld met {len(src)} punten, rest-afwijking max {resid.max() * 1000:.1f} mm")
        return float(resid.max())

    def _sample_boxes(self, half_m: float = 300.0) -> list[str]:
        """Vijf kleine kaders: het midden en vlak bij elke hoek van het gebied."""
        x0, y0, x1, y1 = self.xy_bbox
        spots = [((x0 + x1) / 2, (y0 + y1) / 2)] + [(x, y) for x in (x0 + half_m, x1 - half_m)
                                                    for y in (y0 + half_m, y1 - half_m)]
        out = []
        for x, y in spots:
            (la0, lo0), (la1, lo1) = (self.world.frame.to_latlon(x + d, y + d) for d in (-half_m, half_m))
            out.append(f"{lo0:.6f},{la0:.6f},{lo1:.6f},{la1:.6f}")
        return out

    def _sample_boxes(self, half_m: float = 300.0) -> list[str]:
        """Vijf kleine kaders: het midden en vlak bij elke hoek van het gebied."""
        x0, y0, x1, y1 = self.xy_bbox
        spots = [((x0 + x1) / 2, (y0 + y1) / 2)] + [(x, y) for x in (x0 + half_m, x1 - half_m)
                                                    for y in (y0 + half_m, y1 - half_m)]
        out = []
        for x, y in spots:
            (la0, lo0), (la1, lo1) = (self.world.frame.to_latlon(x + d, y + d) for d in (-half_m, half_m))
            out.append(f"{lo0:.6f},{la0:.6f},{lo1:.6f},{la1:.6f}")
        return out

    def _set_rd(self, coef) -> None:
        self.rd_coef = coef
        self.rd_to_xy = lambda x, y: (coef[0, 0] * x + coef[1, 0] * y + coef[2, 0],
                                      coef[0, 1] * x + coef[1, 1] * y + coef[2, 1])
        inv = np.linalg.inv(np.array([[coef[0, 0], coef[1, 0]], [coef[0, 1], coef[1, 1]]]))
        self.xy_to_rd = lambda x, y: tuple(inv @ np.array([x - coef[2, 0], y - coef[2, 1]]))

    # ------------------------------------------------------------------ AHN
    def _fetch_dtm(self, bbox, cell: float):
        """(z, x links, y boven, celgrootte). Voor een groot gebied (cel van 2 m of meer) vragen we AHN op 2 m."""
        res = 2.0 if cell >= 2.0 else 0.5
        self.log(f"AHN DTM {res:g} m ophalen: {bbox[2] - bbox[0]:.0f} x {bbox[3] - bbox[1]:.0f} m")
        return ahn.fetch_dtm(bbox, fetch, os.path.join(self.cache, "ahn"), res, 500.0 if res < 1 else 2000.0)

    def terrain(self, cell: float = 1.0) -> Terrain:
        x0, y0, x1, y1 = self.xy_bbox
        rd = [self.xy_to_rd(x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        rx, ry = [p[0] for p in rd], [p[1] for p in rd]
        bbox = (min(rx) - 2, min(ry) - 2, max(rx) + 2, max(ry) + 2)
        z, xl, yt, c = self._fetch_dtm(bbox, cell)
        self.ahn_nodata = float(np.isnan(z).mean())
        z = ahn.fill_nodata(z)
        nx = int(math.ceil((x1 - x0) / cell)) + 1
        ny = int(math.ceil((y1 - y0) / cell)) + 1
        gx, gy = np.meshgrid(x0 + np.arange(nx) * cell, y0 + np.arange(ny) * cell)
        inv = np.linalg.inv(np.array([[self.rd_coef[0, 0], self.rd_coef[1, 0]], [self.rd_coef[0, 1], self.rd_coef[1, 1]]]))
        dx, dy = gx - self.rd_coef[2, 0], gy - self.rd_coef[2, 1]
        rx = inv[0, 0] * dx + inv[0, 1] * dy
        ry = inv[1, 0] * dx + inv[1, 1] * dy
        # bilineair in het RD-raster (rij 0 = noord)
        fc, fr = (rx - xl) / c - 0.5, (yt - ry) / c - 0.5
        c0 = np.clip(np.floor(fc).astype(int), 0, z.shape[1] - 2)
        r0 = np.clip(np.floor(fr).astype(int), 0, z.shape[0] - 2)
        tc, tr = np.clip(fc - c0, 0, 1), np.clip(fr - r0, 0, 1)
        a = z[r0, c0] + (z[r0, c0 + 1] - z[r0, c0]) * tc
        b = z[r0 + 1, c0] + (z[r0 + 1, c0 + 1] - z[r0 + 1, c0]) * tc
        out = a + (b - a) * tr
        self.log(f"reliëf: {nx} x {ny} cellen van {cell} m, hoogte {out.min():.2f} tot {out.max():.2f} m, "
                 f"{self.ahn_nodata * 100:.0f} % opgevuld (water, gebouwen)")
        return Terrain(x0, y0, cell, out)

    # ------------------------------------------------------------------ BGT
    def surfaces(self) -> list[Surface]:
        out: list[tuple[int, Surface]] = []
        for coll in ("begroeidterreindeel", "onbegroeidterreindeel", "ondersteunendwegdeel", "wegdeel", "waterdeel"):
            feats = self._bgt(coll)
            n = 0
            for g in feats:
                p = g["properties"]
                if p.get("eind_registratie") or p.get("relatieve_hoogteligging", 0) not in (0, None):
                    continue
                key = p.get("functie") if coll in ("wegdeel",) else p.get("fysiek_voorkomen")
                kind = BGT_KIND.get((coll, key)) or BGT_KIND.get((coll, "*"))
                if kind is None:
                    continue
                for ring in _outer_rings(g["geometry"]):
                    xy = self._xy(ring)
                    if len(xy) >= 3 and self._in_area(xy) and abs(polygon_area(xy)) > 2.0:
                        out.append((SURFACE_ORDER.index(kind), Surface(kind, self._ll(xy), key or coll)))
                        n += 1
            self.log(f"BGT {coll}: {n} vlakken")
        out.sort(key=lambda t: t[0])
        return [s for _, s in out]

    # ------------------------------------------------------------------ BRP
    def fields(self) -> list[Field]:
        feats = fetch_features_bbox(BRP, self.ll_bbox, self.cache)
        out = []
        for g in feats:
            p = g["properties"]
            if p.get("category") not in FIELD_CATEGORIES:
                continue
            for ring in _outer_rings(g["geometry"]):
                xy = self._xy(ring)
                if len(xy) < 3 or abs(polygon_area(xy)) < 500 or not self._center_in_area(xy):
                    continue
                n = len(out) + 1
                out.append(Field(f"perceel_{n}", f"{p.get('gewas', 'perceel')} {n}", self._ll(xy),
                                 p.get("gewas", "")))
        self.log(f"BRP: {len(out)} percelen (bouwland en grasland)")
        return out

    # ------------------------------------------------------------------ randen: Kadaster en BGT-scheidingen
    def _fields_from_kadaster(self, w: World) -> list[Field]:
        """Terugval zonder BRP: kadastrale percelen waarvan het midden in grasland of bouwland (BGT) ligt."""
        out = []
        for k in w.extra.get("kadaster", []):
            xy = self._xy([(lon, lat) for lat, lon in k["polygon"]])
            if abs(polygon_area(xy)) < 500 or not self._center_in_area(xy):
                continue
            cx, cy = sum(p[0] for p in xy) / len(xy), sum(p[1] for p in xy) / len(xy)
            if any(sf.kind in ("water", "road", "paved", "yard") and point_in_polygon(cx, cy, sf.xy)
                   for sf in w.surfaces if sf.xy):
                continue
            n = len(out) + 1
            out.append(Field(f"perceel_{n}", f"kadaster {k['id']}", [tuple(p) for p in k["polygon"]], ""))
        self.log(f"geen BRP-percelen: {len(out)} velden uit het Kadaster")
        return out

    def boundaries(self) -> dict:
        """Wat de missieplanner over de perceelranden wil weten, naast de BRP-percelen (RVO).

        - `kadaster`: kadastrale percelen (BRK, eigendomsgrens; loopt bij een sloot meestal tot het midden van het
          water, de BRP-grens ligt op de insteek). Alleen ter controle en als terugval zonder BRP.
        - `scheidingen`: BGT scheiding_lijn (hek, damwand, walbescherming, muur, ...) als lijn met soort.
        Hekken komen ook in `fences` (die tekent de sim).
        """
        kad = []
        for g in fetch_features_bbox(BRK, self.ll_bbox, self.cache):
            p = g["properties"]
            for ring in _outer_rings(g["geometry"]):
                xy = self._xy(ring)
                if len(xy) >= 3 and self._in_area(xy):
                    kad.append({"id": f"{p.get('kadastrale_gemeente_waarde', '')} {p.get('sectie', '')} "
                                      f"{p.get('perceelnummer', '')}".strip(),
                                "grootte_m2": p.get("kadastrale_grootte_waarde"),
                                "polygon": [[round(a, 9), round(b, 9)] for a, b in self._ll(xy)]})
        sch = []
        for g in self._bgt("scheiding_lijn"):
            p = g["properties"]
            if p.get("eind_registratie") or p.get("relatieve_hoogteligging", 0) not in (0, None):
                continue
            geom = g["geometry"]
            lines = [geom["coordinates"]] if geom["type"] == "LineString" else (
                geom["coordinates"] if geom["type"] == "MultiLineString" else [])
            for line in lines:
                xy = self._xy(line)
                if len(xy) >= 2 and self._in_area(xy):
                    sch.append({"type": p.get("type") or "scheiding",
                                "line": [[round(a, 9), round(b, 9)] for a, b in self._ll(xy)]})
        self.log(f"Kadaster: {len(kad)} percelen, BGT scheidingen: {len(sch)}")
        return {"kadaster": kad, "scheidingen": sch}

    def apply_boundaries(self, w: World, b: dict | None = None) -> None:
        b = b or self.boundaries()
        w.extra["kadaster"] = b["kadaster"]
        w.extra["scheidingen"] = b["scheidingen"]
        w.fences = []                    # een echte wereld: hekken komen alleen uit de BGT
        for s in b["scheidingen"]:
            if s["type"] == "hek":
                w.fences.append(Fence([tuple(p) for p in s["line"]], 1.2, 3.0))
        today = datetime.date.today().isoformat()
        w.sources["kadaster"] = {"source": "BRK kadastrale kaart, perceel (PDOK OGC API)", "downloaded": today}
        w.sources["scheidingen"] = {"source": "BGT scheiding_lijn (PDOK OGC API)", "downloaded": today}

    def _center_in_area(self, xy) -> bool:
        cx = sum(p[0] for p in xy) / len(xy)
        cy = sum(p[1] for p in xy) / len(xy)
        return point_in_polygon(cx, cy, self.world.area_xy)

    # ------------------------------------------------------------------ gebouwen
    def buildings(self) -> list[Building]:
        feats = self._bgt("pand")
        heights = self._bag3d_heights()
        out = []
        for g in feats:
            p = g["properties"]
            if p.get("eind_registratie"):
                continue
            rings = _outer_rings(g["geometry"])
            if not rings:
                continue
            xy = max((self._xy(r) for r in rings), key=lambda r: abs(polygon_area(r)))
            if not self._in_area(xy) or abs(polygon_area(xy)) < 4.0:
                continue
            h = heights.get(str(p.get("bag_pnd") or "").zfill(16))
            out.append(self._building(len(out) + 1, xy, h))
        self.log(f"gebouwen: {len(out)} ({len(heights)} hoogtes uit 3D BAG in dit gebied)")
        return out

    def _bag3d_heights(self) -> dict:
        x0, y0, x1, y1 = self.xy_bbox
        rd = [self.xy_to_rd(x, y) for x, y in ((x0, y0), (x1, y1), (x1, y0), (x0, y1))]
        a0, b0, a1, b1 = min(p[0] for p in rd), min(p[1] for p in rd), max(p[0] for p in rd), max(p[1] for p in rd)
        nx, ny = (1, 1) if max(a1 - a0, b1 - b0) <= 2600 else (math.ceil((a1 - a0) / 1300), math.ceil((b1 - b0) / 1300))
        boxes = [f"{a0 + (a1 - a0) * i / nx:.0f},{b0 + (b1 - b0) * j / ny:.0f},"
                 f"{a0 + (a1 - a0) * (i + 1) / nx:.0f},{b0 + (b1 - b0) * (j + 1) / ny:.0f}"
                 for j in range(ny) for i in range(nx)]
        out: dict = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            for part in pool.map(self._bag3d_page, boxes):
                out.update(part)
        return out

    def _bag3d_page(self, bbox: str) -> dict:
        out = {}
        url = BAG3D.format(bbox=bbox)
        try:
            for _ in range(40):
                page = fetch_json(url, os.path.join(self.cache, "3dbag"))
                for feat in page.get("features", []):
                    for oid, obj in feat.get("CityObjects", {}).items():
                        a = obj.get("attributes", {})
                        if "b3_h_maaiveld" in a and oid.startswith("NL.IMBAG.Pand."):
                            out[oid.rsplit(".", 1)[-1]] = a
                nxt = [link["href"] for link in page.get("links", []) if link.get("rel") == "next"]
                if not nxt:
                    break
                url = nxt[0]
        except RuntimeError as e:
            self.log(f"3D BAG niet bereikbaar ({e}); gebouwen krijgen een standaardhoogte")
        return out

    def _building(self, n, xy, a) -> Building:
        ground = a.get("b3_h_maaiveld") if a else None
        top_min = (a.get("b3_h_dak_min") or a.get("b3_h_dak_50p")) if a else None
        top_max = (a.get("b3_h_dak_max") or a.get("b3_h_dak_70p") or top_min) if a else None
        if ground is not None and top_min is not None:
            slanted = a.get("b3_dak_type") in ("slanted", "multiple horizontal")
        else:
            # Geen hoogte in 3D BAG (nieuw, of te klein): 4 m plat, zoals een schuur
            ground, top_min, top_max, slanted = 0.0, 4.0, 4.0, False
        eaves = max(2.0, float(top_min) - float(ground))
        ridge = max(eaves, float(top_max) - float(ground))
        rect, fill = _min_area_rect(xy)
        kind = "house" if abs(polygon_area(xy)) < 220 else "barn"
        if slanted and ridge - eaves > 1.0 and fill > 0.88:
            # Zadeldak op de omhullende rechthoek: lekker simpel en herkenbaar
            return Building(f"pand_{n}", f"pand {n}", kind, self._ll(rect), round(eaves, 2),
                            Roof("gable", round(ridge, 2), "long"))
        h = (eaves + ridge) / 2.0 if slanted else ridge
        return Building(f"pand_{n}", f"pand {n}", kind, self._ll(_simplify(xy, 0.3)), round(h, 2), Roof("flat"))

    # ------------------------------------------------------------------ alles
    def build(self, cell: float | None = None) -> World:
        w = self.world
        cell = cell or grid_cell(self.xy_bbox)
        self.fit_rd()
        chosen = w.extra.get("velden") == "gekozen"       # in de wizard aangetikt: niet vervangen, geen buren erbij
        # Vooral wachten op de kaartdiensten: naast elkaar ophalen scheelt meer dan de helft van de tijd
        with ThreadPoolExecutor(max_workers=5) as pool:
            jobs = [pool.submit(fn) for fn in (lambda: self.terrain(cell), self.surfaces, self.buildings, self.boundaries,
                                               lambda: w.fields if chosen else self.fields())]
            terrain, surfaces, buildings, bounds, fields = [j.result() for j in jobs]
        terrain = self._carve_water(terrain, surfaces)
        terrain.save(os.path.join(self.folder, "terrain.npz"))
        today = datetime.date.today().isoformat()
        w.terrain = {"type": "grid", "file": "terrain.npz", "cell_m": cell, "source": self.SOURCES["terrain"]}
        w.surfaces, w.fields, w.buildings = surfaces, fields, buildings
        w.trees = []
        w.fences = []
        w.ditches = self.ditches()
        self.apply_boundaries(w, bounds)
        if not fields and not chosen:
            fields = self._fields_from_kadaster(w)
            w.fields = fields
        w.sources.update({k: {"source": v, "downloaded": today} for k, v in self.SOURCES.items()})
        if not chosen:
            w.sources["fields"] = {"source": "BRP gewaspercelen (PDOK OGC API)", "downloaded": today}
        if w.extra.get("erf"):
            w.start_pose = self._yard_pose(w)
        elif w.start_pose is None or w.sources.get("start_pose") == "auto":
            pose = self._start_pose(w, terrain)
            if pose is not None:
                w.start_pose = pose
                w.sources["start_pose"] = "auto"
        w.save(self.folder)
        self.log(f"klaar: {len(fields)} percelen, {len(surfaces)} vlakken, {len(buildings)} gebouwen")
        return w

    def ditches(self) -> list:
        return []                                # Nederland: sloten zitten als watervlak in de BGT

    def _yard_pose(self, w: World):
        """Startplek waar de boer zijn erf aantikte; staat daar een gebouw of water, dan de dichtstbijzijnde vrije plek."""
        from shapely.geometry import LineString, Point, Polygon
        from shapely.ops import unary_union
        from openagbot_fieldsim.world.geometry import longest_edge
        from openagbot_fieldsim.world.model import Pose
        w.__post_init__()
        x0, y0 = w.frame.to_xy(*w.extra["erf"])
        here = Point(x0, y0)
        near = [Polygon(b.xy) for b in w.buildings if len(b.xy) >= 3]
        near += [Polygon(s.xy) for s in w.surfaces if s.kind in ("water", "road") and len(s.xy) >= 3]
        near += [LineString(d.xy).buffer(d.width_m / 2) for d in w.ditches if len(d.xy) >= 2]
        blocked = unary_union([g.buffer(3.0) for g in near if g.distance(here) < 80.0])
        spot = (x0, y0)
        for i in range(1500):                    # spiraal naar buiten, tot ca. 60 m
            r, a = 1.55 * math.sqrt(i), i * 2.399963
            p = (x0 + r * math.cos(a), y0 + r * math.sin(a))
            if not blocked.intersects(Point(p)):
                spot = p
                break
        heading = 0.0                            # evenwijdig aan het dichtstbijzijnde gebouw
        if w.buildings:
            b = min(w.buildings, key=lambda b: math.dist(b.xy[0], spot))
            i, _ = longest_edge(b.xy)
            (ax, ay), (bx, by) = b.xy[i], b.xy[(i + 1) % len(b.xy)]
            heading = round(math.degrees(math.atan2(bx - ax, by - ay)) % 360.0, 1)
        return Pose(*w.frame.to_latlon(*spot), heading)

    def _start_pose(self, w: World, terrain: Terrain):
        """Startplek op het grootste erf: het punt dat het verst van de rand ligt, op vlak terrein, niet bij water."""
        from openagbot_fieldsim.world.geometry import distance_to_segment
        from openagbot_fieldsim.world.model import Pose
        w.__post_init__()                     # xy van de nieuwe objecten
        # Het gebied is rond het eigen bedrijf gekozen: begin bij het erf dat het dichtst bij het midden ligt
        ax_, ay_ = sum(p[0] for p in w.area_xy) / len(w.area_xy), sum(p[1] for p in w.area_xy) / len(w.area_xy)

        def dist(sf):
            return math.hypot(sum(p[0] for p in sf.xy) / len(sf.xy) - ax_, sum(p[1] for p in sf.xy) / len(sf.xy) - ay_)

        yards = sorted((sf for sf in w.surfaces if sf.kind == "yard" and abs(polygon_area(sf.xy)) > 300), key=dist)
        for yard in yards[:8]:
            xy = yard.xy
            x0, y0, x1, y1 = _bbox(xy)
            best = None
            xs, ys = np.arange(x0, x1, 2.0), np.arange(y0, y1, 2.0)
            # een BGT-vlak loopt soms ver buiten het opgehaalde gebied door: daar is geen reliëf, dus ook geen startplek
            xs = xs[(xs >= terrain.x0) & (xs <= terrain.x0 + (terrain.nx - 1) * terrain.cell)]
            ys = ys[(ys >= terrain.y0) & (ys <= terrain.y0 + (terrain.ny - 1) * terrain.cell)]
            if not len(xs) or not len(ys):
                continue
            for i, j in np.argwhere(grid_in_polygon(xs, ys, xy).T):
                gx, gy = xs[i], ys[j]
                if w.surface_at(gx, gy) != "yard":
                    continue
                d = min(distance_to_segment(gx, gy, a, b) for a, b in zip(xy, xy[1:] + xy[:1]))
                slope = (abs(terrain.height(gx + 1.5, gy) - terrain.height(gx - 1.5, gy))
                         + abs(terrain.height(gx, gy + 1.5) - terrain.height(gx, gy - 1.5)))
                if d > 2.5 and slope < 0.15 and (best is None or d > best[0]):
                    best = (d, gx, gy)
            if best:
                i, _ = __import__("openagbot_fieldsim.world.geometry", fromlist=["longest_edge"]).longest_edge(xy)
                (ax, ay), (bx, by) = xy[i], xy[(i + 1) % len(xy)]
                lat, lon = w.frame.to_latlon(best[1], best[2])
                return Pose(lat, lon, round(math.degrees(math.atan2(bx - ax, by - ay)) % 360.0, 1))
        return None

    def _carve_water(self, terrain: Terrain, surfaces) -> Terrain:
        """Water ligt in AHN als 'geen data'; graaf het uit tot onder het maaiveld langs de rand."""
        z = terrain.z.astype(np.float64)
        nx, ny, c = terrain.nx, terrain.ny, terrain.cell
        for s in surfaces:
            if s.kind != "water":
                continue
            xy = ccw([self.world.frame.to_xy(*p) for p in s.polygon])
            xs, ys = [p[0] for p in xy], [p[1] for p in xy]
            # alleen het stukje raster rond dit vlak (een groot gebied heeft duizenden watervlakken)
            i0, i1 = max(0, int((min(xs) - terrain.x0) // c)), min(nx, int((max(xs) - terrain.x0) // c) + 2)
            j0, j1 = max(0, int((min(ys) - terrain.y0) // c)), min(ny, int((max(ys) - terrain.y0) // c) + 2)
            if i0 >= i1 or j0 >= j1:
                continue
            inside = grid_in_polygon(terrain.x0 + np.arange(i0, i1) * c, terrain.y0 + np.arange(j0, j1) * c, xy)
            rim = np.array([terrain.height(x, y) for x, y in xy])
            edge = float(np.median(rim)) if len(rim) else 0.0
            zs = z[j0:j1, i0:i1]                    # een venster op z: hier schrijven is in z schrijven
            zs[inside] = np.minimum(zs[inside], edge - WATER_DEPTH_M)
            s.level_m = round(edge - WATER_LEVEL_M, 3)
        return Terrain(terrain.x0, terrain.y0, c, z)


def grid_cell(xy_bbox) -> float:
    """Celgrootte van het reliëf: 1 m, en grover zodra het gebied te groot wordt voor een soepele simulatie."""
    x0, y0, x1, y1 = xy_bbox
    km2 = (x1 - x0) * (y1 - y0) / 1e6
    return 1.0 if km2 <= 5.0 else 2.0 if km2 <= 24.0 else 3.0


def make_builder(folder: str, progress: Callable[[str], None] | None = None) -> Builder:
    """De bouwer die bij de plek past: world.json zegt het land (de wizard zet het), standaard Nederland."""
    with open(os.path.join(folder, "world.json"), encoding="utf-8") as fh:
        land = json.load(fh).get("land")
    if land in ("VL", "WA"):
        from openagbot_fieldsim.world.builder_be import FlandersBuilder, WalloniaBuilder
        return (FlandersBuilder if land == "VL" else WalloniaBuilder)(folder, progress)
    return Builder(folder, progress)


# ---------------------------------------------------------------------- geometrie
def _bbox(xy):
    xs, ys = [p[0] for p in xy], [p[1] for p in xy]
    return min(xs), min(ys), max(xs), max(ys)


def _rings(geom):
    t, c = geom["type"], geom["coordinates"]
    if t == "Polygon":
        return list(c)
    if t == "MultiPolygon":
        return [r for poly in c for r in poly]
    return []


def _outer_rings(geom):
    t, c = geom["type"], geom["coordinates"]
    if t == "Polygon":
        return [c[0]] if c else []
    if t == "MultiPolygon":
        return [poly[0] for poly in c if poly]
    return []


def _simplify(xy, tol):
    """Douglas-Peucker; houdt gebouwen simpel."""
    if len(xy) <= 4:
        return xy
    pts = list(xy)
    if pts[0] == pts[-1]:
        pts = pts[:-1]

    def dp(seq):
        if len(seq) < 3:
            return seq
        (ax, ay), (bx, by) = seq[0], seq[-1]
        dx, dy = bx - ax, by - ay
        ll = math.hypot(dx, dy) or 1e-9
        dists = [abs(dy * (x - ax) - dx * (y - ay)) / ll for x, y in seq[1:-1]]
        i = max(range(len(dists)), key=dists.__getitem__)
        if dists[i] > tol:
            return dp(seq[:i + 2])[:-1] + dp(seq[i + 1:])
        return [seq[0], seq[-1]]

    half = len(pts) // 2
    out = dp(pts[:half + 1])[:-1] + dp(pts[half:] + [pts[0]])[:-1]
    return out if len(out) >= 3 else pts


def _hull(points):
    pts = sorted(set(points))
    if len(pts) < 3:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _min_area_rect(xy):
    """Kleinste omhullende rechthoek en hoe goed de footprint hem vult (1 = precies een rechthoek)."""
    hull = _hull([(round(x, 3), round(y, 3)) for x, y in xy])
    best = None
    for i in range(len(hull)):
        (ax, ay), (bx, by) = hull[i], hull[(i + 1) % len(hull)]
        a = math.atan2(by - ay, bx - ax)
        c, s = math.cos(a), math.sin(a)
        us = [x * c + y * s for x, y in hull]
        vs = [-x * s + y * c for x, y in hull]
        area = (max(us) - min(us)) * (max(vs) - min(vs))
        if best is None or area < best[0]:
            best = (area, a, min(us), max(us), min(vs), max(vs))
    area, a, u0, u1, v0, v1 = best
    c, s = math.cos(a), math.sin(a)
    rect = [(u * c - v * s, u * s + v * c) for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
    return rect, abs(polygon_area(xy)) / area if area > 0 else 0.0


def main(argv=None):
    from openagbot_fieldsim.settings import load_settings
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(__doc__)
        return
    folder = args[0] if os.path.isdir(args[0]) else os.path.join(load_settings().worlds_dir, args[0])
    b = make_builder(folder)
    if "--boundaries" in args:          # alleen Kadaster + BGT-scheidingen toevoegen aan een gebouwde wereld
        b.apply_boundaries(b.world)
        b.world.save(folder)
        return
    b.build()


if __name__ == "__main__":
    main()
