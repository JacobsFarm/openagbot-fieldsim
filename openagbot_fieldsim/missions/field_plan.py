"""Veldmissie: het hele veld bewerken zoals een boer het doet, als één rijpad dat de robot echt kan rijden.

    1. Toegestaan gebied: perceel (BRP) min de vrije ruimte langs sloot, weg, hek, gebouw (missions/boundary.py).
    2. Kopakker: `rondjes` rondjes langs de rand, met de werktuigrand op de grens. Bolle hoeken worden afgerond met
       de draaicirkel van de robot (anders kan hij de hoek niet nemen); het stukje in de hoek blijft over en staat
       in het rapport. 0 rondjes = kopakker overslaan: dan blijft er langs de kopse kanten een strook onbewerkt
       waar de robot draait.
    3. Hart: rechte banen in de richting met de minste tijd (alle randrichtingen en elke 5 graden geprobeerd, zoals
       Fields2Cover), elk een halve werkbreedte de bewerkte kopakker in zodat er bij een schuine kopakker geen
       driehoekjes blijven staan. Bij een hoekig veld wordt het hart in vakken verdeeld (boustrophedon).
    4. Volgorde per vak: gewoon heen-en-weer of met banen overslaan (zelfde patroon als `maak_baan_volgorde` van de
       robot), de goedkoopste wint. De bochten zijn Dubins-paden met de draaicirkel van de robot: een U-bocht als
       de zijsprong groter is dan 2R, anders een peer (omega), zoals AgOpenGPS. Elke bocht moet met robot en
       werktuig binnen het toegestane gebied blijven; past hij niet, dan wordt de baan aan dat eind ingekort.
       Bij kopakker eerst draait de robot op de al bewerkte kopakker, bij kopakker laatst op de nog onbewerkte.
    5. Uitvoer: een lijst segmenten (rondje / overgang / baan / bocht) met snelheid en werktuig omhoog/omlaag
       (`to_veldmissie`), en een waypoint-route die de huidige robotsoftware al kan rijden (`to_waypoints`).
    6. "Heel veld, overlap mag" (`allow_overlap`): voor werk waarbij dubbel over een stuk rijden geen kwaad doet
       (spotspuit of camera die weet waar hij al was, maaien). De rondjes worden niet afgerond: in elke hoek steekt
       de robot in tot de rand, steekt ACHTERUIT terug en gaat de volgende kant op (Reeds-Shepp, missions/
       reeds_shepp.py). Past een bocht tussen twee banen niet (punt van het veld, smalle kopakker), dan eerst een
       K-bocht met achteruit, en pas als ook die niet past de baan inkorten. Elke manoeuvre wordt getoetst met de
       echte omtrek van de robot (neus voor de vooras, werktuig achter de achteras), zoals de geofence van de robot
       hem bewaakt. Segmenten `keren` (vooruit) en `achteruit` (met `richting: achteruit`), werktuig omhoog.
    7. "Efficient, stukjes missen mag" (`efficient`): tijd boven dekking. Een veld dat op een hals uiteenvalt deel voor
       deel afmaken (rondjes en dan de vakken erin), elk vak in zijn eigen beste richting, korte baantjes en een
       laatste baan die grotendeels dubbel ligt weglaten, en een vak of los binnenrondje overslaan als de bochten en
       de rit erheen meer tijd kosten dan het werk (`min_cell_eff_pct`). Nooit achteruit.
    8. Varianten (`search`, `plan_best`): de baanrichting komt uit een schatting (lengte plus een vaste bochttijd).
       Daarom worden de kansrijkste richtingen, en bij meer vakken ook een volgorde die vooruitkijkt, helemaal
       uitgepland en op de echte rijtijd en dekking vergeleken. Een variant wint alleen als hij beter is en (behalve
       bij `efficient`) niet meer laat liggen.
    9. Een stuk waar de robot niet kan komen of keren zonder buiten het gebied te raken, komt niet in de missie (met
       een waarschuwing). De robot weigert een missie met één onveilig stuk, dus anders is het hele veld onrijdbaar.

Alles in lokale meters (x = oost, y = noord); koersen in kompasgraden (0 = noord, met de klok mee).
"""
from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field, replace

import numpy as np
import shapely
from shapely import prepare
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union

from openagbot_fieldsim.missions.boundary import (FieldArea, edge_summary, effective_clearance, field_area,
                                                 world_obstacles)
from openagbot_fieldsim.missions.dubins import dubins_all, dubins_shortest
from openagbot_fieldsim.missions.pathfinder import PathFinder
from openagbot_fieldsim.missions.reeds_shepp import rs_all

FORMAT = "openagbot.veldmissie"
VERSION = 2            # 2: geofence, veiligheidscontrole, en (boerderijmissie) velden, doorgangen en transport


# ---------------------------------------------------------------------------------------------------- instellingen
@dataclass
class PlanSettings:
    work_width_m: float = 3.0
    overlap_m: float = 0.15                 # overlap tussen naast elkaar liggende werkgangen
    headland_rounds: int = 3                # 0 = kopakker overslaan
    headland_order: str = "eerst"           # "eerst": rondjes, dan het hart; "laatst": hart, dan de rondjes
    headland_straight: bool = True          # rondje 2 en verder recht trekken (alleen rondje 1 volgt de slingerende rand)
    headland_straighten_m: float = 1.0      # zoveel mag een bochtje in de rand uit de rechte lijn liggen
    round_direction: str = "rechts"         # "rechts" = met de klok mee (veld rechts van de robot), "links" = tegen
    swath_heading_deg: float | None = None  # kompaskoers van de banen; None = de beste uitrekenen
    order: str = "auto"                     # "auto", "heen_en_weer", "overslaan_1", "overslaan_2", ...
    turn_radius_m: float | None = None      # None = uit de robot (wielbasis, stuurhoek) x turn_margin
    turn_margin: float = 1.15
    robot_half_width_m: float = 0.6         # buitenkant wielen vanaf het midden
    # Breedte van de machine onderweg (rijpaden, doorgangen, transport door een veld). Los van de werkbreedte: een
    # camera of spuitboom die 3 m bestrijkt maakt de robot niet 3 m breed. None = de robot zelf (2 x robot_half_width_m).
    transport_width_m: float | None = None
    clearance: dict = field(default_factory=dict)   # vrije ruimte per soort; leeg = boerderij-instelling/standaard
    date: str | None = None                 # datum van de missie (jjjj-mm-dd) voor nesten in hun periode; None = vandaag
    dike_mode: str | None = None            # dijken: None = per dijk, of ontwijken | negeren | doorgang
    transport_speed_kmh: float = 3.0        # boerderijmissie: rijden tussen de velden
    # Routekeuze onderweg: "verhard" = liefst verharding en erf, dwars door een veld alleen als het echt korter is;
    # "kortst" = de kortste weg (zie missions/farm_route.py, SURFACE_COST)
    route_pref: str = "verhard"
    border_min_m: float = 0.2               # altijd minstens zo ver binnen de BRP-lijn
    speed_kmh: float = 3.0                  # werksnelheid op de banen
    headland_speed_kmh: float | None = None  # rondjes; None = speed_kmh
    turn_speed_kmh: float = 2.0
    swath_extend_m: float | None = None     # banen zoveel de bewerkte kopakker in; None = halve werkbreedte
    point_step_m: float = 0.5               # afstand tussen de punten in bochten en rondjes
    min_swath_m: float = 2.0                # kortere stukjes baan vallen weg
    # De laatste baan past meestal niet precies en schuift dan over zijn buurbaan. Overlapt hij meer dan dit (% van de
    # werkbreedte), dan vervalt hij en blijft de smalle strook aan de slootkant liggen. 100 = altijd die baan rijden.
    max_swath_overlap_pct: float = 100.0
    # Heel veld, overlap mag: hoeken insteken en achteruit terugsteken, K-bochten in punten (zie 6. bovenaan)
    allow_overlap: bool = False
    reverse_speed_kmh: float = 1.5          # achteruit in een manoeuvre
    corner_min_deg: float = 40.0            # vanaf deze knik in de rand steekt hij de hoek in (anders: gewoon volgen)
    cusp_cost_m: float = 4.0                # een keer van rijrichting wisselen telt als zoveel meter rijden
    # Efficient, stukjes missen mag (zie 7. bovenaan): tijd boven dekking. Niet samen met allow_overlap (dat wint).
    efficient: bool = False
    min_cell_eff_pct: float = 50.0          # een vak (of binnenrondje) waar minder dan dit % van de rijtijd werk is: overslaan
    # Zoveel andere baanrichtingen helemaal uitplannen naast de geschatte beste; de beste echte route wint (zie 8.).
    # 0 = alleen de geschatte beste (sneller plannen).
    search: int = 3

    @classmethod
    def from_dict(cls, d: dict | None) -> "PlanSettings":
        d = dict(d or {})
        known = {k for k in cls.__dataclass_fields__}
        s = cls(**{k: v for k, v in d.items() if k in known and k != "clearance"})
        if d.get("clearance"):
            s.clearance = {k: float(v) for k, v in d["clearance"].items() if v is not None}
        return s


def robot_turn_radius(wheelbase_m: float, track_width_m: float, max_wheel_angle_deg: float) -> float:
    """Kleinste draaicirkel van het midden van de achteras (regelpunt van de robot) bij Ackermann.

    De robot begrenst het BINNENSTE voorwiel op max_angle_degrees (vehicle_controller._max_center_angle), dus het
    midden van de achteras draait om een cirkel van L / tan(max) + spoor / 2.
    """
    return wheelbase_m / math.tan(math.radians(max_wheel_angle_deg)) + track_width_m / 2.0


# ---------------------------------------------------------------------------------------------------- hulp
def _compass(theta: float) -> float:
    return (90.0 - math.degrees(theta)) % 360.0


def _theta(compass_deg: float) -> float:
    return math.radians(90.0 - compass_deg)


def _parts(g, min_area: float = 1.0) -> list[Polygon]:
    if g is None or g.is_empty:
        return []
    polys = list(g.geoms) if hasattr(g, "geoms") else [g]
    return sorted([p for p in polys if isinstance(p, Polygon) and p.area >= min_area], key=lambda p: -p.area)


def _ring_coords(poly: Polygon, clockwise: bool) -> list[tuple[float, float]]:
    pts = list(poly.exterior.coords)[:-1]
    s = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))
    ccw = s > 0
    if ccw == clockwise:
        pts = pts[::-1]
    return pts


def _ring_poses(ring: LineString, ss) -> list[tuple[float, float, float]]:
    """Standen (x, y, theta) op booglengtes `ss` van een gesloten ring, in één keer uitgerekend."""
    L = ring.length
    ss = np.asarray(ss, dtype=float)
    p = shapely.get_coordinates(shapely.line_interpolate_point(ring, np.mod(ss, L)))
    q = shapely.get_coordinates(shapely.line_interpolate_point(ring, np.mod(ss + 0.3, L)))
    th = np.arctan2(q[:, 1] - p[:, 1], q[:, 0] - p[:, 0])
    return list(zip(p[:, 0].tolist(), p[:, 1].tolist(), th.tolist()))


def _resample_closed(pts, start_s: float, step: float) -> list[tuple[float, float, float]]:
    """Gesloten ring vanaf booglengte start_s één keer rond, punten om `step` m, met theta."""
    ring = LineString(pts + [pts[0]])
    n = max(8, int(math.ceil(ring.length / step)))
    return _ring_poses(ring, start_s + ring.length * np.arange(n + 1) / n)


def _pose_on_ring(pts, s: float):
    return _ring_poses(LineString(pts + [pts[0]]), [s])[0]


def _ring_arc(pts, s0: float, s1: float, step: float):
    """Stuk ring van s0 naar s1 in rijrichting (s1 > s0 na modulo), met theta."""
    ring = LineString(pts + [pts[0]])
    span = (s1 - s0) % ring.length
    n = max(2, int(math.ceil(span / step)))
    return _ring_poses(ring, s0 + span * np.arange(n + 1) / n)


def maak_baan_volgorde(aantal_banen: int, banen_overslaan: int = 1) -> list[int]:
    """Zelfde patroon als app/services/ab_navigator.maak_baan_volgorde van de robot."""
    stap = max(1, int(banen_overslaan) + 1)
    volgorde = []
    for start in range(stap):
        laag = list(range(start, aantal_banen, stap))
        if start % 2 == 1:
            laag.reverse()
        volgorde.extend(laag)
    return volgorde


# ---------------------------------------------------------------------------------------------------- planner
@dataclass
class Segment:
    type: str                   # rondje | overgang | baan | bocht | keren | achteruit | aanrijden
    label: str
    implement: str              # omlaag | omhoog
    speed_kmh: float
    pts: list                   # [(x, y, theta), ...]
    ok: bool = True             # binnen het toegestane gebied en door de veiligheidscontrole?
    meta: dict = field(default_factory=dict)    # veld, doorgang (boerderijmissie), reden als ok False is

    @property
    def length(self) -> float:
        return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(self.pts, self.pts[1:]))


class FieldPlanner:
    def __init__(self, world, field_id: str, settings: PlanSettings, turn_radius_m: float,
                 start_xy: tuple[float, float] | None = None, vehicle=None):
        self.world = world
        self.field_id = field_id
        self.vehicle = vehicle
        self.min_swath_user = float(settings.min_swath_m)
        if settings.efficient and not settings.allow_overlap:
            # Korte baantjes kosten een hele bocht voor een paar meter werk; een laatste baan die bijna helemaal over
            # zijn buurman valt ook. Liever die strook laten liggen.
            settings = replace(settings,
                               min_swath_m=max(float(settings.min_swath_m), math.pi * turn_radius_m + settings.work_width_m),
                               max_swath_overlap_pct=min(float(settings.max_swath_overlap_pct), 50.0))
        elif settings.efficient:
            settings = replace(settings, efficient=False)
        self.s = settings
        self.R = turn_radius_m
        self.start_xy = start_xy
        self.warnings: list[str] = []
        self.w = settings.work_width_m
        self.w_eff = max(0.1, settings.work_width_m - settings.overlap_m)
        self.half = max(settings.work_width_m / 2.0, settings.robot_half_width_m)   # buitenkant robot/werktuig
        settings.clearance = effective_clearance(world, settings.clearance)    # volledig, zo komt het in de uitvoer
        self.area: FieldArea = field_area(world, field_id, settings.clearance, settings.border_min_m,
                                          date=settings.date, mission_dike_mode=settings.dike_mode)
        self.warnings += self.area.warnings
        self.allowed = self.area.allowed                  # werkgebied: rondjes, banen, cijfers
        self.full = self.area.full if self.area.full is not None else self.allowed    # + niet-bewerken-zones
        self._straight = None
        # Waar het regelpunt mag komen: robot en werktuig binnen het rijgebied (dus ook keren in een niet-bewerken-zone)
        self.drive = self.full.buffer(-(self.half - 0.05), join_style="mitre")
        if self.full is not self.allowed:
            # Een uitgesneden zone geeft nieuwe scherpe hoeken: de mitre-krimp van het grotere rijgebied kan daar net
            # krapper uitvallen dan die van het werkgebied, waar rondje 1 op ligt. Wat in het werkgebied past, past.
            self.drive = unary_union([self.drive, self.allowed.buffer(-(self.half - 0.05), join_style="mitre")])
        self.edge = self._headland_edge()                 # rand waar de kopakker langs loopt
        self.crop = None                                  # nog niet bewerkt gewas (voor overgangen)
        self._fit_cache: dict = {}
        self.drive_ok = self.drive.buffer(0.1)            # 10 cm speling: rondje 1 ligt precies op de rand
        prepare(self.drive_ok)
        self.allowed_ok = self.allowed.buffer(0.05)
        prepare(self.allowed_ok)
        # Omtrek van de robot zoals de geofence van OpenAgbot hem bewaakt (geofence.py: neus 25 cm voor de vooras,
        # 25 cm achter de achteras, spoor / 2 + 15 cm opzij, werktuig 0,6 m achter de achteras). Alleen gebruikt bij
        # manoeuvres met achteruit: daar komt de neus of de achterkant tot vlak bij de rand.
        wb, tw = (1.2, 1.0) if vehicle is None else (vehicle.wheelbase_m, vehicle.track_width_m)
        side = tw / 2.0 + 0.15
        # Het werktuig als balk dwars op de rijrichting, zowel op het regelpunt (zo rekent de planner de dekking) als
        # 0,6 m erachter (waar het op de robot hangt). Een balk mag in de lengterichting tot vlak bij de rand: zo
        # komt hij achteruit tot in de hoek, wat met de schijf van het rijgebied (`drive`) niet kan.
        # Zijdelings ligt de werktuigrand in een rondje bewust precies op de grens, en een rechte manoeuvre langs een
        # licht golvende slootkant wijkt daar een paar cm van af: zijdelings 15 cm speling (de geofence van de robot
        # geeft buiten het veld van de missie 30 cm, en kijkt alleen in de rijrichting een remweg verder).
        bar = [k / 4.0 * (self.half - 0.2) for k in range(-4, 5)]
        self._fp_local = [(wb + 0.25, -side), (wb + 0.25, side), (wb + 0.25, 0.0), (-0.25, -side), (-0.25, side),
                          (wb / 2.0, -side), (wb / 2.0, side)]
        self._fp_local += [(0.0, r) for r in bar] + [(-0.6, r) for r in bar]
        self._fp_arr = np.array(self._fp_local)
        # 5 cm binnen de rand: de geofence van de robot kijkt nog een remweg (min. 0,3 m) verder, en de slootzone
        # begint 0,3 m (plan_margin) buiten het toegestane gebied
        self.full_fp = self.full.buffer(-0.05)
        prepare(self.full_fp)
        self.finder = PathFinder(self.drive_ok, turn_radius_m, settings.point_step_m)
        self._route_cache: dict = {}
        self._connect_cache: dict = {}
        self._swept_cache: dict = {}
        self._rs_cache: dict = {}
        self._ring_cache: dict = {}
        self._soft_rings: set = set()                     # rondjes die (heel veld) toch afgerond gereden worden
        self.skipped: list[str] = []                      # efficient: overgeslagen vakken en binnenrondjes
        self.unreachable: list[str] = []                  # niet te bereiken zonder buiten het gebied te komen
        self._base_warnings = list(self.warnings)
        self._rings_memo = None
        self._cells_memo: dict = {}                       # baanrichting -> vakken
        self._heading_scores: list[tuple[float, float]] = []   # (geschatte kosten, richting), beste eerst

    # ------------------------------------------------------------------ kopakker
    def _headland_edge(self):
        """Het werkgebied zonder de gaten van verboden gebieden. Een verboden gebied midden in het veld is geen
        veldrand: de kopakker loopt er niet omheen, de banen stoppen ervoor."""
        if not self.allowed.interiors:
            return self.allowed
        banned = [o.geom for o in world_obstacles(self.world, self.area.field_poly, date=self.s.date,
                                                  mission_dike_mode=self.s.dike_mode) if o.kind == "verboden"]
        if not banned:
            return self.allowed
        banned = unary_union(banned)
        keep = [r for r in self.allowed.interiors if not Polygon(r).intersects(banned)]
        if len(keep) == len(self.allowed.interiors):
            return self.allowed
        return Polygon(self.allowed.exterior, keep)

    def headland_rings(self) -> list[list[list[tuple[float, float]]]]:
        """Per rondje k de ringen (meer dan een als het veld op een smalle hals in delen uiteenvalt)."""
        rings = []
        cw = self.s.round_direction != "links"
        min_area = 4.0 * self.R * self.R
        for k in range(max(0, int(self.s.headland_rounds))):
            off = self.half + k * self.w_eff
            # Rondje 1 volgt de echte rand; vanaf rondje 2 de rechtgetrokken rand, zodat een bochtje langs de sloot
            # maar door één werkgang loopt en niet door alle rondjes
            base = self.edge if k == 0 else self.straight_edge()
            g = None
            eroded = base.buffer(-(off + self.R), join_style="round")
            if not eroded.is_empty:
                g = eroded.buffer(self.R, join_style="round").intersection(
                    base.buffer(-off + 0.01, join_style="mitre"))
                if base is not self.allowed:
                    g = g.intersection(self.allowed.buffer(-(self.half - 0.02), join_style="mitre"))
            if self.s.allow_overlap and g is not None and not g.is_empty:
                # Scherpe hoeken: daar steekt de robot in en achteruit terug (ring_plan). Alleen de hoekpunten die het
                # afronden wegsnijdt komen terug, geen lange smalle gangen (strook buiten een hek rondom, een sloot
                # die diep het veld in steekt): daar zou hij in vast komen te zitten.
                sharp = base.buffer(-off, join_style="mitre", mitre_limit=3.0)
                if base is not self.allowed:
                    sharp = sharp.intersection(self.allowed.buffer(-(self.half - 0.02), join_style="mitre"))
                tips = []
                for piece in _parts(sharp.difference(g.buffer(0.01)), 0.01):
                    r = piece.minimum_rotated_rectangle
                    cs = list(r.exterior.coords) if hasattr(r, "exterior") else []
                    longest = max((math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(cs, cs[1:])), default=0.0)
                    if longest <= 5.0 * self.R:
                        tips.append(piece.buffer(0.02, join_style="mitre"))
                if tips:
                    g = unary_union([g, *tips]).intersection(sharp)
            parts = _parts(g, min_area)
            if self.s.allow_overlap and len(parts) > 1:
                # Een smalle gang die als ring om de rest ligt (strook tussen perceelsrand en een hek rondom): daar kom
                # je niet uit zonder over het hek te rijden. De afgeronde rondjes vallen daar vanzelf weg, de scherpe
                # niet.
                keep = [p for p in parts if not any(q is not p and Polygon(p.exterior).contains(q.representative_point())
                                                   for q in parts)]
                if len(keep) < len(parts):
                    if k == 0:
                        self.warnings.append("smalle strook rondom buiten een hek of obstakel overgeslagen: daar kan "
                                             "hij niet in of uit zonder erover te rijden")
                    parts = keep
            if not parts:
                self.warnings.append(f"maar {k} van de {self.s.headland_rounds} rondjes passen in dit veld")
                break
            coords = [_ring_coords(self._simple(g), clockwise=cw) for g in parts]
            rings.append([self._drivable_ring(r, cw) for r in coords] if self.s.allow_overlap else coords)
        return rings

    def _simple(self, g):
        """Ring met minder punten; bij heel veld grover (minder knikjes), maar alleen als hij dan nog binnen past."""
        for tol in ((0.15, 0.1) if self.s.allow_overlap else ()):
            r = g.simplify(tol)
            if self.drive_ok.contains(r.exterior):
                return r
        return g.simplify(0.05)

    def _drivable_ring(self, ring, clockwise: bool):
        """Een scherp rondje waarvan een hoek ook met achteruit niet past, wordt een afgerond rondje (zoals zonder
        overlap): liever een hoekje laten liggen dan een missie die de robot weigert."""
        if all(item[2] for item in self.ring_round(ring, self.ring_start(ring, 0.0))):
            return ring
        for inset in (0.0, 0.05, 0.1, 0.2):                      # de ring zelf ligt soms een paar cm te krap
            parts = _parts(Polygon(ring).buffer(-self.R - inset, join_style="round")
                           .buffer(self.R, join_style="round"), 4.0 * self.R * self.R)
            if not parts:
                break
            soft = _ring_coords(max(parts, key=lambda g: g.area).simplify(0.05), clockwise=clockwise)
            if self._fits([*soft, soft[0]]):
                self._soft_rings.add(tuple(soft))
                return soft
        return ring

    def straight_edge(self):
        """De rand van het werkgebied met de kleine bochten eruit (rechte stukken tussen de echte hoeken).

        Ligt nergens binnen de echte rand en hooguit `headland_straighten_m` erbuiten: een recht rondje overlapt het
        slingerende rondje ernaast dus hooguit zoveel, en laat nooit een strook liggen."""
        if self._straight is None:
            t = min(float(self.s.headland_straighten_m), 0.35 * self.w_eff) if self.s.headland_straight else 0.0
            g = self.edge
            if t > 0.05:
                g = self.edge.buffer(t / 2.0, join_style="mitre", mitre_limit=2.0).simplify(t / 2.0)
                if not g.is_valid:
                    g = g.buffer(0)
                g = _parts(g)[0] if _parts(g) else self.edge
            self._straight = g
        return self._straight

    def travel_rings(self):
        """Zonder kopakkerrondjes: een rijring op een halve breedte van de rand, alleen om tussen vakken te rijden."""
        if getattr(self, "_travel_rings", None) is not None:
            return self._travel_rings
        cw = self.s.round_direction != "links"
        eroded = self.edge.buffer(-(self.half + self.R), join_style="round")
        parts = _parts(eroded.buffer(self.R, join_style="round").intersection(
            self.allowed.buffer(-self.half + 0.01, join_style="mitre")) if not eroded.is_empty else None,
            4.0 * self.R * self.R)
        self._travel_rings = [_ring_coords(g.simplify(0.05), clockwise=cw) for g in parts] or None
        return self._travel_rings

    # ------------------------------------------------------------------ hart: banen
    def core_region(self, n_rounds: int):
        """Het hart (kan uit meer delen bestaan): Polygon, MultiPolygon of None."""
        if n_rounds > 0:
            worked = self.half + (n_rounds - 1) * self.w_eff + self.w / 2.0     # binnenrand bewerkte kopakker
            base = self.edge if n_rounds == 1 else self.straight_edge()         # zelfde rand als het binnenste rondje
            g = base.buffer(-(worked - self.s.overlap_m), join_style="mitre").intersection(
                self.allowed.buffer(-self.half, join_style="mitre"))
        else:
            g = self.allowed.buffer(-(self.half - self.w / 2.0), join_style="mitre")
        parts = _parts(g, self.w * self.s.min_swath_m * 2.0)
        if not parts:
            return None
        return parts[0] if len(parts) == 1 else MultiPolygon(parts)

    def _footprint_ok(self, a, b) -> bool:
        return LineString([a, b]).buffer(self.w / 2.0, cap_style="flat").within(self.allowed_ok)

    def _trim_footprint(self, a, b, step: float = 0.25):
        """Baaneinden inkorten tot het hele werktuig (ook de hoeken bij een schuine rand) binnen de grens valt."""
        if self._footprint_ok(a, b):
            return a, b
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        for end in (0, 1):
            cut = 0.0
            while cut < 3.0 * self.w and L - cut > self.s.min_swath_m:
                tip = a if end == 0 else b
                other = b if end == 0 else a
                piece = LineString([tip, _towards(tip, other, min(L - 0.1, self.w))])
                if piece.buffer(self.w / 2.0, cap_style="flat").within(self.allowed_ok):
                    break
                tip = _towards(tip, other, step)
                if end == 0:
                    a = tip
                else:
                    b = tip
                cut += step
                L = math.hypot(b[0] - a[0], b[1] - a[1])
        return a, b

    def _lines(self, region: Polygon, clip: Polygon, heading_deg: float, trim: bool = False,
               min_len: float | None = None):
        """Banen in kompasrichting heading_deg: [(v_index, [(x0,y0), (x1,y1)]), ...] (A->B in de rijrichting)."""
        min_len = self.s.min_swath_m if min_len is None else min_len
        th = _theta(heading_deg)
        ux, uy = math.cos(th), math.sin(th)
        vx, vy = -uy, ux                       # links van de rijrichting
        cs = [c for part in _parts(region) for c in part.exterior.coords]
        vs = [x * vx + y * vy for x, y in cs]
        us = [x * ux + y * uy for x, y in cs]
        v0, v1 = min(vs), max(vs)
        u0, u1 = min(us) - 5.0, max(us) + 5.0
        span = v1 - v0
        if span < self.w * 0.5:
            return []
        n = max(1, int(math.ceil((span - self.w) / self.w_eff - 1e-6)) + 1)
        from_high = False                       # banen vanaf de v1-kant leggen (de rest-strook komt dan bij v0)
        if n > 2 and self.s.max_swath_overlap_pct < 100.0:
            step_last = (span - self.w) - (n - 2) * self.w_eff          # afstand van de laatste baan tot zijn buur
            overlap_pct = 100.0 * (self.w - step_last) / self.w
            limit = max(float(self.s.max_swath_overlap_pct), 100.0 * self.s.overlap_m / self.w)   # gewone overlap mag
            if overlap_pct > limit + 1e-6:
                n -= 1
                wv = self._water_v(vx, vy)
                from_high = wv is not None and wv - v0 < v1 - wv       # sloot aan de v0-kant: daar de strook
        out = []
        for i in range(n):
            if n == 1:
                v = (v0 + v1) / 2.0
            elif from_high:
                v = v1 - self.w / 2.0 - (n - 1 - i) * self.w_eff
            else:
                v = min(v0 + self.w / 2.0 + i * self.w_eff, v1 - self.w / 2.0)
            line = LineString([(u0 * ux + v * vx, u0 * uy + v * vy), (u1 * ux + v * vx, u1 * uy + v * vy)])
            hit = line.intersection(clip)
            parts = [hit] if isinstance(hit, LineString) else list(getattr(hit, "geoms", []))
            for p in parts:
                if isinstance(p, LineString) and p.length >= min_len:
                    a, b = p.coords[0], p.coords[-1]
                    if (b[0] - a[0]) * ux + (b[1] - a[1]) * uy < 0:
                        a, b = b, a
                    if trim:
                        a, b = self._trim_footprint(a, b)
                        if math.hypot(b[0] - a[0], b[1] - a[1]) < min_len:
                            continue
                    out.append((i, [a, b]))
        return out

    def _water_v(self, vx: float, vy: float):
        """Gemiddelde dwarspositie (v) van de slootranden van het veld, gewogen naar lengte; None = geen sloot."""
        tot = s = 0.0
        for p in self.area.pieces:
            if p.kind != "water" or p.length_m <= 0:
                continue
            for a, b in zip(p.pts, p.pts[1:]):
                L = math.hypot(b[0] - a[0], b[1] - a[1])
                s += L * ((a[0] + b[0]) / 2.0 * vx + (a[1] + b[1]) / 2.0 * vy)
                tot += L
        return s / tot if tot > 0 else None

    def _clip_region(self, core: Polygon, n_rounds: int) -> Polygon:
        ext = self.w / 2.0 if self.s.swath_extend_m is None else self.s.swath_extend_m
        if n_rounds == 0:
            return core.intersection(self.drive)          # middenlijn op een halve breedte van de rand
        # 1 cm binnen drive_ok: een baaneinde precies op de rand keurt _fits door afronding af
        return core.buffer(ext, join_style="mitre").intersection(self.drive.buffer(0.09))

    def best_heading(self, core: Polygon, n_rounds: int) -> float:
        if self.s.swath_heading_deg is not None:
            return float(self.s.swath_heading_deg) % 180.0
        clip = self._clip_region(core, n_rounds)
        cands = set(float(a) for a in range(0, 180, 5))
        for part in _parts(core.simplify(1.0)):
            cs = list(part.exterior.coords)
            for a, b in zip(cs, cs[1:]):
                if math.hypot(b[0] - a[0], b[1] - a[1]) > 10.0:
                    cands.add(round(_compass(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0, 2))
        v_work = self.s.speed_kmh / 3.6
        v_turn = self.s.turn_speed_kmh / 3.6
        t_turn = (math.pi * self.R + 2.0 * self.w) / v_turn
        # Efficient: elk extra vak kost een rit erheen (geschat: twee bochten; vakken liggen meestal naast elkaar)
        t_cell = 2.0 * t_turn if self.s.efficient else 0.0
        best = None
        scored = []
        for h in sorted(cands):
            lines = self._lines(core, clip, h)
            if not lines:
                continue
            L = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for _, (a, b) in lines)
            cost = L / v_work + len(lines) * t_turn
            if t_cell:
                cost += (len(self.cells(lines)) - 1) * t_cell
                L = self._covered(lines, core) / self.w_eff       # wat er echt van het hart bewerkt wordt
            scored.append((cost, L, h))
        if self.s.efficient and scored:
            # Minder banen is niet vanzelf beter: wat een richting laat liggen telt als werktijd x 100/min_cell_eff_pct,
            # dezelfde afweging als bij het overslaan van een vak
            lam = 100.0 / max(1.0, self.s.min_cell_eff_pct)
            L_ref = max(L for _, L, _ in scored)
            scored = [(c + lam * (L_ref - L) / v_work, L, h) for c, L, h in scored]
        self._heading_scores = sorted((c, h) for c, _, h in scored)
        for cost, _, h in scored:
            if best is None or cost < best[0] - 1e-6:
                best = (cost, h)
        if best is None:
            raise ValueError("geen banen te leggen in het hart van het veld")
        return best[1]

    def _covered(self, swaths, region) -> float:
        """Oppervlak van `region` dat deze banen bewerken."""
        segs = [sw[1] if isinstance(sw[0], int) else sw for sw in swaths]
        if not segs:
            return 0.0
        return shapely.union_all([LineString(sw).buffer(self.w / 2.0, cap_style="flat") for sw in segs]).intersection(
            region).area

    def relay_cells(self, cells, core, n_rounds: int, heading: float):
        """Efficient: elk vak in zijn eigen beste richting. Een pootje aan een lang veld krijgt zo een paar lange banen
        in de lengte in plaats van veel korte dwars, met bij elke baan een bocht."""
        v_work = self.s.speed_kmh / 3.6
        t_turn = (math.pi * self.R + 2.0 * self.w) / (self.s.turn_speed_kmh / 3.6)
        lam = 100.0 / max(1.0, self.s.min_cell_eff_pct)
        out = []
        for cell in cells:
            strips = unary_union([LineString(sw).buffer(self.w / 2.0, cap_style="flat") for sw in cell])
            parts = _parts(strips.buffer(0.3, join_style="mitre").buffer(-0.3, join_style="mitre").intersection(core))
            if len(parts) != 1:
                out.extend(self.cells([(i, sw) for i, sw in enumerate(cell)
                                       if math.dist(sw[0], sw[1]) >= self.s.min_swath_m]))
                continue
            reg = parts[0]
            A = reg.area

            def side_gap(c):
                # heen-en-weer: de bochten liggen om en om aan de B- en de A-kant; liggen de baaneinden ver uit
                # elkaar, dan is de 'bocht' eigenlijk een rit langs het vak
                gaps = []
                for first in (1, 0):
                    g = 0.0
                    for j in range(len(c) - 1):
                        e = (first + j) % 2
                        g += max(0.0, math.dist(c[j][e], c[j + 1][e]) - 2.0 * self.w)
                    gaps.append(g)
                return min(gaps)

            def J(cc):
                L = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for c in cc for a, b in c)
                n = sum(len(c) - 1 for c in cc)
                gap = sum(side_gap(c) for c in cc) / (self.s.turn_speed_kmh / 3.6)
                cov = self._covered([sw for c in cc for sw in c], reg)
                return L / v_work + n * t_turn + gap + 2.0 * (len(cc) - 1) * t_turn + \
                    lam * max(0.0, A - cov) / self.w_eff / v_work

            best = None
            clip = self._clip_region(reg, n_rounds)
            cands = set(float(a) for a in range(0, 180, 5)) | {heading}
            cs = list(reg.simplify(1.0).exterior.coords) if reg.geom_type == "Polygon" else []
            for a, b in zip(cs, cs[1:]):
                if math.hypot(b[0] - a[0], b[1] - a[1]) > 5.0:
                    cands.add(round(_compass(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0, 2))
            for h in sorted(cands):
                cc = self.cells(self._lines(reg, clip, h, trim=True))
                if not cc or len(cc) > 3:
                    continue
                j = J(cc) * (0.9 if h == heading else 1.0)      # liever de richting van de rest, tenzij duidelijk beter
                if best is None or j < best[0]:
                    best = (j, cc)
            if best is not None:
                out.extend(best[1])
        return out

    @staticmethod
    def cells(lines) -> list[list[list]]:
        """Banen in vakken: opeenvolgende banen waarvan de stukken één-op-één overlappen (boustrophedon)."""
        by_i: dict[int, list] = {}
        for i, seg in lines:
            by_i.setdefault(i, []).append(seg)
        cells: list[list[list]] = []
        open_cells: list[tuple[int, list]] = []       # (cel-index, laatste segment)

        def rng(seg, u):
            a, b = seg
            return a[0] * u[0] + a[1] * u[1], b[0] * u[0] + b[1] * u[1]

        if not by_i:
            return []
        a, b = lines[0][1]
        L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        u = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
        for i in sorted(by_i):
            segs = sorted(by_i[i], key=lambda s: rng(s, u)[0])
            new_open = []
            used = set()
            for seg in segs:
                s0, s1 = rng(seg, u)
                match = [(ci, last) for ci, last in open_cells if min(s1, rng(last, u)[1]) - max(s0, rng(last, u)[0]) > 0]
                if len(match) == 1 and match[0][0] not in used:
                    ci, last = match[0]
                    l0, l1 = rng(last, u)
                    back = [sg for sg in segs if min(rng(sg, u)[1], l1) - max(rng(sg, u)[0], l0) > 0]
                    if len(back) == 1:
                        cells[ci].append(seg)
                        new_open.append((ci, seg))
                        used.add(ci)
                        continue
                cells.append([seg])
                new_open.append((len(cells) - 1, seg))
            open_cells = new_open
        return cells

    # ------------------------------------------------------------------ verbindingen
    def _fits(self, pts) -> bool:
        return self.drive_ok.contains(LineString([(p[0], p[1]) for p in pts]))

    def _first_fit(self, paths, step: float):
        """Het eerste Dubins-pad dat binnen het rijgebied blijft: (pad, punten) of (None, None). Eerst een paar losse
        punten: de meeste paden die niet passen vallen daar al af, zonder het hele pad uit te tekenen."""
        for p in paths:
            if p.length > 10.0:
                rough = np.array(p.sample(4.0 * step))
                if not shapely.contains_xy(self.drive_ok, rough[:, 0], rough[:, 1]).all():
                    continue
            pts = p.sample(step)
            if self._fits(pts):
                return p, pts
        return None, None

    def connect(self, a, b, max_len: float = math.inf):
        """Dubins van stand a naar stand b; (punten, past) - de kortste die binnen het rijgebied blijft. Langer dan
        `max_len` telt niet mee."""
        key = (*(round(v, 3) for v in a[:3]), *(round(v, 3) for v in b[:3]))
        hit = self._connect_cache.get(key)
        if hit is None:
            paths = dubins_all(a, b, self.R)
            if not paths:
                return [a, b], False
            _, pts = self._first_fit([p for p in paths if p.length <= max_len], self.s.point_step_m)
            if pts is None and paths[-1].length > max_len:
                return [a, b], False                             # niet onthouden: zonder grens past er misschien wel een
            hit = self._connect_cache[key] = (pts, True) if pts is not None else \
                (paths[0].sample(self.s.point_step_m), False)
        return list(hit[0]), hit[1]

    def turn(self, end_pose, start_pose):
        pts, ok = self.connect(end_pose, start_pose)
        return pts, ok

    # ------------------------------------------------------------------ met achteruit (allow_overlap)
    def _fits_fp(self, pts) -> bool:
        """De hele omtrek van robot en werktuig (balk) binnen het veld, op elk punt van het pad."""
        P = np.asarray(pts, dtype=float).reshape(-1, 3)
        # Eerst grof (begin, eind en om de zes punten): de meeste manoeuvres die niet passen vallen daar al af
        for part in ((P[::6], P[-1:]) if len(P) > 12 else ()):
            if not self._fp_inside(part):
                return False
        return self._fp_inside(P)

    def _fp_inside(self, P) -> bool:
        c, s = np.cos(P[:, 2:3]), np.sin(P[:, 2:3])
        f, r = self._fp_arr[:, 0], self._fp_arr[:, 1]            # f vooruit, r naar links
        return bool(shapely.contains_xy(self.full_fp, P[:, 0:1] + f * c - r * s, P[:, 1:2] + f * s + r * c).all())

    def _fp_poly(self, p):
        """Omtrek van robot en werktuig (balk) in stand p, als veelhoek."""
        x, y, th = p
        c, s = math.cos(th), math.sin(th)
        body = [(f, r) for f, r in self._fp_local[:5] if r != 0.0]
        body = [body[0], body[1], body[3], body[2]]            # neus links/rechts, achter rechts/links
        ring = [(x + f * c - r * s, y + f * s + r * c) for f, r in body]
        bars = [LineString([(x + f * c - r * s, y + f * s + r * c) for r in (-self.half, self.half)])
                for f in (0.0, -0.6)]
        return unary_union([Polygon(ring)] + [b.buffer(0.02) for b in bars])

    def swept(self, pts):
        """Bestreken vlak van een stuk route met de echte omtrek: de werkstrook (vlakke einden) plus de omtrek op de
        punten (bij lange stukken om de paar meter)."""
        key = tuple((round(p[0], 3), round(p[1], 3)) for p in pts)     # rondjes zijn in elke variant hetzelfde
        if key in self._swept_cache:
            return self._swept_cache[key]
        line = LineString([(p[0], p[1]) for p in pts])
        polys = [line.buffer(self.half, cap_style="flat", join_style="round")] if line.length > 0.05 else []
        every = 1 if len(pts) <= 80 else max(1, len(pts) // 40)
        idx = sorted(set(list(range(0, len(pts), every)) + [len(pts) - 1]))
        polys += [self._fp_poly(pts[i]) for i in idx]
        self._swept_cache[key] = unary_union(polys)
        return self._swept_cache[key]

    def rs_connect(self, a, b, max_checks: int = 30):
        """Van stand a naar stand b met vooruit EN achteruit (Reeds-Shepp): de goedkoopste die past (achteruit telt
        1,5 keer, elke keer van richting wisselen `cusp_cost_m`). Geeft ([(richting, punten), ...], past)."""
        key = (round(a[0], 2), round(a[1], 2), round(a[2], 3), round(b[0], 2), round(b[1], 2), round(b[2], 3))
        if key in self._rs_cache:
            return self._rs_cache[key]
        res = None
        if self._fits_fp([a]) and self._fits_fp([b]):
            step = self.s.point_step_m
            cusp = self.s.cusp_cost_m
            # (kosten, maker van de stukken): de punten pas uitrekenen als hij aan de beurt is
            cands = [(p.length + 0.5 * p.reverse_length + cusp * p.cusps, lambda p=p: p.pieces(step))
                     for p in rs_all(a, b, self.R)]
            # 'Insteken en terugsteken' zoals een boer het doet: achteruit terug (u), vooruit de bocht om tot voorbij
            # het begin van de volgende kant (v), en achteruit dat begin in. Zo komt ook die kant tot in de hoek.
            # (Geen Reeds-Shepp-woord: dat begint en eindigt nooit met recht achteruit.)
            R = self.R
            for u in (0.0, 0.5 * R, R, 1.5 * R, 2.0 * R, 3.0 * R):
                pa = (a[0] - u * math.cos(a[2]), a[1] - u * math.sin(a[2]), a[2])
                for v in (0.0, 0.5 * R, R, 1.5 * R, 2.0 * R, 3.0 * R):
                    if u == 0.0 and v == 0.0:
                        continue                                # = gewoon Dubins, die is al geprobeerd
                    pc = (b[0] + v * math.cos(b[2]), b[1] + v * math.sin(b[2]), b[2])
                    for dp in dubins_all(pa, pc, R)[:2]:
                        def make(pa=pa, pc=pc, dp=dp, back=u > 0, end=v > 0):
                            pieces = [(-1, _straight(a, pa, step))] if back else []
                            pieces.append((1, dp.sample(step)))
                            return pieces + [(-1, _straight(pc, b, step))] if end else pieces
                        cands.append((1.5 * (u + v) + dp.length + cusp * ((u > 0) + (v > 0)), make))
            cands.sort(key=lambda c: c[0])
            for _, make_pieces in cands[:max_checks]:
                pieces = make_pieces()
                if all(self._fits_fp(pts) for _, pts in pieces):
                    res = (pieces, True)
                    break
        if res is None:
            res = ([(1, [a, b])], False)
        self._rs_cache[key] = res
        return res

    @staticmethod
    def pieces_cost(pieces, cusp_cost: float) -> float:
        L = 0.0
        for d, pts in pieces:
            seg = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(pts, pts[1:]))
            L += seg * (1.5 if d < 0 else 1.0)
        return L + cusp_cost * max(0, len(pieces) - 1)

    def ring_plan(self, ring) -> dict:
        """Hoeken van een (scherpe) ring en hoe de robot ze neemt: rijden tot s_in - d_in, manoeuvre, verder vanaf
        s_out + d_out. Een hoek = een of meer knikken vlak achter elkaar met samen minstens `corner_min_deg`."""
        key = tuple((round(p[0], 3), round(p[1], 3)) for p in ring)
        if key in self._ring_cache:
            return self._ring_cache[key]
        n = len(ring)
        segs = [(ring[i], ring[(i + 1) % n]) for i in range(n)]
        lens = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in segs]
        ths = [math.atan2(b[1] - a[1], b[0] - a[0]) for a, b in segs]
        s_at = [0.0]
        for L in lens[:-1]:
            s_at.append(s_at[-1] + L)
        L_ring = sum(lens)
        # knik in punt i (tussen stuk i-1 en stuk i)
        turn = [(ths[i] - ths[i - 1] + math.pi) % (2 * math.pi) - math.pi for i in range(n)]
        bend = [abs(t) >= math.radians(8.0) for t in turn]
        # Begin bij een punt na een lang stuk zonder knik, zodat een hoek niet over het begin van de ring valt
        start = max(range(n), key=lambda i: (not bend[i], lens[i - 1]))
        corners = []
        i = 0
        while i < n:
            j = (start + i) % n
            if not bend[j]:
                i += 1
                continue
            group = [j]
            total = turn[j]
            while i + 1 < n:
                nxt = (start + i + 1) % n
                if bend[nxt] and lens[(nxt - 1) % n] < 1.5:      # ook een inham (links-rechts) wordt één hoek
                    group.append(nxt)
                    total += turn[nxt]
                    i += 1
                else:
                    break
            i += 1
            if abs(total) >= math.radians(self.s.corner_min_deg):
                first, last = group[0], group[-1]
                corners.append({"s_in": s_at[first], "s_out": s_at[last] + (L_ring if last < first else 0.0),
                                "th_in": ths[(first - 1) % n], "th_out": ths[last],
                                "p_in": ring[first], "p_out": ring[last], "turn_deg": math.degrees(total)})
        # Manoeuvre per hoek: zo dicht mogelijk bij de hoek beginnen en eindigen (zo blijft er niets liggen)
        R = self.R
        steps = [0.0, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0]
        steps += [5.0 + k for k in range(int(3.0 * R))]
        def pose_in(c, d):          # d meter VOOR de hoek op de inkomende kant (negatief = voorbij de hoek)
            return (c["p_in"][0] - d * math.cos(c["th_in"]), c["p_in"][1] - d * math.sin(c["th_in"]), c["th_in"])

        def pose_out(c, d):         # d meter NA de hoek op de uitgaande kant (negatief = achter de hoek)
            return (c["p_out"][0] + d * math.cos(c["th_out"]), c["p_out"][1] + d * math.sin(c["th_out"]),
                    c["th_out"])

        for c in corners:
            c["ok"] = False
            # Hoe ver voorbij de hoek kan hij komen? Vooruit houdt de neus hem tegen, maar achteruit kan het werktuig
            # (een balk) tot vlak bij de rand: zo wordt ook het hoekje zelf bewerkt.
            ext_in = ext_out = 0.0
            for e in [k * 0.1 for k in range(1, int(self.half * 10) + 1)]:
                if not self._fits_fp([pose_in(c, -e)]):
                    break
                ext_in = e
            for e in [k * 0.1 for k in range(1, int(self.half * 10) + 1)]:
                if not self._fits_fp([pose_out(c, -e)]):
                    break
                ext_out = e
            pairs = sorted(((di, do) for di in steps for do in steps), key=lambda t: (t[0] + t[1], abs(t[0] - t[1])))
            for di, do in pairs[:120]:
                pieces, ok = self.rs_connect(pose_in(c, di - ext_in), pose_out(c, do - ext_out))
                if ok:
                    c.update(d_in=di - ext_in, d_out=do - ext_out, pieces=pieces, ok=True)
                    break
            if not c["ok"]:
                # Niet in te steken (te krap): afronden zoals zonder overlap
                for di, do in pairs:
                    a = (c["p_in"][0] - di * math.cos(c["th_in"]), c["p_in"][1] - di * math.sin(c["th_in"]),
                         c["th_in"])
                    b = (c["p_out"][0] + do * math.cos(c["th_out"]), c["p_out"][1] + do * math.sin(c["th_out"]),
                         c["th_out"])
                    pts, ok = self.connect(a, b)
                    if ok:
                        c.update(d_in=di, d_out=do, pieces=[(1, pts)], ok=True)
                        break
            if not c["ok"]:
                di = do = steps[-1]
                c.update(d_in=di, d_out=do, pieces=[(1, [
                    (c["p_in"][0] - di * math.cos(c["th_in"]), c["p_in"][1] - di * math.sin(c["th_in"]), c["th_in"]),
                    (c["p_out"][0] + do * math.cos(c["th_out"]), c["p_out"][1] + do * math.sin(c["th_out"]),
                     c["th_out"])])])
        # Hoeken die elkaar overlappen (kort stuk rand ertussen): de tweede vervalt, die rand volgt hij dan gewoon
        kept = []
        for c in sorted(corners, key=lambda c: c["s_in"]):
            if kept and c["s_in"] - c["d_in"] < kept[-1]["s_out"] + kept[-1]["d_out"]:
                continue
            kept.append(c)
        if len(kept) > 1 and kept[-1]["s_out"] + kept[-1]["d_out"] > kept[0]["s_in"] - kept[0]["d_in"] + L_ring:
            kept.pop()
        res = {"L": L_ring, "corners": kept}
        self._ring_cache[key] = res
        return res

    def ring_start(self, ring, s0: float) -> float:
        """Begin van een rondje niet midden in een hoekmanoeuvre: dan een stukje na die hoek. Niet er vlak achter, want
        daar eindigt het rondje ook, en achteruit in de hoek heeft hij geen ruimte om naar het volgende stuk te keren."""
        rp = self.ring_plan(ring)
        L = rp["L"]

        def corner_end(v, room=0.05):
            for c in rp["corners"]:
                # Begint en eindigt de manoeuvre voorbij de hoek (d < 0), dan ligt het eind op de ring voor het begin
                ends = (c["s_in"], c["s_out"], c["s_in"] - c["d_in"], c["s_out"] + c["d_out"])
                lo, hi = min(ends), max(ends)
                for off in (-L, 0.0, L):
                    if lo + off - 0.05 < v < hi + off + room:
                        return hi
            return None

        away = self.half + 0.5
        hi = corner_end(s0 % L, away)
        if hi is None:
            return s0 % L
        for extra in (away, 0.5 * away):
            v = (hi + extra) % L
            if corner_end(v) is None:
                return v
        return (hi + 0.05) % L

    def ring_round(self, ring, s0: float):
        """Eén rondje vanaf s0 met de hoekmanoeuvres: [("rand", punten, past) | ("hoek", stukken, past), ...]."""
        rp = self.ring_plan(ring)
        L = rp["L"]
        line = LineString(list(ring) + [ring[0]])
        step = self.s.point_step_m
        knots = [0.0]                                    # booglengte van de knikpunten van de ring
        for p, q in zip(ring, ring[1:]):
            knots.append(knots[-1] + math.dist(p, q))

        def leg(sa, sb):
            if sb - sa < 0.05:
                return None
            m = max(1, int(math.ceil((sb - sa) / step)))
            extra: list[float] = []
            ss = [sa + (sb - sa) * i / m for i in range(m + 1)]
            # De knikpunten zelf erbij: anders snijdt de lijn tussen twee punten net een stukje van de rand af
            for k in knots:
                v = sa + (k - sa) % L
                if v < sb - 0.05 and min(abs(v - ss[int((v - sa) / (sb - sa) * m)]),
                                         abs(v - ss[int((v - sa) / (sb - sa) * m) + 1])) > 0.05:
                    extra.append(v)
            ss = sorted(ss + extra)
            ps = [line.interpolate(v % L) for v in ss]
            out = []
            for i, p in enumerate(ps):
                q0 = ps[max(0, i - 1)] if i > 0 else p
                q1 = ps[min(len(ps) - 1, i + 1)]
                if i == 0:
                    q = line.interpolate((ss[0] + min(0.3, sb - sa)) % L)
                    th = math.atan2(q.y - p.y, q.x - p.x)
                elif i == len(ps) - 1:
                    q = line.interpolate((ss[-1] - min(0.3, sb - sa)) % L)
                    th = math.atan2(p.y - q.y, p.x - q.x)
                else:
                    th = math.atan2(q1.y - q0.y, q1.x - q0.x)
                out.append((p.x, p.y, th))
            return out

        def join(pts, first, last):
            """Rand aansluiten op de manoeuvres: begin- en eindstand precies, ook voorbij de hoek (rechte lijn).
            Geeft (punten, past): de rand zelf binnen het rijgebied en de omtrek op de aansluitingen binnen het veld
            (voorbij de hoek komt alleen een balk-vormig werktuig, de schijf van `drive` past daar niet)."""
            core = list(pts)
            ok = (len(core) < 2 or self._fits(core)) and \
                self._fits_fp([q for q in (first, last) if q is not None] or core[:1])
            if first is not None:
                if pts and math.hypot(pts[0][0] - first[0], pts[0][1] - first[1]) > 0.05:
                    pts.insert(0, first)
                elif pts:
                    pts[0] = first
                else:
                    pts.append(first)
            if last is not None:
                if pts and math.hypot(pts[-1][0] - last[0], pts[-1][1] - last[1]) > 0.05:
                    pts.append(last)
                elif pts:
                    pts[-1] = last
            return pts, ok or self._fits_fp(pts)

        items = []
        cur = s0
        end_pose = None                                 # eindstand van de laatste manoeuvre
        order = sorted(rp["corners"], key=lambda c: (c["s_in"] - c["d_in"] - s0) % L)
        for c in order:
            lo = s0 + (c["s_in"] - c["d_in"] - s0) % L
            hi = lo + (c["s_out"] + c["d_out"]) - (c["s_in"] - c["d_in"])
            if hi > s0 + L + 1e-6:
                continue
            vin = lo + c["d_in"]                         # de hoek zelf
            pts, ok = join(leg(cur, min(lo, vin)) or [], end_pose, c["pieces"][0][1][0])
            if len(pts) >= 2:
                items.append(("rand", pts, ok))
            items.append(("hoek", c["pieces"], c["ok"]))
            end_pose = c["pieces"][-1][1][-1]
            cur = max(hi, hi - c["d_out"])               # niet terug over de hoek samplen
        pts, ok = join(leg(cur, s0 + L) or [], end_pose, None)
        if len(pts) >= 2:
            items.append(("rand", pts, ok))
        return items

    def _crosses_crop(self, pts) -> float:
        if self.crop is None or self.crop.is_empty:
            return 0.0
        return LineString([(p[0], p[1]) for p in pts]).intersection(self.crop).length

    def travel(self, a, b, rings) -> tuple[list, bool]:
        """Van a naar b: direct (Dubins), of via een kopakkerring als dat buiten het rijgebied komt of door het nog
        niet bewerkte gewas zou gaan."""
        pts, ok = self.connect(a, b)
        if not rings or (ok and self._crosses_crop(pts) < 1.0):
            return pts, ok
        # Ringen die bij beide punten in de buurt komen eerst; de eerste die past wint
        cands = sorted(rings, key=lambda r: max(LineString(r + [r[0]]).distance(Point(a[0], a[1])),
                                                LineString(r + [r[0]]).distance(Point(b[0], b[1]))))
        direct = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(pts, pts[1:])) + \
            20.0 * self._crosses_crop(pts)
        best = None
        for ring in cands[:4]:
            route, okk, length = self._travel_ring(a, b, ring)
            if okk and (best is None or length < best[2]):
                best = (route, okk, length)
        if best is not None and (not ok or best[2] < direct):
            return best[0], True
        return pts, ok

    def route(self, a, b) -> tuple[list, bool]:
        """Laatste redmiddel: een pad zoeken door het rijgebied (missions/pathfinder.py). Traag, dus alleen als een
        bocht en de kopakkerringen niet passen."""
        key = (*(round(v, 2) for v in a[:3]), *(round(v, 2) for v in b[:3]))
        if key not in self._route_cache:
            self._route_cache[key] = self.finder.find(a, b)
        pts = self._route_cache[key]
        return (list(pts), True) if pts else ([a, b], False)

    def escape(self, a, goals) -> tuple[list, int | None]:
        """Van a naar de eerste van `goals` die te bereiken is, met een gezocht pad. Mag er achteruit gereden worden, dan
        eerst een stukje rechtuit of recht terug als hij in een hoek staat (zoals na een rondje tot in de hoek). Geeft (stukken,
        nummer van het doel), of ([], None)."""
        goals = [(i, g) for i, g in enumerate(goals)
                 if self.finder.connected(g, g) and self.finder.has_room((g[0], g[1], g[2] + math.pi))]
        # Eerst vanaf hier, dan steeds verder rechtuit of recht terug, tot er ruimte is om te keren
        shifts = [0.0]
        if self.s.allow_overlap:
            shifts += [v for i in range(int(4.0 * self.R)) for v in (1.0 + i, -1.0 - i)]
        blocked, tries = set(), 0
        for d in shifts:
            if d and (d > 0) in blocked:
                continue
            q = (a[0] + d * math.cos(a[2]), a[1] + d * math.sin(a[2]), a[2])
            way = _straight(a, q, self.s.point_step_m) if d else []
            # De beginstand zelf niet: daar staat hij al, en een rondje mag met zijn begin een paar cm krapper liggen
            if way and not (self._fits_fp(way[1:]) or self._fits(way)):
                blocked.add(d > 0)                               # verder die kant op past niet
                continue
            if not self.finder.connected(q, q) or not self.finder.has_room(q):
                continue
            for i, g in goals:
                pts, ok = self.route(q, g)
                if ok:
                    if d < 0:
                        return [(-1, way), (1, pts)], i
                    return [(1, way + pts[1:] if way else pts)], i
            tries += 1
            if tries >= 2:
                break
        return [], None

    def _travel_ring(self, a, b, ring):
        lead = 2.5 * self.R
        best = None
        for direction_ring in (ring, ring[::-1]):
            rr = LineString(direction_ring + [direction_ring[0]])
            s_in = (rr.project(Point(a[0], a[1])) + lead) % rr.length
            s_out = (rr.project(Point(b[0], b[1])) - lead) % rr.length
            p_in = _pose_on_ring(direction_ring, s_in)
            p_out = _pose_on_ring(direction_ring, s_out)
            p1, ok1 = self.connect(a, p_in)
            p2, ok2 = self.connect(p_out, b) if ok1 else ([], False)
            if not (ok1 and ok2):                                # deze ring kan niet: de rest niet uitrekenen
                best = best or ([], False, math.inf)
                continue
            arc = _ring_arc(direction_ring, s_in, s_out, self.s.point_step_m)
            route = p1 + arc[1:] + p2[1:]
            length = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(route, route[1:]))
            okk = ok1 and ok2
            length += 20.0 * self._crosses_crop(route)
            if best is None or (okk and not best[1]) or (okk == best[1] and length < best[2]):
                best = (route, okk, length)
        return best

    # ------------------------------------------------------------------ volgorde in een vak
    def _pattern_orders(self, m: int) -> list[tuple[str, list[int]]]:
        if self.s.order != "auto":
            if self.s.order == "heen_en_weer":
                return [("heen_en_weer", list(range(m)))]
            k = int(self.s.order.rsplit("_", 1)[-1])
            return [(self.s.order, maak_baan_volgorde(m, k))]
        out = [("heen_en_weer", list(range(m)))]
        for k in (1, 2, 3):
            if m > k + 1:
                out.append((f"overslaan_{k}", maak_baan_volgorde(m, k)))
        return out

    def cell_options(self, cell: list[list], entry_pose) -> list[tuple]:
        """Manieren om één vak te rijden, de goedkoopste eerst: (kosten, banen, naam, volgorde). Per beginpunt en
        rijrichting alleen de beste."""
        m = len(cell)
        best: dict = {}
        for name, order in self._pattern_orders(m):
            for mirror in (False, True):
                seq = [m - 1 - i for i in order] if mirror else order
                for flip in (False, True):
                    swaths = []
                    for j, idx in enumerate(seq):
                        a, b = cell[idx]
                        fwd = (j % 2 == 0) != flip
                        swaths.append([a, b] if fwd else [b, a])
                    cost, _ = self._cost_swaths(swaths, entry_pose)
                    key = (seq[0], flip)
                    if key not in best or cost < best[key][0]:
                        best[key] = (cost, swaths, name, list(seq))
        return sorted(best.values(), key=lambda o: o[0])

    def cell_sequence(self, cells: list, todo: list[int], entry_pose, width: int = 40) -> list[tuple]:
        """Volgorde van de vakken die vooruitkijkt: [(vak, optie), ...]. Steeds het dichtstbijzijnde vak nemen laat
        er vaak een over waar hij aan het eind voor terug moet; dit houdt de `width` beste reeksen tegelijk bij."""
        opts = {ci: self.cell_options(cells[ci], None) for ci in todo}
        memo: dict = {}

        def link(p, ref, q):
            if ref not in memo:
                path = dubins_shortest(p, q, self.R)
                memo[ref] = path.length if path is not None else math.dist(p[:2], q[:2])
            return memo[ref]

        states = [(0.0, entry_pose, None, ())]
        for _ in todo:
            nxt: dict = {}
            for cost, pose, at, seq in states:
                used = {ci for ci, _ in seq}
                for ci in todo:
                    if ci in used:
                        continue
                    for k, (c, sw, _, _) in enumerate(opts[ci]):
                        total = cost + c + link(pose, (at, (ci, k)), self._pose(*sw[0], at_end=False))
                        key = (frozenset(used | {ci}), ci, k)
                        if key not in nxt or total < nxt[key][0]:
                            nxt[key] = (total, self._pose(*sw[-1], at_end=True), (ci, k), (*seq, (ci, k)))
            states = sorted(nxt.values(), key=lambda st: st[0])[:width]
        return [(ci, opts[ci][k]) for ci, k in states[0][3]]

    def _pose(self, a, b, at_end: bool):
        th = math.atan2(b[1] - a[1], b[0] - a[0])
        p = b if at_end else a
        return (p[0], p[1], th)

    def _cost_swaths(self, swaths, entry_pose):
        cost = 0.0
        if entry_pose is not None:
            p0 = self._pose(*swaths[0], at_end=False)
            cost += math.hypot(p0[0] - entry_pose[0], p0[1] - entry_pose[1]) * 1.2
        turns = []
        for s0, s1 in zip(swaths, swaths[1:]):
            e, b = self._pose(*s0, at_end=True), self._pose(*s1, at_end=False)
            length = self._fit_length(e, b)
            if length is None and self.s.allow_overlap:
                pieces, okr = self.rs_connect(e, b)
                if okr:
                    length = self.pieces_cost(pieces, self.s.cusp_cost_m)
            if length is None:
                trim = self.R + self.half
                e2 = (*_towards(e[:2], s0[0], trim), e[2])
                b2 = (*_towards(b[:2], s1[1], trim), b[2])
                length = self._fit_length(e2, b2)
                length = 500.0 + (length or 1000.0) if length is None else length + 4.0 * trim
            cost += length
            turns.append(length)
        return cost, turns

    def _fit_length(self, a, b):
        """Lengte van de kortste Dubins die binnen het rijgebied past, of None."""
        key = (round(a[0], 2), round(a[1], 2), round(a[2], 3), round(b[0], 2), round(b[1], 2), round(b[2], 3))
        if key in self._fit_cache:
            return self._fit_cache[key]
        p, _ = self._first_fit(dubins_all(a, b, self.R), max(0.5, self.s.point_step_m))
        res = None if p is None else p.length
        self._fit_cache[key] = res
        return res

    # ------------------------------------------------------------------ inkorten tot de bocht past
    def fit_turns(self, swaths, rings=None):
        """Bochten tussen opeenvolgende banen; past een bocht niet, kort dan de twee baaneinden in, en anders over een
        kopakkerring naar de volgende baan. Kan dat ook niet, dan stopt het vak daar: de banen erna gaan uit `swaths`
        (de lijst wordt ingekort) en worden later als eigen vak geprobeerd."""
        turns = []
        step = 0.5
        max_trim = 4.0 * self.R + self.w
        # Efficient: een bocht die een hele lus om moet (past niet op de korte manier) liever met ingekorte banen
        too_long = 3.0 * math.pi * self.R + 2.0 * self.w if self.s.efficient else None
        for k in range(len(swaths) - 1):
            trimmed = 0.0
            fallback = None
            orig = (list(swaths[k]), list(swaths[k + 1]))
            while True:
                a0, b0 = swaths[k]
                a1, b1 = swaths[k + 1]
                e, b = self._pose(a0, b0, True), self._pose(a1, b1, False)
                pts, ok = self.turn(e, b)
                if ok and too_long and _pl(pts) > too_long and trimmed < max_trim:
                    if fallback is None:
                        fallback = (list(swaths[k]), list(swaths[k + 1]), pts)
                    ok = False
                pieces = [(1, pts)]
                if not ok and self.s.allow_overlap:
                    # K-bocht met achteruit, liever dan de baan inkorten
                    rpieces, rok = self.rs_connect(e, b)
                    if rok:
                        pieces, ok = rpieces, True
                if ok or trimmed >= max_trim:
                    break
                if math.hypot(b0[0] - a0[0], b0[1] - a0[1]) < 2 * step + 1 or \
                        math.hypot(b1[0] - a1[0], b1[1] - a1[1]) < 2 * step + 1:
                    break
                swaths[k] = [a0, _towards(b0, a0, step)]
                swaths[k + 1] = [_towards(a1, b1, step), b1]
                trimmed += step
            if not ok and fallback is not None:
                swaths[k], swaths[k + 1], pts = fallback      # inkorten hielp niet: dan toch de lange bocht
                pieces, ok, trimmed = [(1, pts)], True, 0.0
            if not ok:
                swaths[k], swaths[k + 1] = orig
                e, b = self._pose(*orig[0], True), self._pose(*orig[1], False)
                pts, ok = self.travel(e, b, rings)
                if not ok:
                    pts, ok = self.route(e, b)
                pieces, trimmed = [(1, pts)], 0.0
            if not ok:
                del swaths[k + 1:]
                break
            turns.append((pieces, ok, trimmed))
        return turns

    # ------------------------------------------------------------------ alles
    def plan(self, heading_deg: float | None = None, lookahead: bool = False,
             start_xy: tuple[float, float] | None = None, by_part: bool | None = None) -> dict:
        """Eén volledig plan. `heading_deg`: deze baanrichting in plaats van de geschatte beste; `lookahead`: volgorde
        van de vakken vooruitkijkend (cell_sequence) in plaats van steeds het goedkoopste volgende vak; `by_part`: een
        veld dat op een hals uiteenvalt deel voor deel afmaken (None = alleen bij `efficient`)."""
        t0 = time.time()
        s = self.s
        self.warnings, self.skipped, self.unreachable, self.crop = list(self._base_warnings), [], [], None
        if self._rings_memo is None:
            n_warn = len(self.warnings)
            self._rings_memo = (self.headland_rings(), self.warnings[n_warn:])
        else:
            self.warnings += self._rings_memo[1]
        rings = self._rings_memo[0]
        n_rounds = len(rings)
        core = self.core_region(n_rounds)
        segments: list[Segment] = []
        v_hl = s.headland_speed_kmh or s.speed_kmh
        # Efficient: overgangen (werktuig omhoog, over de bewerkte kopakker) niet op bochtsnelheid maar op die van de rondjes
        v_travel = max(s.turn_speed_kmh, v_hl) if s.efficient else s.turn_speed_kmh

        # Startpunt: waar de robot het veld op komt (startplek van de wereld), anders de eerste hoek
        start_xy = start_xy or self.start_xy
        if start_xy is None:
            c = self.allowed.exterior.coords[0]
            start_xy = (c[0], c[1])

        def add(seg: Segment):
            if len(seg.pts) >= 2:
                segments.append(seg)

        def last_pose():
            return segments[-1].pts[-1] if segments else None

        def add_pieces(kind, label, implement, speed, pieces, ok):
            """Een verbinding die uit stukken vooruit en achteruit kan bestaan."""
            if len(pieces) == 1 and pieces[0][0] > 0:
                add(Segment(kind, label, implement, speed, pieces[0][1], ok))
                return
            for j, (d, pts) in enumerate(pieces):
                if d < 0:
                    add(Segment("achteruit", f"{label} (achteruit)", "omhoog", s.reverse_speed_kmh, pts, ok,
                                {"richting": "achteruit"}))
                else:
                    add(Segment("keren" if kind != "overgang" else kind, f"{label} (vooruit)", "omhoog",
                                s.turn_speed_kmh, pts, ok))

        step = 0.5
        max_trim_steps = int((4.0 * self.R + self.w) / step)

        def trim_last_exit() -> bool:
            """Laatste baan aan het eind inkorten (geen ruimte om van de baan af te komen)."""
            if not segments or segments[-1].type != "baan":
                return False
            sg = segments[-1]
            a, b = sg.pts[0], sg.pts[-1]
            if math.hypot(b[0] - a[0], b[1] - a[1]) < s.min_swath_m + step:
                return False
            nb = _towards(b[:2], a[:2], step)
            sg.pts = [a, (nb[0], nb[1], b[2])]
            return True

        def enter_ring(ring, rl, lane_change):
            """Waar de robot een ring op kan rijden: eerst vlak voor hem, dan verder weg, ook achter hem."""
            lp = last_pose()
            base = rl.project(Point(lp[0], lp[1]))
            best = None
            sharp = s.allow_overlap and tuple(ring) not in self._soft_rings
            leads = [2.5, 4.0, 6.0, 9.0, 13.0, 18.0, -2.0, -4.0, -7.0, -11.0]
            leads += [24.0 + 3.0 * i for i in range(int(rl.length / (3.0 * self.R)))]
            for lead in leads:
                s0_try = (base + lead * self.R) % rl.length
                if sharp:
                    s0_try = self.ring_start(ring, s0_try)
                p_try, ok_try = self.connect(lp, _pose_on_ring(ring, s0_try), best[0] if best else math.inf)
                if ok_try and (lane_change or self._crosses_crop(p_try) < 1.0):
                    L_try = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(p_try, p_try[1:]))
                    if best is None or L_try < best[0]:
                        best = (L_try, p_try, s0_try)
                    if 0 < lead <= 4.0:
                        break
            if best is not None:
                return best[1], True, best[2]
            s0 = (base + 2.5 * self.R) % rl.length
            if sharp:
                s0 = self.ring_start(ring, s0)
            pts, ok = self.connect(lp, _pose_on_ring(ring, s0))
            return pts, ok, s0

        def do_ring(k, pi, may_skip: bool = False) -> bool:
            """Eén ring van rondje k rijden. False als hij (efficient, `may_skip`) is overgeslagen."""
            ring = rings[k][pi]
            name = f"rondje {k + 1}" + ("abcdefghij"[pi % 10] if len(rings[k]) > 1 else "")
            rl = LineString(ring + [ring[0]])
            sharp = s.allow_overlap and tuple(ring) not in self._soft_rings
            if not segments:
                s0 = rl.project(Point(*start_xy))
                if sharp:
                    s0 = self.ring_start(ring, s0)
            else:
                lane_change = prev_k[0] is not None and abs(k - prev_k[0]) == 1 and \
                    rl.distance(Point(*last_pose()[:2])) < 1.5 * self.w
                pts, ok, s0 = enter_ring(ring, rl, lane_change)
                exit_pts = list(segments[-1].pts) if segments[-1].type == "baan" else None
                trims = 0
                while not ok and trims < max_trim_steps and trim_last_exit():
                    pts, ok, s0 = enter_ring(ring, rl, lane_change)
                    trims += 1
                if not ok and (not lane_change or s.allow_overlap):
                    pts, ok = self.travel(last_pose(), _pose_on_ring(ring, s0),
                                         self.travel_rings() if s.allow_overlap else rings[0])
                pieces = [(1, pts)]
                if not ok and s.allow_overlap:
                    rp, rok = self.rs_connect(last_pose(), _pose_on_ring(ring, s0))
                    if rok:
                        pieces, ok = rp, True
                if not ok and lane_change:                       # niet schuin over te steken: over een andere ring
                    pts, ok = self.travel(last_pose(), _pose_on_ring(ring, s0), self.travel_rings())
                    if ok:
                        pieces, lane_change = [(1, pts)], False
                if not ok:
                    if exit_pts is not None:
                        segments[-1].pts = list(exit_pts)
                    # Op meer plekken proberen in te stappen: de voor de hand liggende kan net in een hoek liggen
                    at = [s0] + [(s0 + rl.length * i / 8.0) % rl.length for i in range(1, 8)]
                    at = [at[0]] + [self.ring_start(ring, v) if sharp else v for v in at[1:]]
                    at[1:] = sorted(at[1:], key=lambda v: math.dist(_pose_on_ring(ring, v)[:2], last_pose()[:2]))
                    pieces, hit = self.escape(last_pose(), [_pose_on_ring(ring, v) for v in at])
                    ok, lane_change = hit is not None, False
                    s0 = at[hit or 0]
                if not ok:
                    if exit_pts is not None:
                        segments[-1].pts = exit_pts
                    self.unreachable.append(name)
                    return False
                if may_skip and k > 0 and not lane_change:
                    L_over = sum(_pl(p) for _, p in pieces)
                    if rl.length < s.min_cell_eff_pct / 100.0 * (rl.length + L_over):
                        self.skipped.append(name)
                        return False
                add_pieces("overgang", f"naar {name}", "omlaag" if lane_change else "omhoog",
                           v_hl if lane_change else v_travel, pieces, ok)
            if sharp:
                nc = 0
                for item in self.ring_round(ring, s0):
                    if item[0] == "rand":
                        add(Segment("rondje", name, "omlaag", v_hl, item[1], item[2]))
                    else:
                        nc += 1
                        if not item[2]:
                            self.warnings.append(f"{name} hoek {nc}: past niet, ook niet met achteruit")
                        add_pieces("keren", f"{name} hoek {nc}", "omhoog", s.turn_speed_kmh, item[1], item[2])
            else:
                pts = _resample_closed(ring, s0, s.point_step_m)
                add(Segment("rondje", name, "omlaag", v_hl, pts, self._fits(pts)))
            prev_k[0] = k
            return True

        def ring_dist(k, pi):
            ref = last_pose() or (start_xy[0], start_xy[1], 0.0)
            return LineString(rings[k][pi] + [rings[k][pi][0]]).distance(Point(ref[0], ref[1]))

        def do_rounds(order_idx):
            for k in order_idx:
                todo = list(range(len(rings[k])))
                while todo:
                    pi = min(todo, key=lambda i: ring_dist(k, i))
                    todo.remove(pi)
                    do_ring(k, pi)

        prev_k = [None]
        heading = None
        cells_out = []
        cells: list = []
        remaining: list[int] = []
        travel_ring = None

        def prepare_core():
            nonlocal heading, cells, remaining, travel_ring
            if core is None:
                self.warnings.append("geen hart over na de kopakker: alleen rondjes")
                return
            heading = self.best_heading(core, n_rounds) if heading_deg is None else heading_deg
            if heading in self._cells_memo:
                cells = list(self._cells_memo[heading])
            elif s.efficient:
                # Vakken uit alle banen (ook de korte), dan per vak de beste richting met alleen de lange banen
                lines = self._lines(core, self._clip_region(core, n_rounds), heading, trim=True,
                                    min_len=self.min_swath_user)
                cells = self.relay_cells(self.cells(lines), core, n_rounds, heading)
            else:
                cells = self.cells(self._lines(core, self._clip_region(core, n_rounds), heading, trim=True))
            self._cells_memo[heading] = list(cells)
            remaining = list(range(len(cells)))
            travel_ring = [r for k in range(n_rounds) for r in rings[k]] if rings else self.travel_rings()
            if s.allow_overlap:
                travel_ring = self.travel_rings()        # afgerond: de scherpe rondjes kan hij niet doorrijden

        def enter_cell(swaths):
            """Van de laatste stand naar het begin van een vak; past dat niet, dan de baaneinden inkorten. Geeft
            (stukken, past); mislukt het, dan is alles weer zoals het was."""
            keep, exit_pts = list(swaths[0]), list(segments[-1].pts)
            pieces, trims = [], 0
            while self.finder.connected(last_pose(), swaths[0][0]):
                goal = self._pose(*swaths[0], at_end=False)
                if self.finder.has_room(last_pose()) and self.finder.has_room((goal[0], goal[1], goal[2] + math.pi)):
                    pts, ok = self.travel(last_pose(), goal, travel_ring)
                else:
                    pts, ok = [], False                          # hij staat vast, of kan daar nooit in: verder inkorten
                pieces = [(1, pts)]
                if not ok and s.allow_overlap:
                    rp, rok = self.rs_connect(last_pose(), goal)
                    if rok:
                        pieces, ok = rp, True
                if ok:
                    return pieces, True
                if trims >= max_trim_steps:
                    break
                if trims in (12, 24):                            # flink ingekort: misschien is er nu wel ruimte om te keren
                    pts, ok = self.route(last_pose(), goal)
                    if ok:
                        return [(1, pts)], True
                if trims == 3:
                    # Een beetje inkorten hielp niet: liever een gezocht pad en de hele baan dan meters baan laten liggen
                    short = swaths[0], segments[-1].pts
                    swaths[0], segments[-1].pts = list(keep), list(exit_pts)
                    pts, ok = self.route(last_pose(), self._pose(*swaths[0], at_end=False))
                    if ok:
                        return [(1, pts)], True
                    swaths[0], segments[-1].pts = short
                cut_exit = trim_last_exit()
                a0, b0 = swaths[0]
                cut_entry = math.hypot(b0[0] - a0[0], b0[1] - a0[1]) > s.min_swath_m + step
                if cut_entry:
                    swaths[0] = [_towards(a0, b0, step), b0]
                if not (cut_exit or cut_entry):
                    break
                trims += 1
            swaths[0], segments[-1].pts = keep, exit_pts
            pieces, hit = self.escape(last_pose(), [self._pose(*keep, at_end=False)])
            return pieces, hit is not None

        def do_cells(subset=None):
            ahead: list = []                             # vooruitkijkende volgorde van wat er nog moet
            history: list = []                           # gereden vakken: (vak, eerste segment, uitgang ervoor)
            last: set = set()                            # vakken voor het eind: daar kwam hij niet in, of niet meer uit
            while True:
                cand = [ci for ci in remaining if subset is None or ci in subset]
                if not cand:
                    return
                cand = [ci for ci in cand if ci not in last] or cand
                entry = last_pose() or (start_xy[0], start_xy[1], 0.0)
                if lookahead:
                    if not ahead or {ci for ci, _ in ahead} != set(cand):
                        ahead = self.cell_sequence(cells, cand, entry)
                    ci, first = ahead.pop(0)
                    options = self.cell_options(cells[ci], entry)
                    options = [first] + [o for o in options if o[1][0] != first[1][0]]
                else:
                    ci, options = min(((c, self.cell_options(cells[c], entry)) for c in cand), key=lambda t: t[1][0][0])
                remaining.remove(ci)
                # Nog niet bewerkt gewas: de vakken die nog moeten (niet het vak waar hij nu heen gaat)
                todo_geom = [LineString(sw).buffer(self.w / 2.0, cap_style="flat") for cj in remaining
                             for sw in cells[cj]]
                self.crop = unary_union(todo_geom).buffer(-0.5) if todo_geom else None
                label = f"vak {len(cells_out) + 1}"
                done = False
                for _, planned, name, seq in options[:4]:        # lukt de beste ingang niet: een andere hoek van het vak
                    swaths = [list(sw) for sw in planned]
                    turns = self.fit_turns(swaths, travel_ring)
                    if s.efficient:
                        work = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in swaths)
                        p0 = self._pose(*swaths[0], at_end=False)
                        idle = sum(_pl(p) for pieces, _, _ in turns for _, p in pieces)
                        if segments:
                            idle += 1.2 * math.hypot(p0[0] - entry[0], p0[1] - entry[1])
                        if work < s.min_cell_eff_pct / 100.0 * (work + idle):
                            self.skipped.append(f"vak met {len(planned)} banen ({work:.0f} m)")
                            done = True
                            break
                    mark = (ci, len(segments), list(segments[-1].pts) if segments else None)
                    if segments:
                        pieces, ok = enter_cell(swaths)
                        if not ok:
                            continue
                        add_pieces("overgang", f"naar {label}", "omhoog", v_travel, pieces, ok)
                    for k, (a, b) in enumerate(swaths):
                        th = math.atan2(b[1] - a[1], b[0] - a[0])
                        add(Segment("baan", f"{label} baan {k + 1}", "omlaag", s.speed_kmh,
                                    [(a[0], a[1], th), (b[0], b[1], th)], self._fits([a, b])))
                        if k < len(turns):
                            add_pieces("bocht", f"{label} bocht {k + 1}", "omhoog", s.turn_speed_kmh, turns[k][0],
                                       turns[k][1])
                    cells_out.append({"swaths": len(swaths), "pattern": name})
                    history.append(mark)
                    if len(swaths) < len(seq):                   # verder dan hier kon hij niet keren: rest is een nieuw vak
                        cells.append([cells[ci][i] for i in sorted(seq[len(swaths):])])
                        cells[ci] = [cells[ci][i] for i in sorted(seq[:len(swaths)])]
                        remaining.append(len(cells) - 1)
                        if subset is not None:
                            subset.add(len(cells) - 1)
                    done = True
                    break
                if not done and ci not in last:
                    # Kan hij hier niet in omdat hij in het vorige (kleinere) vak vast staat, bv. een los baantje in een
                    # hoek zonder keerruimte: dat vak terugdraaien en als laatste doen. Anders dit vak later proberen.
                    def work_of(c):
                        return sum(math.dist(*sw) for sw in cells[c])
                    if history and history[-1][0] not in last and work_of(history[-1][0]) < work_of(ci):
                        prev, first_seg, exit_pts = history.pop()
                        del segments[first_seg:]
                        if exit_pts is not None:
                            segments[-1].pts = exit_pts
                        cells_out.pop()
                        last.add(prev)
                        remaining.append(prev)
                    else:
                        last.add(ci)
                    remaining.append(ci)
                elif not done:
                    n = len(cells[ci])
                    self.unreachable.append(f"vak met {n} {'baan' if n == 1 else 'banen'}")

        def do_by_part():
            """Een deel van het veld helemaal afmaken (rondjes naar binnen, dan zijn vakken) voor hij naar
            het volgende deel gaat. Anders rijdt hij bij een veld dat op een hals in tweeën valt per rondje heen en
            weer, en daarna nog eens voor de vakken."""
            polys = {(k, i): Polygon(r) for k in range(n_rounds) for i, r in enumerate(rings[k])}
            children: dict = {key: [] for key in polys}
            roots = []
            for (k, i), pg in polys.items():
                rp = pg.representative_point()
                par = next(((k - 1, j) for j in range(len(rings[k - 1])) if polys[(k - 1, j)].contains(rp)), None) \
                    if k > 0 else None
                (children[par] if par else roots).append((k, i))
            owned: dict = {key: set() for key in polys}
            loose = set()
            for ci, cell in enumerate(cells):
                a, b = cell[0]
                mp = Point((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
                hit = [key for key, pg in polys.items() if pg.contains(mp)]
                (owned[max(hit)] if hit else loose).add(ci)

            def subtree_cells(key):
                return bool(owned[key]) or any(subtree_cells(c) for c in children[key])

            def visit(key):
                # Een binnenrondje met vakken erin blijft: dat is de kopakker waar die vakken op keren. Alleen een
                # los puntje zonder vakken mag weg als de rit erheen langer is dan het rondje zelf.
                do_ring(*key, may_skip=s.efficient and not subtree_cells(key))
                todo = list(children[key])
                while todo:
                    nxt = min(todo, key=lambda kk: ring_dist(*kk))
                    todo.remove(nxt)
                    visit(nxt)
                do_cells(owned[key])

            todo = list(roots)
            while todo:
                nxt = min(todo, key=lambda kk: ring_dist(*kk))
                todo.remove(nxt)
                visit(nxt)
            do_cells(loose)

        prepare_core()
        if s.headland_order == "laatst":
            do_cells()
            do_rounds(list(range(n_rounds - 1, -1, -1)))
        elif (s.efficient if by_part is None else by_part) and n_rounds > 0:
            do_by_part()
        else:
            do_rounds(list(range(n_rounds)))
            do_cells()
        if self.skipped:
            self.warnings.append(f"efficient: {len(self.skipped)} stukken overgeslagen (meer rijden dan werk): "
                                 f"{', '.join(self.skipped[:6])}")

        if self.unreachable:
            tip = "" if s.allow_overlap else "; 'heel veld' (met achteruit) haalt ze misschien wel"
            self.warnings.append(f"{len(self.unreachable)} stukken overgeslagen: daar kan de robot niet komen of keren "
                                 f"zonder buiten het veld te raken ({', '.join(self.unreachable[:6])}){tip}")

        if not segments:
            raise ValueError("niets te plannen in dit veld")
        if self.area.no_work is not None:
            segments = self._lift_no_work(segments)
        from openagbot_fieldsim.missions.safety import precheck_segments
        safety = precheck_segments(self.world, segments, self.half, date=s.date, mission_dike_mode=s.dike_mode,
                                   swept_fn=self.swept if s.allow_overlap else None)
        if not safety["ok"]:
            self.warnings.append(f"veiligheidscontrole: {len(safety['violations'])} stukken raken een verboden "
                                 f"gebied of obstakel ({', '.join(sorted({v['label'] for v in safety['violations']}))})")
        stats = self.stats(segments, rings, core)
        bad = [sg.label for sg in segments if not sg.ok]
        if bad:
            self.warnings.append(f"{len(bad)} stukken komen buiten het toegestane gebied: {', '.join(bad[:5])}")
        return {
            "field_id": self.field_id,
            "settings": asdict(s),
            "turn_radius_m": round(self.R, 3),
            "swath_heading_deg": None if heading is None else round(heading, 2),
            "cells": cells_out,
            "rounds": n_rounds,
            "segments": segments,
            "allowed": self.allowed,
            "full": self.full,
            "no_work": self.area.no_work,
            "safety": safety,
            "half_width_m": self.half,
            "core": core,
            "edges": self.area.pieces,
            "edge_summary": edge_summary(self.area),
            "stats": stats,
            "warnings": self.warnings,
            "unreachable": list(self.unreachable),
            "plan_time_s": round(time.time() - t0, 2),
        }

    def _score(self, plan: dict) -> tuple:
        """Lager is beter: eerst rijdbaar, dan rijtijd plus wat er blijft liggen, omgerekend naar werktijd. Bij
        `efficient` weegt dat zoals bij het overslaan van een vak; anders zwaarder, en bij heel veld het zwaarst."""
        s, st = self.s, plan["stats"]
        lam = 6.0 if s.allow_overlap else 100.0 / max(1.0, s.min_cell_eff_pct) if s.efficient else 3.0
        bad = sum(1 for sg in plan["segments"] if not sg.ok) + (0 if plan["safety"]["ok"] else 1)
        time_s = sum(d["length"] / max(0.1, d["v"]) for d in ({"length": sg.length, "v": sg.speed_kmh / 3.6}
                                                               for sg in plan["segments"]))
        return bad, time_s + lam * st["missed_m2"] / self.w_eff / (s.speed_kmh / 3.6)

    def plan_best(self) -> dict:
        """Het beste van een paar volledige plannen (zie 8. bovenaan). De uitkomst is nooit slechter dan `plan()`."""
        t0 = time.time()
        base = best = self.plan()
        best_score, how = self._score(base), "schatting"
        room = base["stats"]["missed_m2"] + max(2.0, 0.0005 * base["stats"]["allowed_m2"])
        n_tried = 1

        def attempt(label, **kw):
            nonlocal best, best_score, how, n_tried
            try:
                p = self.plan(**kw)
            except ValueError:
                return
            n_tried += 1
            sc = self._score(p)
            keeps = self.s.efficient or p["stats"]["missed_m2"] <= room or sc[0] < best_score[0]
            if keeps and (sc[0], sc[1] + 1.0) < best_score:
                best, best_score, how = p, sc, label

        if self.s.search > 0:
            start, look = {}, False
            outer = self._rings_memo[0][0] if self._rings_memo[0] else []
            if base["unreachable"] and len(outer) > 1:
                # Het veld valt uiteen in delen waar hij niet tussendoor kan: dan liever in het grootste deel beginnen
                big = max(outer, key=lambda r: Polygon(r).area)
                attempt("begin in het grootste deel", start_xy=big[0])
                if best is not base:
                    start = {"start_xy": big[0]}
            # Valt het veld binnen de rondjes uiteen, dan elk deel in één keer afmaken in plaats van per rondje en daarna
            # nog eens per vak heen en weer: zelfde werk, veel minder rijden met het werktuig omhoog
            if not self.s.efficient and self.s.headland_order != "laatst" and any(len(r) > 1 for r in self._rings_memo[0]):
                prev = best
                attempt("deel voor deel", by_part=True, lookahead=True, **start)
                if best is not prev:
                    start["by_part"] = look = True
            h0 = base["swath_heading_deg"]
            scores = list(self._heading_scores) if self.s.swath_heading_deg is None else []
            if h0 is not None and not look and len(base["cells"]) > 2:
                prev = best
                attempt("volgorde van de vakken", heading_deg=h0, lookahead=True, **start)
                look = best is not prev
            tried = [h0]
            for cost, h in scores:
                # In een krap veld (veel gezochte paden) kost elk extra plan te lang voor het beetje dat het oplevert
                if len(tried) > self.s.search or cost > 1.1 * scores[0][0] or len(self._route_cache) > 40:
                    break
                if all(min(abs(h - t), 180.0 - abs(h - t)) >= 8.0 for t in tried):
                    tried.append(h)
                    attempt("baanrichting", heading_deg=h, lookahead=look, **start)
        if self.s.allow_overlap and (best["unreachable"] or best_score[0]):
            # Heel veld hoort nooit minder te doen dan de gewone missie. Kwam hij ergens niet of past er iets niet, dan
            # die ook proberen
            plain = FieldPlanner(self.world, self.field_id, replace(self.s, allow_overlap=False), self.R, self.start_xy,
                                 vehicle=self.vehicle)
            other = plain.plan_best()
            n_tried += other["search"]["tried"]
            if self._score(other) < best_score:
                best, how = {**other, "settings": base["settings"]}, "zonder achteruit"
        best["search"] = {"tried": n_tried, "chosen": how, "first_min": base["stats"]["time_min"],
                          "first_missed_m2": base["stats"]["missed_m2"]}
        best["plan_time_s"] = round(time.time() - t0, 2)
        return best

    def _lift_no_work(self, segments: list) -> list:
        """Waar een werkgang door een niet-werken-gebied gaat (doorrijdbaar gat, rijzone): werktuig omhoog."""
        nw = self.area.no_work
        out = []
        for sg in segments:
            line = LineString([(p[0], p[1]) for p in sg.pts])
            if sg.implement != "omlaag" or not line.intersects(nw):
                out.append(sg)
                continue
            pieces = []
            for geom, down in ((line.difference(nw), True), (line.intersection(nw), False)):
                for g in getattr(geom, "geoms", [geom]):
                    if isinstance(g, LineString) and g.length > 0.05:
                        mid = g.interpolate(0.5, normalized=True)
                        pieces.append((line.project(mid), g, down))
            if not any(not down for _, _, down in pieces):
                out.append(sg)
                continue
            for _, g, down in sorted(pieces, key=lambda t: t[0]):
                cs = list(g.coords)
                th = [math.atan2(b[1] - a[1], b[0] - a[0]) for a, b in zip(cs, cs[1:])]
                pts = [(c[0], c[1], th[min(i, len(th) - 1)]) for i, c in enumerate(cs)]
                out.append(Segment(sg.type if down else "overgang", sg.label if down else f"{sg.label} (niet werken)",
                                   "omlaag" if down else "omhoog", sg.speed_kmh, pts, sg.ok, dict(sg.meta)))
        return out

    # ------------------------------------------------------------------ cijfers
    def stats(self, segments, rings, core) -> dict:
        worked = []
        for sg in segments:
            if sg.implement == "omlaag":
                line = LineString([(p[0], p[1]) for p in sg.pts])
                if line.length > 0.01:
                    worked.append(line.buffer(self.w / 2.0, cap_style="flat", join_style="round"))
        cover = unary_union(worked) if worked else Polygon()
        fld = self.area.field_poly
        allowed = self.allowed if self.area.no_work is None else self.allowed.difference(self.area.no_work)
        sum_area = sum(g.area for g in worked)
        by_type: dict[str, dict] = {}
        total_t = 0.0
        for sg in segments:
            d = by_type.setdefault(sg.type, {"n": 0, "length_m": 0.0, "time_s": 0.0})
            L = sg.length
            t = L / max(0.1, sg.speed_kmh / 3.6)
            d["n"] += 1
            d["length_m"] += L
            d["time_s"] += t
            total_t += t
        for d in by_type.values():
            d["length_m"] = round(d["length_m"], 1)
            d["time_s"] = round(d["time_s"], 0)
        work_len = sum(d["length_m"] for k, d in by_type.items() if k in ("rondje", "baan"))
        total_len = sum(d["length_m"] for d in by_type.values())
        missed = allowed.difference(cover)
        return {
            "field_m2": round(fld.area, 1),
            "allowed_m2": round(allowed.area, 1),
            "outside_allowed_m2": round(fld.area - allowed.area, 1),
            "worked_m2": round(cover.intersection(allowed).area, 1),
            "coverage_allowed_pct": round(100.0 * cover.intersection(allowed).area / max(1.0, allowed.area), 2),
            "coverage_field_pct": round(100.0 * cover.intersection(fld).area / max(1.0, fld.area), 2),
            "missed_m2": round(missed.area, 1),
            "overlap_pct": round(100.0 * (sum_area - cover.area) / max(1.0, cover.area), 1),
            "worked_outside_allowed_m2": round(cover.difference(allowed.buffer(0.05)).area, 2),
            "length_m": round(total_len, 1),
            "work_length_m": round(work_len, 1),
            "efficiency_pct": round(100.0 * work_len / max(1.0, total_len), 1),
            "time_min": round(total_t / 60.0, 1),
            "ha_per_h": round(cover.intersection(allowed).area / 1e4 / max(1e-6, total_t / 3600.0), 3),
            "by_type": by_type,
            "reverse_m": round(by_type.get("achteruit", {}).get("length_m", 0.0), 1),
            "reverse_n": by_type.get("achteruit", {}).get("n", 0),
            "missed_geom": missed,
        }


def _pl(pts) -> float:
    return sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(pts, pts[1:]))


def _straight(a, b, step):
    """Rechte lijn van stand a naar stand b (zelfde koers), punten om `step` m; koers die van a."""
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    n = max(1, int(math.ceil(L / step)))
    return [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n, a[2]) for i in range(n + 1)]


def _towards(p, q, d):
    L = math.hypot(q[0] - p[0], q[1] - p[1]) or 1.0
    return (p[0] + (q[0] - p[0]) * d / L, p[1] + (q[1] - p[1]) * d / L)


# ---------------------------------------------------------------------------------------------------- api
def plan_field(world, field_id: str, settings: PlanSettings | dict | None = None, vehicle=None,
               start_xy: tuple[float, float] | None = None) -> dict:
    """Plan een veldmissie. `vehicle` = VehicleParams (draaicirkel); anders de OpenAgbot-standaard."""
    s = settings if isinstance(settings, PlanSettings) else PlanSettings.from_dict(settings)
    if s.turn_radius_m:
        R = float(s.turn_radius_m)
    else:
        wb, tw, ang = (1.2, 1.0, 30.0) if vehicle is None else (vehicle.wheelbase_m, vehicle.track_width_m,
                                                               vehicle.max_wheel_angle_deg)
        R = robot_turn_radius(wb, tw, ang) * s.turn_margin
    if start_xy is None and world.start_pose is not None:
        sx, sy, _ = world.start_xy_heading()
        start_xy = (sx, sy)
    return FieldPlanner(world, field_id, s, R, start_xy, vehicle=vehicle).plan_best()


def _r(v, n=3):
    return round(float(v), n)


def _poly_json(g):
    if g is None or g.is_empty:
        return []
    polys = list(g.geoms) if hasattr(g, "geoms") else [g]
    out = []
    for p in polys:
        if isinstance(p, Polygon):
            out.append([[[_r(x), _r(y)] for x, y in p.exterior.coords]] +
                       [[[_r(x), _r(y)] for x, y in r.coords] for r in p.interiors])
    return out


def plan_view(plan: dict) -> dict:
    """JSON voor de UI (lokale meters)."""
    st = {k: v for k, v in plan["stats"].items() if k != "missed_geom"}
    missed = plan["stats"]["missed_geom"]
    missed = missed.simplify(0.1) if not missed.is_empty else missed
    return {
        "kind": "veldmissie",
        "field_id": plan["field_id"],
        "settings": plan["settings"],
        "turn_radius_m": plan["turn_radius_m"],
        "swath_heading_deg": plan["swath_heading_deg"],
        "rounds": plan["rounds"],
        "cells": plan["cells"],
        "allowed": _poly_json(plan["allowed"]),
        "skipped": _poly_json(plan["full"].difference(plan["allowed"]).buffer(-0.01)) if plan.get("full") is not None
        else [],
        "no_work": _poly_json(plan.get("no_work")),
        "safety": plan.get("safety", {"ok": True, "violations": []}),
        "core": _poly_json(plan["core"]),
        "missed": _poly_json(missed),
        "edges": [e.to_dict() for e in plan["edges"]],
        "edge_summary": plan["edge_summary"],
        "segments": [{"type": sg.type, "label": sg.label, "implement": sg.implement, "speed_kmh": sg.speed_kmh,
                      "ok": sg.ok, "meta": sg.meta, "pts": [[_r(p[0], 2), _r(p[1], 2)] for p in sg.pts]}
                     for sg in plan["segments"]],
        "stats": st,
        "warnings": plan["warnings"],
        "search": plan.get("search"),
        "plan_time_s": plan["plan_time_s"],
    }


def to_veldmissie(plan: dict, world, field_name: str = "") -> dict:
    """Missiebestand voor de robot (formaat openagbot.veldmissie v1, zie docs/veldmissie.md in OpenAgbot)."""
    f = world.frame

    def ll(p):
        lat, lon = f.to_latlon(p[0], p[1])
        return [round(lat, 9), round(lon, 9)]

    segs = []
    for i, sg in enumerate(plan["segments"]):
        pts = sg.pts if sg.type not in ("baan",) else [sg.pts[0], sg.pts[-1]]
        seg = {
            "nr": i, "type": sg.type, "label": sg.label, "werktuig": sg.implement, "snelheid_kmh": sg.speed_kmh,
            "punten": [ll(p) for p in pts],
            "koers_deg": [round(_compass(p[2]), 2) for p in pts],
        }
        if not sg.ok:
            seg["veilig"] = False
        for k in ("veld", "doorgang", "bevestigen", "richting"):
            if sg.meta.get(k) is not None:
                seg[k] = sg.meta[k]
        segs.append(seg)
    st = {k: v for k, v in plan["stats"].items() if k not in ("missed_geom",)}
    s = plan["settings"]
    from openagbot_fieldsim.missions.safety import geofence_export
    half = plan.get("half_width_m", max(s["work_width_m"] / 2.0, s["robot_half_width_m"]))
    return {
        "format": FORMAT, "versie": VERSION,
        "gemaakt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "veld": {"id": plan["field_id"], "naam": field_name,
                 "grens": [ll(p) for p in plan["allowed"].exterior.coords]},
        "robot": {"draaicirkel_m": plan["turn_radius_m"], "regelpunt": "midden achteras",
                  "halve_breedte_m": max(s["work_width_m"] / 2.0, s["robot_half_width_m"])},
        "werkbreedte_m": s["work_width_m"], "overlap_m": s["overlap_m"],
        "kopakker": {"rondjes": plan["rounds"], "volgorde": s["headland_order"], "richting": s["round_direction"]},
        "banen": {"koers_deg": plan["swath_heading_deg"], "vakken": plan["cells"]},
        "vrije_ruimte_m": s["clearance"],
        "geofence": geofence_export(world, [plan.get("full") or plan["allowed"]], plan["segments"], half,
                                    date=s.get("date"),
                                    mission_dike_mode=s.get("dike_mode")),
        "veiligheid": {"ok": plan.get("safety", {}).get("ok", True),
                       "overtredingen": plan.get("safety", {}).get("violations", [])},
        "segmenten": segs,
        "cijfers": st,
        "waarschuwingen": plan["warnings"],
    }


REVERSE_ONLY_MISSION = ("deze missie rijdt ook achteruit (heel veld, overlap mag): dat kan alleen met de missievolger "
                        "van de robot, niet als losse waypoints")


def has_reverse(plan: dict) -> bool:
    return any(sg.type == "achteruit" for sg in plan["segments"])


def waypoints_or_none(plan: dict, world) -> list[dict] | None:
    """De waypoint-route, of None als de missie achteruit rijdt (dan zijn er geen bruikbare waypoints)."""
    return None if has_reverse(plan) else to_waypoints(plan, world)


def to_waypoints(plan: dict, world, straight_step_m: float = 25.0, curve_step_m: float = 1.0) -> list[dict]:
    """Route voor de HUIDIGE robotsoftware (data/waypoints.json, POST /api/nav/start_pure_pursuit).

    Rechte banen: begin en eind (plus een punt om de `straight_step_m` m), bochten en rondjes om de
    `curve_step_m` m. De Navigator volgt het lijnstuk tussen twee punten en gaat door zodra hij de loodlijn door het
    punt passeert. Wat hij (nog) niet kent: snelheid per stuk en werktuig omhoog/omlaag - dat staat in de
    veldmissie (to_veldmissie) en vraagt een aanpassing in OpenAgbot.
    """
    if has_reverse(plan):
        raise ValueError(REVERSE_ONLY_MISSION)
    f = world.frame
    out = []

    def push(name, x, y):
        if out:
            px, py = out[-1]["_xy"]
            if math.hypot(x - px, y - py) < 0.3:
                return
        lat, lon = f.to_latlon(x, y)
        out.append({"way_point_name": name, "lat": round(lat, 9), "lon": round(lon, 9), "_xy": (x, y)})

    for i, sg in enumerate(plan["segments"]):
        tag = sg.label.replace(" ", "_")
        if sg.type == "baan":
            (ax, ay, _), (bx, by, _) = sg.pts[0], sg.pts[-1]
            L = math.hypot(bx - ax, by - ay)
            n = max(1, int(math.ceil(L / straight_step_m)))
            for k in range(n + 1):
                push(f"{tag}_{k}", ax + (bx - ax) * k / n, ay + (by - ay) * k / n)
        else:
            acc = curve_step_m
            prev = None
            for j, p in enumerate(sg.pts):
                if prev is not None:
                    acc += math.hypot(p[0] - prev[0], p[1] - prev[1])
                prev = p
                if acc >= curve_step_m or j == len(sg.pts) - 1:
                    push(f"{tag}_{j}", p[0], p[1])
                    acc = 0.0
    for wp in out:
        wp.pop("_xy", None)
    return out
