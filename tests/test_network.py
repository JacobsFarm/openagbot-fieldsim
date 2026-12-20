"""Het rijnetwerk: stukken (dam, hek, oversteek) als deel van één rijpad, routekeuze verhard/kortst, de losse rit
"rijd naar veld X" en het voorstel om oversteken en losse doorgangen in een rijpad op te nemen."""
import math

import pytest

shapely = pytest.importorskip("shapely")

from shapely.geometry import LineString, Point  # noqa: E402

from openagbot_fieldsim.missions.farm_route import (FarmGraph, farm_view, plan_goto, suggest_sections,  # noqa: E402
                                                     to_veldmissie_farm)
from openagbot_fieldsim.missions.field_plan import PlanSettings  # noqa: E402
from openagbot_fieldsim.missions.lanes import lane_corridor  # noqa: E402
from openagbot_fieldsim.missions.safety import hazards  # noqa: E402
from openagbot_fieldsim.world.model import Passage, Surface  # noqa: E402
from test_farm import ll_of, make_world  # noqa: E402
from test_lanes import lane, lane_world  # noqa: E402


def section(w, kind, a, b, **kw):
    return {"kind": kind, "from": list(w.frame.to_latlon(*a)), "to": list(w.frame.to_latlon(*b)), **kw}


def dam_lane_world(dam_width=4.0, **kw):
    """Geen losse dam meer: het rijpad over de sloot heeft zelf een stuk 'dam'."""
    w = make_world()
    w.passages = [q for q in w.passages if q.id != "dam"]
    w.passages.append(lane(w, "over_sloot", [(-30, 50), (30, 50)], 5.0,
                           sections=[section(w, "dam", (-6, 50), (6, 50), width_m=dam_width, max_speed_kmh=1.0, **kw)]))
    w.__post_init__()
    return w


# ---------------------------------------------------------------------------------------------------- stukken
def test_dam_as_part_of_the_lane_opens_only_its_own_width():
    w = dam_lane_world()
    g = FarmGraph(w, PlanSettings())
    assert "over_sloot" in g.lanes and "over_sloot" not in g.unusable
    assert set(g.sections) == {"over_sloot@0"}
    water = [h for h in hazards(w) if h.kind == "water"]
    assert not any(h.geom.covers(Point(0, 50)) for h in water)            # op de dam: sloot dicht
    assert any(h.geom.covers(Point(0, 53.5)) for h in water)              # naast de dam (4 m breed): sloot
    zone = lane_corridor(next(q for q in w.passages if q.id == "over_sloot"))
    assert zone.covers(Point(-20, 52.3)) and not zone.covers(Point(0, 52.3))   # op de dam is de zone smaller
    assert w.surface_at(0, 50) == "track"                                 # en de dam ligt er echt


def test_route_over_the_dam_gets_its_own_segment_rules():
    w = dam_lane_world()
    p = plan_goto(w, "veld:oost", {"transport_speed_kmh": 3.0}, start_xy=(-50.0, 30.0))
    dams = [sg for sg in p["segments"] if sg.meta.get("soort") == "dam"]
    assert len(dams) == 1
    d = dams[0]
    assert d.meta["doorgang"] == "over_sloot@0" and d.meta["rijpad"] == "over_sloot"
    assert d.speed_kmh == 1.0 and d.meta["breedte_m"] == 4.0
    xs = [q[0] for q in d.pts]
    assert min(xs) == pytest.approx(-6, abs=0.05) and max(xs) == pytest.approx(6, abs=0.05)
    lane_segs = [sg for sg in p["segments"] if sg.meta.get("soort") == "rijpad"]
    assert lane_segs and all(sg.speed_kmh == 2.0 for sg in lane_segs)   # rest van het rijpad: zijn eigen regels
    vm = to_veldmissie_farm(p, w)
    by_id = {x["id"]: x for x in vm["doorgangen"]}
    assert by_id["over_sloot@0"]["breedte_m"] == 4.0 and by_id["over_sloot@0"]["soort"] == "dam"
    assert by_id["over_sloot@0"]["rijpad"] == "over_sloot" and by_id["over_sloot"]["breedte_m"] == 5.0
    assert vm["soort"] == "rit" and p["safety"]["ok"]


def test_section_narrower_than_the_machine_blocks_that_piece():
    w = dam_lane_world(dam_width=1.2)
    g = FarmGraph(w, PlanSettings())
    assert any("te smal" in r for r in g.unusable.values())
    with pytest.raises(ValueError, match="geen route"):
        plan_goto(w, "veld:oost", {}, start_xy=(-50.0, 30.0))


def test_crossing_section_asks_for_release():
    w = make_world()
    w.passages.append(lane(w, "dwars", [(-30, 50), (30, 50)], 5.0,
                           sections=[section(w, "oversteek", (-6, 50), (6, 50))]))
    w.passages = [q for q in w.passages if q.id != "dam"]
    w.__post_init__()
    p = plan_goto(w, "veld:oost", {}, start_xy=(-50.0, 30.0))
    seg = next(sg for sg in p["segments"] if sg.meta.get("soort") == "oversteek")
    assert seg.meta["bevestigen"] is True


# ---------------------------------------------------------------------------------------------------- routekeuze
def detour_world():
    """Twee rijpaden van (-80,-20) naar (80,-20): recht over gras, of een omweg over verharding."""
    w = make_world(surfaces=[Surface("paved", ll_of(make_world(), [(-85, -30), (85, -30), (85, -25), (-85, -25)]),
                                     "verharding")])
    w.passages += [lane(w, "gras", [(-80, -20), (80, -20)], 3.0),
                   lane(w, "klinkers", [(-80, -20), (-70, -27.5), (70, -27.5), (80, -20)], 3.0)]
    w.__post_init__()
    return w


@pytest.mark.parametrize("pref, want", [("verhard", "klinkers"), ("kortst", "gras")])
def test_route_prefers_paved_or_shortest(pref, want):
    w = detour_world()
    g = FarmGraph(w, PlanSettings(route_pref=pref))
    costs = {g.piece_lane[k]: c for k, c in g.piece_cost.items()}
    if pref == "verhard":
        assert costs["gras"] > costs["klinkers"]
    else:
        assert set(costs.values()) == {1.0}
    p = plan_goto(w, "punt:80,-20", {"route_pref": pref}, start_xy=(-80.0, -20.0))
    used = {sg.meta.get("rijpad") for sg in p["segments"] if sg.type == "doorgang"}
    assert used == {want}


def test_across_a_field_when_there_is_no_other_way():
    """Van het erf naar een punt aan de overkant van een veld: geen rijpad eromheen, dus dwars door het veld."""
    w = lane_world()
    w.passages += [lane(w, "achter_west", [(-50, 58), (-50, 80)], 5.0)]
    w.__post_init__()
    p = plan_goto(w, "punt:-50,79", {}, start_xy=(-60.0, -20.0))
    over = [sg for sg in p["segments"] if sg.type == "transport"]
    assert over and over[0].meta["gebied"] == "West"
    vm = to_veldmissie_farm(p, w)                                         # dat veld hoort bij de geofence
    f = w.frame
    allowed = shapely.ops.unary_union([shapely.geometry.Polygon([f.to_xy(*q) for q in a["polygon"]])
                                       for a in vm["geofence"]["toegestaan"]])
    assert allowed.covers(Point(-50, 30))


# ---------------------------------------------------------------------------------------------------- losse rit
def test_goto_field_from_the_yard_and_back_home():
    w = lane_world()
    p = plan_goto(w, "veld:oost", {}, start_xy=(-60.0, -20.0))
    assert {sg.type for sg in p["segments"]} <= {"transport", "doorgang"}
    end = p["segments"][-1].pts[-1]
    g = p["graph"]
    oost = g.regions[g.field_region("oost")]
    assert oost.geom.covers(Point(end[0], end[1])) and end[1] > 2.0       # een paar meter IN het veld
    view = farm_view(p)
    assert view["goto"]["name"] == "Oost" and view["stats"]["work_length_m"] == 0
    back = plan_goto(w, "startplek", {}, start_xy=(50.0, 30.0))
    last = back["segments"][-1].pts[-1]
    assert LineString([(-80, -20), (80, -20)]).distance(Point(last[0], last[1])) < 0.05
    assert abs(last[0] + 60.0) < 0.5                                     # de startplek op het erfpad


def test_goto_uses_the_start_point_of_the_field():
    from openagbot_fieldsim.world.model import StartPoint
    w = lane_world()
    lat, lon = w.frame.to_latlon(70.0, 40.0)
    w.start_points = [StartPoint("oost", lat, lon)]
    w.__post_init__()
    p = plan_goto(w, "veld:oost", {}, start_xy=(-60.0, -20.0))
    end = p["segments"][-1].pts[-1]
    assert abs(end[0] - 70.0) < 0.3 and abs(end[1] - 40.0) < 0.3


def test_goto_refuses_off_the_network():
    w = lane_world()
    with pytest.raises(ValueError, match="met de hand"):
        plan_goto(w, "veld:oost", {}, start_xy=(-70.0, -12.0))
    with pytest.raises(ValueError, match="bestaat niet"):
        plan_goto(w, "veld:nergens", {}, start_xy=(-60.0, -20.0))


# ---------------------------------------------------------------------------------------------------- voorstellen
def test_suggest_sections_finds_crossings_and_absorbs_loose_passages():
    w = make_world()                                                      # met de losse dam op y = 30
    r = suggest_sections(w, [(-30, 30), (30, 30)], 5.0)
    assert r["absorb"] == ["dam"]
    assert len(r["sections"]) == 1 and r["sections"][0]["kind"] == "dam"
    assert r["sections"][0]["from"][0] == pytest.approx(-14, abs=0.05)
    r = suggest_sections(w, [(-30, 50), (30, 50)], 5.0)                  # geen dam daar: voorstel uit de sloot
    assert r["absorb"] == [] and [s["kind"] for s in r["sections"]] == ["dam"]
    s0 = r["sections"][0]
    assert s0["from"][0] < -1.5 and s0["to"][0] > 1.5 and "sloot" in s0["reason"]
    r = suggest_sections(w, [(-30, 50), (30, 50)], 5.0, sections_xy=[[(-6, 50), (6, 50)]])
    assert r["sections"] == []                                            # er ligt al een stuk


def test_passage_roundtrip_keeps_sections():
    w = dam_lane_world()
    d = next(q for q in w.passages if q.id == "over_sloot").to_dict()
    assert d["sections"][0]["kind"] == "dam" and d["sections"][0]["width_m"] == 4.0
    p = Passage(d["line"], d["width_m"], "rijpad", id="x", sections=d["sections"])
    w.passages = [p]
    w.__post_init__()
    assert [q.id for q in p.section_passages()] == ["x@0"]


# ---------------------------------------------------------------------------------------------------- API
from test_farm import client  # noqa: E402,F401


def test_editor_and_api_lane_with_a_dam(client):
    c, app = client
    # 1. voorstel voor een rijpad over de losse dam: de dam wordt een stuk van het rijpad
    r = c.post("/api/editor/lane_sections", json={"pts": [[-30, 30], [30, 30]], "width_m": 5.0}).json()
    assert r["absorb"] == ["dam"] and r["sections"][0]["kind"] == "dam"
    lane_obj = {"id": "", "source": "eigen", "pts": [[-60, -20], [-60, 30], [60, 30], [60, -20]],
                "props": {"name": "Ronde", "kind": "rijpad", "width_m": 5.0, "bend_width_m": 9.0,
                          "sections": [{**r["sections"][0], "reason": "x"}], "surface": "verhard"}}
    st = c.get("/api/editor/state").json()
    passages = [o for o in st["layers"]["passages"] if o["id"] not in r["absorb"]]
    res = c.put("/api/editor/state", json={"objects": {"passages": [*passages, lane_obj]},
                                           "hidden": [{"layer": "passages", "id": "dam"}]})
    assert res.status_code == 200, res.text
    got = next(o for o in res.json()["layers"]["passages"] if o["props"].get("name") == "Ronde")
    sc = got["props"]["sections"][0]
    assert sc["kind"] == "dam" and sc["from"] == pytest.approx([-14, 30], abs=0.01) and "reason" not in sc
    assert got["props"]["surface"] == "verhard"
    w = app.world
    lane_p = next(p for p in w.passages if p.name == "Ronde")
    assert [q.kind for q in lane_p.section_passages()] == ["dam"] and not any(p.id == "dam" for p in w.passages)
    scene = c.get("/api/world").json()
    assert next(p for p in scene["passages"] if p["name"] == "Ronde")["sections"][0]["kind"] == "dam"
    # 2. losse rit vanaf het erfpad naar Oost: over de dam van het rijpad
    r = c.post("/api/farm/goto", json={"target": "veld:oost", "start": "startplek"})
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["goto"]["field"] == "oost" and any(s["meta"].get("soort") == "dam" for s in v["segments"])
    vm = c.get("/api/farm/veldmissie.json").json()
    assert vm["soort"] == "rit"
    assert c.post("/api/farm/goto", json={"target": "veld:nergens", "start": "startplek"}).status_code == 400


def test_lane_along_a_road_becomes_a_road_section():
    from openagbot_fieldsim.world.model import Surface
    w = make_world(surfaces=[Surface("road", ll_of(make_world(), [(-100, -45), (100, -45), (100, -38), (-100, -38)]),
                                     "rijbaan")])
    r = suggest_sections(w, [(-80, -20), (-70, -41.5), (70, -41.5), (80, -20)], 4.0)
    kinds = [s["kind"] for s in r["sections"]]
    assert kinds == ["weg"] and r["sections"][0]["confirm"] is True
    r = suggest_sections(w, [(-20, -20), (-20, -60)], 4.0)                 # dwars over: oversteek
    assert [s["kind"] for s in r["sections"]] == ["oversteek"]


def test_goto_departs_along_the_current_heading():
    w = lane_world()
    p = plan_goto(w, "veld:oost", {}, start_xy=(-50.0, 30.0), start_heading_deg=0.0)    # in West, neus naar het noorden
    first = p["segments"][0]
    assert first.type == "transport"
    th0 = first.pts[0][2]
    assert abs(math.cos(th0)) < 0.05 and math.sin(th0) > 0.99                          # vertrekt naar het noorden
    g = p["graph"]
    west = g.regions[g.field_region("west")]
    assert west.ok.covers(LineString([(q[0], q[1]) for q in first.pts]))               # en blijft in het veld


# ---------------------------------------------------------------------------------------------------- tekening
def test_lane_network_merges_junctions_but_keeps_section_steps():
    from openagbot_fieldsim.missions.lanes import lane_network
    w = make_world()
    a = lane(w, "a", [(-30, 0), (30, 0)], 4.0, sections=[section(w, "hek", (20, 0), (26, 0), width_m=2.0)])
    b = lane(w, "b", [(0, 0), (0, 30)], 4.0)                 # T-aansluiting op a
    w.passages = [a, b]
    w.__post_init__()
    net = lane_network(w.passages)
    assert net.geom_type == "Polygon"                         # één vorm, niet twee losse zones
    plain = lane_corridor(a).union(lane_corridor(b))
    assert net.covers(Point(2.4, 2.4)) and not plain.covers(Point(2.4, 2.4))     # binnenhoek afgerond
    assert not net.covers(Point(23, 1.5))                     # het hek blijft smaller: geen afronding op de trap
    assert net.difference(plain).area < 5.0                   # alleen de hoekjes erbij
