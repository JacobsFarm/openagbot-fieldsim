"""Landbouwpercelen om aan te tikken bij het maken van een boerderij (api/setup_api.py), plus plaatsen zoeken.

Bronnen (open data, zonder sleutel). Het zijn de percelen zoals boeren ze zelf opgaven, zonder naam van de gebruiker:

  NL  BRP gewaspercelen (RVO, via PDOK)
  VL  Landbouwgebruikspercelen (Agentschap Landbouw en Zeevisserij; de oude dienst van Digitaal Vlaanderen is in
      november 2026 gestopt)
  WA  Parcellaire agricole (SIGEC, Service public de Wallonie)

Vlaanderen en Wallonië hebben een laag per jaar; de nieuwste wordt opgezocht. De kaart wordt in vaste tegels opgehaald
en in het geheugen bewaard, zodat schuiven over de kaart niet steeds opnieuw downloadt.
"""
from __future__ import annotations

import math
import re
import threading
import urllib.parse
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from openagbot_fieldsim.world.sources.http import fetch_features, fetch_json

BRP = "https://api.pdok.nl/rvo/gewaspercelen/ogc/v1/collections/brpgewas/items?bbox={bbox}&limit=1000&f=json"
AGPA = "https://geoservices.landbouwvlaanderen.be/AGPA/ogc/features/v1/collections"
SPW = "https://geoservices.wallonie.be/arcgis/rest/services"

SOURCES = {
    "NL": {"label": "BRP gewaspercelen (RVO/PDOK)", "bounds": (3.30, 50.74, 7.25, 53.60)},
    "VL": {"label": "Landbouwgebruikspercelen (Landbouw en Zeevisserij, Vlaanderen)", "bounds": (2.50, 50.65, 5.95, 51.52)},
    "WA": {"label": "Parcellaire agricole (SPW, Wallonie)", "bounds": (2.80, 49.45, 6.45, 50.85)},
}
TILE_LON, TILE_LAT = 0.02, 0.0125          # ca. 1,4 x 1,4 km
MAX_TILES = 60
MIN_AREA_M2 = 500.0
MIN_HOLE_M2 = 10.0
FALLBACK_YEAR = {"VL": 2026, "WA": 2025}
# Geen veld: heggen, sloten, stallen en erven staan ook in de registers
SKIP_VL = ("Landbouwinfrastructuur", "Water")
SKIP_VL_CROP = ("houtkant", "bomen in groep", "bomen in rij", "woonhuis", "gebouw")

_tiles: "OrderedDict[tuple, list[dict]]" = OrderedDict()
_years: dict[str, int] = {}
_lock = threading.Lock()


# ---------------------------------------------------------------------------------------------------- meetkunde
def ring_area_m2(ring: list) -> float:
    """Oppervlakte van een ring [[lat, lon], ...] in m2 (vlak genoeg op perceelgrootte)."""
    if len(ring) < 3:
        return 0.0
    la0, lo0 = ring[0]
    ky = 111132.95 - 559.85 * math.cos(2 * math.radians(la0))
    kx = 111412.84 * math.cos(math.radians(la0)) - 93.5 * math.cos(3 * math.radians(la0))
    s = 0.0
    for (a1, o1), (a2, o2) in zip(ring, ring[1:] + ring[:1]):
        s += (o1 - lo0) * (a2 - la0) - (o2 - lo0) * (a1 - la0)
    return abs(s) * 0.5 * kx * ky


def _ring(coords) -> list:
    out = [[round(c[1], 8), round(c[0], 8)] for c in coords]
    return out[:-1] if len(out) > 1 and out[0] == out[-1] else out


def _polygons(geom) -> list:
    if not geom:
        return []
    if geom["type"] == "Polygon":
        return [geom["coordinates"]]
    return geom["coordinates"] if geom["type"] == "MultiPolygon" else []


def _kind(text: str) -> str:
    t = text.lower()
    return "gras" if any(w in t for w in ("gras", "weide", "pasture", "prairie")) else "akker"


# ---------------------------------------------------------------------------------------------------- bronnen
def newest_year(source: str) -> int:
    """Nieuwste jaar dat de dienst aanbiedt; zonder antwoord het laatst bekende jaar."""
    if source in _years:
        return _years[source]
    try:
        if source == "VL":
            names = [c["id"] for c in fetch_json(f"{AGPA}?f=application/json")["collections"]]
            found = [int(m.group(1)) for n in names if (m := re.fullmatch(r"AGPA_(\d{4})", n))]
        else:
            names = [s["name"] for s in fetch_json(f"{SPW}/AGRICULTURE?f=json")["services"]]
            found = [int(m.group(1)) for n in names if (m := re.fullmatch(r"AGRICULTURE/SIGEC_PARC_AGRI_(\d{4})", n))]
        _years[source] = max(found)
    except (RuntimeError, KeyError, ValueError):
        return FALLBACK_YEAR[source]             # niet onthouden: volgende keer opnieuw proberen
    return _years[source]


def _load_nl(bbox: str) -> list[dict]:
    out = []
    for g in fetch_features(BRP.format(bbox=bbox)):
        p = g["properties"]
        if p.get("category") == "Landschapselement":
            continue
        out.append((g.get("id"), g["geometry"], p.get("gewas") or "", _kind(p.get("category") or ""), p.get("jaar")))
    return out


def _load_vl(bbox: str) -> list[dict]:
    year = newest_year("VL")
    url = f"{AGPA}/AGPA_{year}/items?bbox={bbox}&limit=1000&f=application/geo%2Bjson"
    out = []
    for g in fetch_features(url):
        p = g["properties"]
        crop, group = p.get("maincrop_title") or "", p.get("maincropgroup_title") or ""
        if group in SKIP_VL or any(w in crop.lower() for w in SKIP_VL_CROP):
            continue
        out.append((p.get("agpakey") or g.get("id"), g["geometry"], crop, _kind(group), year))
    return out


def arcgis_features(layer_url: str, bbox: str, fields: str = "*", cache_dir: str | None = None) -> list[dict]:
    """Alle objecten van een ArcGIS-laag binnen bbox (lon/lat) als GeoJSON, met bladeren."""
    out: list[dict] = []
    for _ in range(30):
        page = fetch_json(f"{layer_url}/query?where=1%3D1&geometry={bbox}&geometryType=esriGeometryEnvelope&inSR=4326"
                          f"&spatialRel=esriSpatialRelIntersects&outSR=4326&outFields={fields}"
                          f"&resultOffset={len(out)}&f=geojson", cache_dir)
        if "error" in page:
            raise RuntimeError(f"kaartdienst Wallonië: {page['error'].get('message', 'fout')}")
        feats = page.get("features", [])
        out += feats
        more = page.get("exceededTransferLimit") or (page.get("properties") or {}).get("exceededTransferLimit")
        if not feats or not more:
            break
    return out


def _load_wa(bbox: str) -> list[dict]:
    year = newest_year("WA")
    out = []
    for g in arcgis_features(f"{SPW}/AGRICULTURE/SIGEC_PARC_AGRI_{year}/MapServer/4", bbox,
                             "LOCALID,CROP_ID,CULT_NOM,CAMPAGNE"):
        p = g["properties"]
        out.append((p.get("LOCALID"), g["geometry"], p.get("CULT_NOM") or "", _kind(p.get("CROP_ID") or ""),
                    p.get("CAMPAGNE") or year))
    return out


LOADERS = {"NL": _load_nl, "VL": _load_vl, "WA": _load_wa}


def _to_parcels(source: str, rows: list) -> list[dict]:
    out = []
    for oid, geom, crop, kind, year in rows:
        for i, poly in enumerate(_polygons(geom)):
            ring = _ring(poly[0]) if poly else []
            holes = [h for h in (_ring(r) for r in poly[1:]) if ring_area_m2(h) >= MIN_HOLE_M2]
            area = ring_area_m2(ring) - sum(ring_area_m2(h) for h in holes)
            if len(ring) < 3 or area < MIN_AREA_M2:
                continue
            key = f"{source}:{oid if oid is not None else ring[0]}" + (f"#{i}" if i else "")
            out.append({"key": key, "source": source, "crop": crop, "kind": kind, "year": year,
                        "area_ha": round(area / 1e4, 2), "polygon": ring, "holes": holes})
    return out


def _tile(source: str, i: int, j: int) -> list[dict]:
    key = (source, i, j)
    with _lock:
        if key in _tiles:
            _tiles.move_to_end(key)
            return _tiles[key]
    x, y = i * TILE_LON, j * TILE_LAT
    bbox = f"{x:.6f},{y:.6f},{x + TILE_LON:.6f},{y + TILE_LAT:.6f}"
    parcels = _to_parcels(source, LOADERS[source](bbox))
    with _lock:
        _tiles[key] = parcels
        while len(_tiles) > 800:
            _tiles.popitem(last=False)
    return parcels


def parcels_in(lon0: float, lat0: float, lon1: float, lat1: float) -> dict:
    """Percelen in dit stuk kaart. {"parcels": [...], "errors": [...]}: valt één bron uit, dan komt de rest wel."""
    if not (lon0 < lon1 and lat0 < lat1):
        raise ValueError("leeg kader")
    i0, i1 = math.floor(lon0 / TILE_LON), math.floor(lon1 / TILE_LON)
    j0, j1 = math.floor(lat0 / TILE_LAT), math.floor(lat1 / TILE_LAT)
    if (i1 - i0 + 1) * (j1 - j0 + 1) > MAX_TILES:
        raise ValueError("zoom verder in om de percelen te zien")
    jobs = []
    for src, info in SOURCES.items():
        bx0, by0, bx1, by1 = info["bounds"]
        jobs += [(src, i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)
                 if (i + 1) * TILE_LON > bx0 and i * TILE_LON < bx1 and (j + 1) * TILE_LAT > by0 and j * TILE_LAT < by1]
    for src in {s for s, _, _ in jobs} & set(FALLBACK_YEAR):
        newest_year(src)                          # één keer, niet in elke draad tegelijk
    errors: dict[str, str] = {}

    def run(job):
        try:
            return _tile(*job)
        except (RuntimeError, KeyError, ValueError) as e:
            errors[job[0]] = str(e)
            return []

    found: "OrderedDict[str, dict]" = OrderedDict()
    if jobs:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for part in pool.map(run, jobs):
                for p in part:
                    found.setdefault(p["key"], p)
    return {"parcels": _without_doubles(list(found.values())),
            "errors": [f"{SOURCES[s]['label']}: niet bereikbaar" for s in sorted(errors)]}


def _without_doubles(parcels: list[dict]) -> list[dict]:
    """Bij de grens staat een perceel soms in twee registers (een boer geeft ook grond over de grens op): houd er een."""
    if len({p["source"] for p in parcels}) < 2:
        return parcels
    from shapely import STRtree
    from shapely.geometry import Polygon
    geoms = [Polygon([(lo, la) for la, lo in p["polygon"]]).buffer(0) for p in parcels]
    order = list(SOURCES)
    tree = STRtree(geoms)
    out = []
    for n, p in enumerate(parcels):
        rank = order.index(p["source"])
        pt = geoms[n].representative_point()
        if not any(order.index(parcels[m]["source"]) < rank for m in tree.query(pt, predicate="within")):
            out.append(p)
    return out


# ---------------------------------------------------------------------------------------------------- plaats zoeken
def _q(text: str) -> str:
    return urllib.parse.quote(text, safe="")


def _coords(text: str):
    m = re.fullmatch(r"\s*(-?\d{1,2}\.\d+)\s*[,; ]\s*(-?\d{1,3}\.\d+)\s*", text)
    return (float(m.group(1)), float(m.group(2))) if m else None


def _search_nl(q: str) -> list[dict]:
    d = fetch_json(f"https://api.pdok.nl/bzk/locatieserver/search/v3_1/free?q={_q(q)}&rows=6"
                   "&fl=weergavenaam,centroide_ll,type")
    zoom = {"gemeente": 13, "woonplaats": 14, "provincie": 10}
    out = []
    for r in d.get("response", {}).get("docs", []):
        m = re.match(r"POINT\(([-\d.]+) ([-\d.]+)\)", r.get("centroide_ll", ""))
        if m:
            out.append({"label": r["weergavenaam"], "lat": float(m.group(2)), "lon": float(m.group(1)),
                        "zoom": zoom.get(r.get("type"), 16)})
    return out


def _search_vl(q: str) -> list[dict]:
    d = fetch_json(f"https://geo.api.vlaanderen.be/geolocation/v4/Location?q={_q(q)}&c=5")
    words = re.findall(r"\w+", q.lower())
    out = []
    for r in d.get("LocationResult") or []:
        label = r.get("FormattedAddress") or ""
        have = re.findall(r"\w+", f"{label} {r.get('Zipcode') or ''}".lower())
        if not all(w in have for w in words):      # de dienst geeft ook vage treffers: alleen wat echt past
            continue
        zoom = 13 if "gemeente" in (r.get("LocationType") or "") else 16
        out.append({"label": label, "lat": r["Location"]["Lat_WGS84"], "lon": r["Location"]["Lon_WGS84"], "zoom": zoom})
    return out


def _search_osm(q: str) -> list[dict]:
    d = fetch_json(f"https://photon.komoot.io/api/?q={_q(q)}&limit=8&bbox=2.5,49.4,6.5,51.6")
    out = []
    for f in d.get("features", []):
        p = f["properties"]
        if p.get("countrycode") != "BE":
            continue
        street = " ".join(x for x in (p.get("street"), p.get("housenumber")) if x)
        parts = [p.get("name"), street, " ".join(x for x in (p.get("postcode"), p.get("city")) if x), p.get("state")]
        label = ", ".join(dict.fromkeys(x for x in parts if x))
        zoom = {"city": 13, "county": 12, "state": 9, "district": 14}.get(p.get("type"), 16)
        out.append({"label": label, "lat": f["geometry"]["coordinates"][1], "lon": f["geometry"]["coordinates"][0],
                    "zoom": zoom})
    return out


def search(q: str, country: str = "NL") -> list[dict]:
    """Plaats, adres of postcode -> [{label, lat, lon, zoom}]. 'lat, lon' mag ook."""
    q = q.strip()[:120]
    if len(q) < 2:
        return []
    ll = _coords(q)
    if ll:
        return [{"label": f"{ll[0]:.5f}, {ll[1]:.5f}", "lat": ll[0], "lon": ll[1], "zoom": 16}]
    if country == "NL":
        return _search_nl(q)
    out, errors = [], []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for job in [pool.submit(fn, q) for fn in (_search_vl, _search_osm)]:     # Vlaanderen officieel; OSM ook Wallonië
            try:
                out += job.result()
            except (RuntimeError, KeyError, ValueError) as e:
                errors.append(e)
    if not out and len(errors) == 2:
        raise RuntimeError(str(errors[0]))
    seen, uniq = set(), []
    for r in out:
        k = r["label"].split(",")[0].lower() if r["zoom"] <= 14 else r["label"].lower()     # gemeente = deelgemeente
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq[:7]
