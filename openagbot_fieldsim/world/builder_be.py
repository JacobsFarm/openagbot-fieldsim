"""Wereldbouwer voor België: zelfde uitvoer als builder.Builder, andere kaarten.

  Vlaanderen  GRB (wegen, water, grachten, gebouwen) en het Digitaal Hoogtemodel Vlaanderen II (1 m)
  Wallonië    PICC (wegen, water, waterlopen, gebouwen); het reliëf is daar niet als hoogtes op te vragen, dus vlak

De velden komen uit de wizard (sources/parcels.py). Gebouwhoogtes geven deze kaarten niet: standaard 4 m plat.
"""
from __future__ import annotations

import io
import os

import numpy as np

from openagbot_fieldsim.world.builder import SURFACE_ORDER, Builder, _outer_rings
from openagbot_fieldsim.world.geometry import polygon_area
from openagbot_fieldsim.world.model import Building, Ditch, Field, Surface
from openagbot_fieldsim.world.sources import lambert72
from openagbot_fieldsim.world.sources.http import fetch, fetch_features_bbox
from openagbot_fieldsim.world.sources.parcels import SPW, arcgis_features
from openagbot_fieldsim.world.terrain import Terrain

GRB = "https://geo.api.vlaanderen.be/GRB/ogc/features/v1/collections/{c}/items?bbox={bbox}&limit=1000&f=application/geo%2Bjson"
DHMV = ("https://geo.api.vlaanderen.be/DHMV/wcs?service=WCS&request=GetCoverage&version=2.0.1"
        "&coverageId=DHMVII_DTM_1m&subset=x({x0},{x1})&subset=y({y0},{y1})&format=image/tiff")
PICC = SPW + "/TOPOGRAPHIE/PICC_VDIFF/MapServer/{layer}"


def _lines(geom) -> list:
    if not geom:
        return []
    if geom["type"] == "LineString":
        return [geom["coordinates"]]
    return geom["coordinates"] if geom["type"] == "MultiLineString" else []


def read_wcs_tiff(data: bytes) -> np.ndarray:
    """Hoogtes uit het WCS-antwoord (multipart: eerst GML, dan de GeoTIFF); NaN waar geen data is."""
    import tifffile
    start = min((i for i in (data.find(b"II*\x00"), data.find(b"MM\x00*")) if i >= 0), default=-1)
    if start < 0:
        raise RuntimeError("de hoogtekaart van Vlaanderen gaf geen beeld terug")
    with tifffile.TiffFile(io.BytesIO(data[start:])) as tif:
        z = tif.pages[0].asarray().astype(np.float32)
    return np.where((z < -500) | (z > 9000), np.nan, z)


class BelgianBuilder(Builder):
    """Gedeeld: vlakken, sloten en gebouwen uit een lijst (soort, objecten)."""

    SOURCES: dict[str, str] = {}
    surface_layers: list[tuple] = []           # (laag, soort oppervlak)
    ditch_layers: list[tuple] = []             # (laag, breedte in m)
    building_layer: object = None
    _roads = None
    _road_surfaces: list = []

    def _features(self, layer) -> list[dict]:
        raise NotImplementedError

    def fit_rd(self):
        """Affiene afbeelding Lambert 72 -> lokaal xy (de rol die RD in Nederland heeft)."""
        f = self.world.frame
        x0, y0, x1, y1 = self.xy_bbox
        corners = [lambert72.from_latlon(*f.to_latlon(x, y)) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        xs, ys = [c[0] for c in corners], [c[1] for c in corners]
        src = [(x, y) for x in np.linspace(min(xs), max(xs), 5) for y in np.linspace(min(ys), max(ys), 5)]
        A = np.array([[x, y, 1.0] for x, y in src])
        B = np.array([f.to_xy(*lambert72.to_latlon(x, y)) for x, y in src])
        coef, *_ = np.linalg.lstsq(A, B, rcond=None)
        resid = float(np.sqrt(((A @ coef - B) ** 2).sum(axis=1)).max())
        self._set_rd(coef)
        self.log(f"Lambert 72 gekoppeld, rest-afwijking max {resid * 1000:.1f} mm")
        return resid

    def surfaces(self) -> list[Surface]:
        out = []
        for layer, kind in self.surface_layers:
            n = 0
            for g in self._features(layer):
                for ring in _outer_rings(g.get("geometry") or {"type": "", "coordinates": []}):
                    xy = self._xy(ring)
                    if len(xy) >= 3 and self._in_area(xy) and abs(polygon_area(xy)) > 2.0:
                        out.append((SURFACE_ORDER.index(kind), Surface(kind, self._ll(xy), "")))
                        n += 1
            self.log(f"{'water' if kind == 'water' else 'wegen'}: {n} vlakken")
        out.sort(key=lambda t: t[0])
        self._road_surfaces, self._roads = [s for _, s in out if s.kind == "road"], None
        return [s for _, s in out]

    def ditches(self) -> list[Ditch]:
        out = []
        for layer, width in self.ditch_layers:
            for g in self._features(layer):
                for line in _lines(g.get("geometry")):
                    xy = self._xy(line)
                    if len(xy) >= 2 and self._in_area(xy):
                        out += [Ditch(self._ll(part), width_m=width) for part in self._outside_roads(xy)]
        self.log(f"grachten en waterlopen: {len(out)}")
        return out

    def _outside_roads(self, line) -> list:
        """Onder een weg ligt een duiker: daar geen open water tekenen en het wegdek niet uitgraven."""
        from shapely import STRtree
        from shapely.geometry import LineString, Polygon
        from shapely.ops import unary_union
        if self._roads is None:
            polys = [Polygon(self._xy([(lo, la) for la, lo in s.polygon])).buffer(0.5) for s in self._road_surfaces]
            self._roads = (STRtree(polys), polys)
        tree, polys = self._roads
        g = LineString(line)
        hit = [polys[i] for i in tree.query(g, predicate="intersects")]
        if hit:
            g = g.difference(unary_union(hit))
        return [[(x, y) for x, y, *_ in p.coords] for p in getattr(g, "geoms", [g])
                if p.geom_type == "LineString" and p.length > 1.0]

    def buildings(self) -> list[Building]:
        out = []
        for g in self._features(self.building_layer):
            rings = [self._xy(r) for r in _outer_rings(g.get("geometry") or {"type": "", "coordinates": []})]
            if not rings:
                continue
            xy = max(rings, key=lambda r: abs(polygon_area(r)))
            if self._in_area(xy) and abs(polygon_area(xy)) >= 4.0:
                out.append(self._building(len(out) + 1, xy, None))
        self.log(f"gebouwen: {len(out)} (standaardhoogte)")
        return out

    def boundaries(self) -> dict:
        return {"kadaster": [], "scheidingen": []}

    def fields(self) -> list[Field]:
        return []                               # alleen de velden die in de wizard gekozen zijn


class FlandersBuilder(BelgianBuilder):
    SOURCES = {"terrain": "DHMV II DTM 1 m (Digitaal Vlaanderen)", "surfaces": "GRB (Digitaal Vlaanderen)",
               "buildings": "GRB gebouwen (Digitaal Vlaanderen)"}
    surface_layers = [("WBN", "road"), ("WTZ", "water")]
    ditch_layers = [("WGR", 1.5)]
    building_layer = "GBG"

    def _features(self, layer):
        return fetch_features_bbox(GRB.replace("{c}", layer), self.ll_bbox, self.cache)

    def _fetch_dtm(self, bbox, cell: float):
        """Hoogtes op 1 m in tegels van 1 km; voor grote gebieden uitgedund tot `cell`."""
        step = max(1, int(round(cell)))
        x0, y0 = int(np.floor(bbox[0])), int(np.floor(bbox[1]))
        w = int(np.ceil((bbox[2] - x0) / step)) * step
        h = int(np.ceil((bbox[3] - y0) / step)) * step
        y1 = y0 + h
        z = np.full((h, w), np.nan, dtype=np.float32)
        for r in range(0, h, 1000):
            for c in range(0, w, 1000):
                rh, cw = min(1000, h - r), min(1000, w - c)
                url = DHMV.format(x0=x0 + c, x1=x0 + c + cw, y0=y1 - r - rh, y1=y1 - r)
                t = read_wcs_tiff(fetch(url, os.path.join(self.cache, "dhmv")))
                z[r:r + min(rh, t.shape[0]), c:c + min(cw, t.shape[1])] = t[:rh, :cw]
        if step > 1:                             # gemiddelde per blok, lege cellen tellen niet mee
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                z = np.nanmean(z.reshape(h // step, step, w // step, step), axis=(1, 3))
        return z, float(x0), float(y1), float(step)


class WalloniaBuilder(BelgianBuilder):
    SOURCES = {"terrain": "vlak (geen hoogtes beschikbaar)", "surfaces": "PICC (Service public de Wallonie)",
               "buildings": "PICC gebouwen (Service public de Wallonie)"}
    surface_layers = [(24, "road"), (30, "water")]
    ditch_layers = [(28, 2.0)]
    building_layer = 11

    def _features(self, layer):
        return arcgis_features(PICC.format(layer=layer), self.ll_bbox, cache_dir=self.cache)

    def terrain(self, cell: float = 1.0) -> Terrain:
        x0, y0, x1, y1 = self.xy_bbox
        self.log("reliëf: vlak (voor Wallonië zijn geen hoogtes beschikbaar)")
        return Terrain(x0, y0, cell, np.zeros((int(np.ceil((y1 - y0) / cell)) + 1, int(np.ceil((x1 - x0) / cell)) + 1)))
