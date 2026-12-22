"""Wizard "Nieuwe boerderij": percelen uit drie registers, boerderij maken, bouwen zonder de gekozen velden te verliezen.
Zonder internet: de kaartdiensten zijn nagebootst."""
import json
import math
import os

import numpy as np
import pytest
from conftest import ROOT

from openagbot_fieldsim.world import new_farm
from openagbot_fieldsim.world.builder import Builder, grid_cell, make_builder
from openagbot_fieldsim.world.builder_be import FlandersBuilder, WalloniaBuilder
from openagbot_fieldsim.world.geometry import point_in_polygon
from openagbot_fieldsim.world.model import Building, Surface, load_world
from openagbot_fieldsim.world.sources import ahn, lambert72, parcels
from openagbot_fieldsim.world.terrain import Terrain, grid_in_polygon, points_in_polygon


def square(lat, lon, m=100.0):
    a, b = m / 111320.0, m / (111320.0 * math.cos(math.radians(lat)))
    return [[lat, lon], [lat, lon + b], [lat + a, lon + b], [lat + a, lon]]


def geojson(ring, holes=()):
    close = lambda r: [[lo, la] for la, lo in r] + [[r[0][1], r[0][0]]]      # noqa: E731
    return {"type": "Polygon", "coordinates": [close(ring), *(close(h) for h in holes)]}


def pick(lat=50.95, lon=2.91, source="VL", **kw):
    return {"name": "", "crop": "Gras", "source": source, "year": 2026, "polygon": square(lat, lon), "holes": [], **kw}


@pytest.fixture(autouse=True)
def clean_cache():
    parcels._tiles.clear()
    parcels._years.clear()
    yield
    parcels._tiles.clear()
    parcels._years.clear()


# ---------------------------------------------------------------------------------------------------- coördinaten
@pytest.mark.parametrize("x, y, lat, lon", [
    (43799.7, 194105.15, 51.047370804568459, 2.854211467098116),       # Diksmuide (geolocation van Vlaanderen)
])
def test_lambert72_against_official_point(x, y, lat, lon):
    la, lo = lambert72.to_latlon(x, y)
    assert abs(la - lat) * 111200 < 0.02 and abs(lo - lon) * 70000 < 0.02
    bx, by = lambert72.from_latlon(lat, lon)
    assert math.hypot(bx - x, by - y) < 0.02


# ---------------------------------------------------------------------------------------------------- percelen
def test_rows_to_parcels_drops_small_ones_and_keeps_holes():
    big, hole = square(52.0, 5.0, 100), square(52.0003, 5.0003, 20)
    out = parcels._to_parcels("NL", [("a", geojson(big, [hole]), "Mais", "akker", 2025),
                                     ("b", geojson(square(52.0, 5.0, 15)), "Mais", "akker", 2025)])
    assert [p["key"] for p in out] == ["NL:a"]
    assert out[0]["area_ha"] == pytest.approx(0.96, abs=0.01)
    assert len(out[0]["polygon"]) == 4 and len(out[0]["holes"]) == 1       # zonder dubbel eindpunt


def test_parcels_in_merges_tiles_and_survives_a_broken_source(monkeypatch):
    calls = []

    def nl(bbox):
        calls.append(bbox)
        return [("x", geojson(square(51.3, 4.7)), "Gras", "gras", 2025)]

    def broken(bbox):
        raise RuntimeError("stuk")

    monkeypatch.setattr(parcels, "LOADERS", {"NL": nl, "VL": broken, "WA": broken})
    monkeypatch.setattr(parcels, "newest_year", lambda s: 2026)
    r = parcels.parcels_in(4.69, 51.29, 4.73, 51.31)
    assert [p["key"] for p in r["parcels"]] == ["NL:x"]                     # in elke tegel, maar één keer
    assert len(r["errors"]) == 1 and "Vlaanderen" in r["errors"][0]
    n = len(calls)
    parcels.parcels_in(4.69, 51.29, 4.73, 51.31)
    assert len(calls) == n                                                  # tweede keer uit het geheugen
    with pytest.raises(ValueError, match="zoom"):
        parcels.parcels_in(4.0, 51.0, 6.0, 52.0)


def test_same_parcel_in_two_registers_shows_once(monkeypatch):
    rows = lambda key: lambda bbox: [(key, geojson(square(51.3, 4.71)), "Gras", "gras", 2025)]      # noqa: E731
    monkeypatch.setattr(parcels, "LOADERS", {"NL": rows("n"), "VL": rows("v"), "WA": rows("w")})
    monkeypatch.setattr(parcels, "newest_year", lambda s: 2026)
    assert [p["key"] for p in parcels.parcels_in(4.705, 51.295, 4.715, 51.305)["parcels"]] == ["NL:n"]


def test_newest_year_and_flemish_buildings_skipped(monkeypatch):
    def fake(url, cache_dir=None):
        return {"collections": [{"id": "AGPA_2025"}, {"id": "AGPA_2027"}, {"id": "ANDERS"}]}

    def feats(url, cache_dir=None):
        assert "AGPA_2027" in url
        row = lambda k, g, c: {"properties": {"agpakey": k, "maincropgroup_title": g, "maincrop_title": c},     # noqa: E731
                               "geometry": geojson(square(50.95, 2.91))}
        return [row("1", "Grasland", "Grasland"), row("2", "Landbouwinfrastructuur", "Stal"),
                row("3", "Overige gewassen", "Houtkanten en houtwallen <= 10 m breed")]

    monkeypatch.setattr(parcels, "fetch_json", fake)
    monkeypatch.setattr(parcels, "fetch_features", feats)
    assert [r[0] for r in parcels._load_vl("x")] == ["1"]


def test_search_accepts_coordinates_without_internet():
    assert parcels.search("52.45, 5.70")[0]["lat"] == 52.45
    assert parcels.search("a") == []


# ---------------------------------------------------------------------------------------------------- boerderij
def test_farm_world_names_area_and_yard(tmp_path):
    w = new_farm.farm_world("hoeve", "Hoeve", [pick(name="Achter"), pick(lon=2.92, name="Achter"), pick(lon=2.93)],
                            (50.952, 2.915))
    w.save(str(tmp_path))
    w = load_world(str(tmp_path))
    assert [f.name for f in w.fields] == ["Achter", "Achter (2)", "Veld 3"]
    assert w.extra["land"] == "VL" and w.extra["velden"] == "gekozen"
    x, y, _ = w.start_xy_heading()
    x0, y0, x1, y1 = (min(p[0] for p in w.area_xy), min(p[1] for p in w.area_xy),
                      max(p[0] for p in w.area_xy), max(p[1] for p in w.area_xy))
    assert x0 < x < x1 and y0 < y < y1
    assert all(x0 < px < x1 and y0 < py < y1 for f in w.fields for px, py in f.xy)


def test_farm_world_refuses_bad_input():
    with pytest.raises(ValueError, match="minstens één"):
        new_farm.farm_world("a", "A", [])
    with pytest.raises(ValueError, match="tweede boerderij"):
        new_farm.farm_world("a", "A", [pick(), pick(lon=3.2)])
    with pytest.raises(ValueError, match="geldige grens"):
        new_farm.farm_world("a", "A", [pick(polygon=[[0, 0], [0, 1], [1, 1]])])


def test_folder_names(tmp_path):
    assert new_farm.slug("Hoeve 't Süd & Zn.") == "hoeve_t_sud_zn"
    assert new_farm.slug("??") == "boerderij"
    (tmp_path / "hoeve").mkdir()
    assert new_farm.free_name(str(tmp_path), "Hoeve") == "hoeve_2"


# ---------------------------------------------------------------------------------------------------- bouwen
def saved(tmp_path, land, yard=(50.952, 2.915)):
    w = new_farm.farm_world("hoeve", "Hoeve", [pick(source=land, name="Mijn veld")], yard)
    w.save(str(tmp_path))
    return str(tmp_path)


def test_builder_follows_the_country(tmp_path):
    for land, cls in (("NL", Builder), ("VL", FlandersBuilder), ("WA", WalloniaBuilder)):
        folder = saved(tmp_path / land, land)
        assert type(make_builder(folder, lambda m: None)) is cls
    assert grid_cell((0, 0, 1000, 1000)) == 1.0 and grid_cell((0, 0, 4000, 4000)) == 2.0


def test_build_keeps_chosen_fields_and_frees_the_start_spot(tmp_path, monkeypatch):
    folder = saved(tmp_path, "NL")
    b = make_builder(folder, lambda m: None)
    f = b.world.frame
    x0, y0, x1, y1 = b.xy_bbox
    yx, yy = f.to_xy(50.952, 2.915)
    ll = lambda pts: [f.to_latlon(*p) for p in pts]                         # noqa: E731
    box = lambda cx, cy, r: [(cx - r, cy - r), (cx + r, cy - r), (cx + r, cy + r), (cx - r, cy + r)]     # noqa: E731
    water = Surface("water", ll(box(yx + 60, yy, 5)))
    monkeypatch.setattr(b, "fit_rd", lambda: 0.0)
    monkeypatch.setattr(b, "terrain", lambda cell: Terrain(x0, y0, 2.0, np.zeros((int((y1 - y0) / 2) + 2,
                                                                                 int((x1 - x0) / 2) + 2))))
    monkeypatch.setattr(b, "surfaces", lambda: [water])
    monkeypatch.setattr(b, "buildings", lambda: [Building("p", "p", "barn", ll(box(yx, yy, 8)), 4.0)])
    monkeypatch.setattr(b, "boundaries", lambda: {"kadaster": [], "scheidingen": []})
    monkeypatch.setattr(b, "fields", lambda: pytest.fail("gekozen velden mogen niet vervangen worden"))
    b.build()
    w = load_world(folder)
    assert [x.name for x in w.fields] == ["Mijn veld"]
    x, y, _ = w.start_xy_heading()
    assert max(abs(x - yx), abs(y - yy)) >= 10.9                            # erf midden in de schuur: ernaast gezet
    assert math.hypot(x - yx, y - yy) < 25
    t = Terrain(**{k: v for k, v in np.load(os.path.join(folder, "terrain.npz")).items()})
    assert t.height(yx + 60, yy) == pytest.approx(-0.8, abs=0.01) and t.height(yx, yy) == 0.0
    assert w.surfaces[0].level_m == pytest.approx(-0.35)


def test_belgian_ditch_stops_at_the_road(tmp_path):
    b = make_builder(saved(tmp_path, "VL"), lambda m: None)
    road = Surface("road", [b.world.frame.to_latlon(*p) for p in ((-3, -50), (3, -50), (3, 50), (-3, 50))])
    b._road_surfaces = [road]
    parts = b._outside_roads([(-40, 0), (40, 0)])
    assert len(parts) == 2
    assert sorted(round(x, 1) for p in parts for x, _ in p) == [-40.0, -3.5, 3.5, 40.0]


# ---------------------------------------------------------------------------------------------------- API
def test_api_creates_and_builds(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from openagbot_fieldsim.api import setup_api

    class App:
        class settings:
            worlds_dir = str(tmp_path)
        build_status = {"running": False}
        built = []

        def list_worlds(self):
            return [{"name": "example"}] + [{"name": n} for n in os.listdir(tmp_path)]

        def build_world(self, name):
            self.built.append(name)

    sim, api = App(), FastAPI()
    setup_api.register(api, sim)
    c = TestClient(api)
    assert c.get("/api/setup").json()["first_run"] is True
    body = {"label": "Hoeve De Linde", "fields": [pick()], "yard": [50.952, 2.915]}
    r = c.post("/api/setup/create", json=body)
    assert r.status_code == 200 and r.json()["world"] == "hoeve_de_linde" and sim.built == ["hoeve_de_linde"]
    with open(tmp_path / "hoeve_de_linde" / "world.json", encoding="utf-8") as fh:
        assert json.load(fh)["label"] == "Hoeve De Linde"
    assert c.get("/api/setup").json()["first_run"] is False
    assert c.post("/api/setup/create", json=body).json()["world"] == "hoeve_de_linde_2"     # nooit overschrijven
    assert c.post("/api/setup/create", json={**body, "label": " "}).status_code == 400
    assert c.post("/api/setup/create", json={**body, "fields": []}).status_code == 400
    sim.build_status = {"running": True}
    assert c.post("/api/setup/create", json=body).status_code == 409
    monkeypatch.setattr(parcels, "search", lambda q, country: (_ for _ in ()).throw(RuntimeError("weg")))
    assert c.get("/api/setup/search?q=Dronten").status_code == 502


def test_grid_in_polygon_is_equal_to_points_in_polygon():
    """De snelle rastervulling geeft cel voor cel hetzelfde als de gewone controle, ook buiten het raster en op de lijn."""
    rng = np.random.default_rng(3)
    px, py = np.arange(0.25, 40, 0.5), np.arange(0.25, 30, 0.5)
    gx, gy = np.meshgrid(px, py)
    polys = [[(5, 5), (20, 5), (20, 15), (5, 15)], [(0.25, 0.25), (10.25, 0.25), (10.25, 9.75), (0.25, 9.75)],
             [(-10, -10), (60, -10), (60, 50), (-10, 50)], [(100, 100), (110, 100), (105, 110)]]
    polys += [[tuple(p) for p in rng.uniform(-8, 48, (int(rng.integers(3, 25)), 2))] for _ in range(60)]
    for poly in polys:
        assert np.array_equal(grid_in_polygon(px, py, poly), points_in_polygon(gx, gy, poly))


def test_building_at_finds_the_same_as_checking_every_building():
    world = load_world(os.path.join(ROOT, "worlds", "example"))
    xs, ys = zip(*(p for b in world.buildings for p in b.xy))
    rng = np.random.default_rng(1)
    hits = 0
    for x, y in zip(rng.uniform(min(xs) - 60, max(xs) + 60, 4000), rng.uniform(min(ys) - 60, max(ys) + 60, 4000)):
        want = [b.id for b in world.buildings if point_in_polygon(x, y, b.xy)]
        got = world.building_at(x, y)
        assert (got is None and not want) or got.id in want
        hits += got is not None
    assert hits > 50


def test_fill_nodata_grows_from_the_edge_ring_by_ring():
    """Gelijk aan de eenvoudige versie die elke ronde het hele raster doorrekent."""
    def slow(z, rounds):
        z = z.copy()
        for _ in range(rounds):
            p = np.pad(z, 1, constant_values=np.nan)
            stack = np.stack([p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]])
            cnt = (~np.isnan(stack)).sum(axis=0)
            hit = np.isnan(z) & (cnt > 0)
            z[hit] = (np.nansum(stack, axis=0) / np.maximum(cnt, 1))[hit]
        z[np.isnan(z)] = float(np.nanmean(z))
        return z

    rng = np.random.default_rng(5)
    z = rng.uniform(-5, 5, (60, 80)).astype(np.float32)
    z[10:40, 5:50] = np.nan
    z[:7, 60:] = np.nan                       # gat tegen de rand
    z[rng.random(z.shape) < 0.1] = np.nan
    assert np.array_equal(ahn.fill_nodata(z), slow(z, 400))
    assert np.array_equal(ahn.fill_nodata(z, 3), slow(z, 3))
    assert not ahn.fill_nodata(np.full((4, 4), np.nan)).any()
