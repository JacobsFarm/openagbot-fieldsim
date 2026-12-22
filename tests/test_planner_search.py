"""Lastige velden: padzoeker, varianten vergelijken, vastlopen voorkomen, wereldrand, volgorde van velden en de API."""
import json
import math
import random

import pytest

pytest.importorskip("shapely")

from shapely.geometry import LineString, box  # noqa: E402

from openagbot_fieldsim.missions.boundary import field_area  # noqa: E402
from openagbot_fieldsim.missions.farm_route import plan_farm  # noqa: E402
from openagbot_fieldsim.missions.field_plan import (FieldPlanner, PlanSettings, plan_field, plan_view,  # noqa: E402
                                                    to_veldmissie)
from openagbot_fieldsim.missions.pathfinder import PathFinder  # noqa: E402
from openagbot_fieldsim.world.model import Field, Passage  # noqa: E402
from test_farm import client, ll_of, make_world  # noqa: E402,F401

R = 2.5


def field_world(pts):
    """Wereld met alleen dit veld (lokale meters), zonder sloten of doorgangen."""
    w = make_world()
    w = make_world(fields=[Field("v", "Veld", ll_of(w, pts), "gras")])
    w.ditches, w.zones, w.passages, w.fields = [], [], [], w.fields[-1:]
    return w


def assert_drivable(p):
    """Precies wat de missievolger eist: elk segment veilig, en het pad overal aaneengesloten."""
    assert p["segments"] and p["safety"]["ok"]
    assert all(sg.ok for sg in p["segments"]), [sg.label for sg in p["segments"] if not sg.ok]
    for a, b in zip(p["segments"], p["segments"][1:]):
        assert math.dist(a.pts[-1][:2], b.pts[0][:2]) < 0.06, (a.label, b.label)


# ---------------------------------------------------------------------------------------------------- padzoeker
def dumbbell():
    return box(0, 0, 30, 30).union(box(50, 20, 80, 50)).union(box(29, 23, 51, 27))


def test_pathfinder_through_a_neck():
    region = dumbbell()
    a, b = (5.0, 5.0, math.pi), (75.0, 45.0, math.pi / 2)
    pts = PathFinder(region, R).find(a, b)
    assert pts and pts[0][:2] == pytest.approx(a[:2]) and pts[-1][:2] == pytest.approx(b[:2], abs=0.05)
    assert abs(math.remainder(pts[-1][2] - b[2], 2 * math.pi)) < 0.02
    assert region.buffer(1e-6).contains(LineString([p[:2] for p in pts]))
    for p, q in zip(pts, pts[1:]):
        ds = math.dist(p[:2], q[:2])
        assert ds < 1.0
        if ds > 1e-6:                                             # nooit krapper dan de draaicirkel, alleen vooruit
            assert abs(math.remainder(q[2] - p[2], 2 * math.pi)) / ds <= 1.02 / R
            assert (q[0] - p[0]) * math.cos(p[2]) + (q[1] - p[1]) * math.sin(p[2]) > 0


def test_pathfinder_says_no_instead_of_guessing():
    apart = PathFinder(box(0, 0, 30, 30).union(box(40, 0, 70, 30)), R)
    assert not apart.connected((5, 5, 0), (60, 5, 0)) and apart.find((5, 5, 0), (60, 5, 0)) is None
    f = PathFinder(box(0, 0, 30, 30), R)
    assert not f.has_room((29.5, 29.5, math.pi / 4)) and f.has_room((15, 15, 0))     # neus in de hoek
    assert f.find((29.5, 29.5, math.pi / 4), (5, 5, 0)) is None


# ---------------------------------------------------------------------------------------------------- lastige velden
L_SHAPE = [(-60, 0), (60, 0), (60, 25), (-20, 25), (-20, 70), (-60, 70)]
WEDGE = [(-60, 0), (60, 0), (62, 3), (0, 22), (-60, 50)]                               # scherpe punt rechts
NECK = [(-60, 0), (-15, 0), (-15, 18), (15, 18), (15, 0), (60, 0), (60, 45), (15, 45), (15, 27), (-15, 27),
        (-15, 45), (-60, 45)]


@pytest.mark.parametrize("pts", [L_SHAPE, WEDGE, NECK], ids=["L", "punt", "hals"])
@pytest.mark.parametrize("extra", [{}, {"headland_rounds": 1}, {"allow_overlap": True}], ids=["normaal", "1rondje", "heel"])
def test_awkward_fields_are_always_drivable(pts, extra):
    w = field_world(pts)
    p = plan_field(w, "v", {"headland_rounds": 2, **extra})
    assert_drivable(p)
    assert p["stats"]["worked_outside_allowed_m2"] < 0.5
    assert p["stats"]["coverage_allowed_pct"] > 90.0
    assert not any(s.get("veilig") is False for s in to_veldmissie(p, w)["segmenten"])


def random_field(seed):
    r = random.Random(seed)
    n = r.randint(4, 9)
    r.uniform(0, 6.28)
    angles = sorted(r.uniform(0, 2 * math.pi) for _ in range(n))
    return [(5 + r.uniform(18, 75) * math.cos(q), 20 + r.uniform(14, 45) * math.sin(q)) for q in angles]


@pytest.mark.parametrize("pts", [NECK, random_field(62), random_field(68), random_field(3), random_field(11)],
                         ids=["hals", "sprong", "krappe-hoek", "w3", "w11"])
def test_whole_field_never_does_less_than_the_normal_mission(pts):
    """62: een rondje begon midden in een hoekmanoeuvre (sprong in het pad); 68: een hoek die nergens paste."""
    w = field_world(pts)
    normal, whole = (plan_field(w, "v", {"headland_rounds": 2, "allow_overlap": o}) for o in (False, True))
    assert_drivable(whole)
    assert whole["stats"]["missed_m2"] <= normal["stats"]["missed_m2"] + 15.0


@pytest.mark.parametrize("k", [0, 1])
def test_round_never_starts_inside_a_corner(k):
    fp = FieldPlanner(field_world(random_field(62)), "v", PlanSettings(headland_rounds=2, allow_overlap=True), 2.97)
    ring = fp.headland_rings()[k][0]
    for c in fp.ring_plan(ring)["corners"]:
        for d in (-1.4, -0.7, 0.0, 0.7, 1.4):
            s0 = fp.ring_start(ring, c["s_in"] + d)
            line = LineString([*ring, ring[0]])
            items = fp.ring_round(ring, s0)
            first = items[0][1][0] if items[0][0] == "rand" else items[0][1][0][1][0]
            p = line.interpolate(s0)
            assert math.dist(first[:2], (p.x, p.y)) < 0.1


def test_escape_backs_out_of_a_corner():
    """Met de neus in de hoek: alleen met achteruit komt hij weg, ook als hij daar zelf al een paar cm te krap staat."""
    w = field_world([(-40, 0), (40, 0), (40, 50), (-40, 50)])
    a, goal = (38.4, 48.4, math.pi / 4), (-20.0, 10.0, math.pi)
    whole = FieldPlanner(w, "v", PlanSettings(allow_overlap=True), 2.97)
    assert not whole._fits_fp([a])
    pieces, hit = whole.escape(a, [goal])
    assert hit == 0 and [d for d, _ in pieces] == [-1, 1]
    assert pieces[0][1][0][:2] == pytest.approx(a[:2]) and pieces[-1][1][-1][:2] == pytest.approx(goal[:2], abs=0.05)
    assert FieldPlanner(w, "v", PlanSettings(), 2.97).escape(a, [goal]) == ([], None)


def test_search_never_picks_something_worse_than_the_estimate():
    w = field_world(NECK)
    first = plan_field(w, "v", {"headland_rounds": 2, "search": 0})
    best = plan_field(w, "v", {"headland_rounds": 2})
    s = best["search"]
    assert s["tried"] >= 2 and s["chosen"]
    assert best["stats"]["time_min"] <= first["stats"]["time_min"] + 0.05 or \
        best["stats"]["missed_m2"] < first["stats"]["missed_m2"]
    assert json.loads(json.dumps(plan_view(best)))["search"]["tried"] == s["tried"]


def test_field_sticking_out_of_the_world_is_cut_at_the_edge():
    w = field_world([(-60, 0), (160, 0), (160, 50), (-60, 50)])                         # wereld houdt op bij 110 + 20
    a = field_area(w, "v")
    assert a.allowed.bounds[2] <= 130.0 and any("wereldgebied" in t for t in a.warnings)
    p = plan_field(w, "v", {"headland_rounds": 2})
    assert_drivable(p)
    assert max(q[0] for sg in p["segments"] for q in sg.pts) < 130.0
    inside = field_world(L_SHAPE)
    assert not any("wereldgebied" in t for t in field_area(inside, "v").warnings)


# ---------------------------------------------------------------------------------------------------- hele boerderij
def test_auto_order_is_never_slower_than_nearest_first():
    w = make_world()
    zuid = ll_of(w, [(-80, -48), (-20, -48), (-20, -32), (-80, -32)])
    hek = Passage(ll_of(w, [(-30, -36), (-30, -26)]), 5.0, "hek", id="hek_zuid", name="Hek zuid")
    w = make_world(fields=[Field("zuid", "Zuid", zuid, "gras")], passages=[hek])
    s = {"headland_rounds": 1}
    auto, near = plan_farm(w, None, s), plan_farm(w, None, s, order="dichtstbij")
    assert sorted(auto["order"]) == sorted(near["order"]) == ["oost", "west", "zuid"]
    assert auto["stats"]["time_min"] <= near["stats"]["time_min"] + 0.01


# ---------------------------------------------------------------------------------------------------- API
def test_try_gives_figures_without_touching_the_mission(client):                       # noqa: F811
    c, _ = client
    body = {"field": "west", "settings": {"headland_rounds": 2}}
    r = c.post("/api/fieldmission/try", json=body)
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["drivable"] and t["rounds"] == 2 and t["time_min"] > 0 and t["coverage_allowed_pct"] > 95
    assert c.get("/api/fieldmission/west").status_code == 404                           # nog niets gekozen
    v = c.post("/api/fieldmission/plan", json=body).json()
    assert v["stats"]["time_min"] == t["time_min"] and v["stats"]["missed_m2"] == t["missed_m2"]
    other = c.post("/api/fieldmission/try", json={"field": "west", "settings": {"headland_rounds": 1}}).json()
    assert other["rounds"] == 1
    assert c.get("/api/fieldmission/west").json()["stats"]["time_min"] == t["time_min"]  # keuze staat nog
    assert c.post("/api/fieldmission/try", json={"field": "bestaat_niet"}).status_code == 400


def test_moving_the_start_is_not_answered_from_memory(client):                         # noqa: F811
    from openagbot_fieldsim.world.model import Pose
    c, app = client
    body = {"field": "west", "settings": {"headland_rounds": 1}}

    def begin(x, y):
        app.world.start_pose = Pose(*app.world.frame.to_latlon(x, y), 0.0)               # zoals "startplek hier"
        assert c.post("/api/fieldmission/plan", json=body).status_code == 200
        wp = c.get("/api/fieldmission/west/veldmissie.json").json()["segmenten"][0]["punten"][0]
        return app.world.frame.to_xy(wp[0], wp[1])

    a, b = begin(-88, 2), begin(-12, 58)
    assert math.dist(a, b) > 30.0
