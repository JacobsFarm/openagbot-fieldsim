"""Adapters: per soort robot de vertaling van zijn eigen API naar `Telemetry` en naar een paar vaste commando's.

De vloot kent alleen `RobotAdapter`. Een andere robot (ander merk, andere softwareversie) krijgt een eigen
subklasse en één regel `register("soort", Klasse)`; de manager, de API en de UI veranderen daar niet door.
"""
from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

from openagbot_fieldsim.agbot import robot_link
from openagbot_fieldsim.fleet.model import Telemetry


class RobotError(RuntimeError):
    """De robot is niet bereikbaar of weigert het commando."""


class KeepAlive:
    """Eén open HTTP-verbinding voor de telemetrie. Scheelt per tik een TCP-handshake en headers: over 4G is dat
    meer dan de telemetrie zelf. Niet thread-safe: alleen de meetthread van de robot gebruikt hem."""

    def __init__(self, url: str, timeout: float):
        u = urllib.parse.urlsplit(url)
        self.cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        self.host, self.port, self.base = u.hostname, u.port, u.path.rstrip("/")
        self.timeout = timeout
        self.conn: http.client.HTTPConnection | None = None

    def get(self, path: str, timeout: float | None = None) -> tuple[int, bytes, int]:
        """(status, body, bytes over de lijn ongeveer: request + headers + body)."""
        for attempt in (0, 1):
            fresh = self.conn is None
            if fresh:
                self.conn = self.cls(self.host, self.port, timeout=timeout or self.timeout)
            else:
                self.conn.timeout = timeout or self.timeout
                if self.conn.sock is not None:
                    self.conn.sock.settimeout(self.conn.timeout)
            try:
                self.conn.request("GET", self.base + path, headers={"Accept": "application/json"})
                r = self.conn.getresponse()
                body = r.read()
                if r.will_close:
                    self.close()
                wire = len(body) + sum(len(k) + len(v) + 4 for k, v in r.getheaders()) + 20 + len(path) + 80
                return r.status, body, wire
            except (http.client.HTTPException, OSError):
                self.close()
                if fresh or attempt:         # een verse verbinding die faalt: echt weg; anders één keer opnieuw
                    raise

    def close(self) -> None:
        c, self.conn = self.conn, None
        if c is not None:
            try:
                c.close()
            except OSError:
                pass


class RobotAdapter:
    """Basis voor een soort robot. `telemetry` wordt een paar keer per seconde geroepen, de rest op verzoek."""

    kind = "?"
    label = "?"
    capabilities: tuple[str, ...] = ()       # wat de UI mag aanbieden: stop, missions, map, ui, camera

    def __init__(self, url: str):
        self.url = url.rstrip("/")
        self.rx_bytes = 0                    # ontvangen telemetrie-bytes (ongeveer, incl. headers), voor de dataweergave

    def close(self) -> None:
        """Open verbindingen dicht (de robot gaat uit de vloot of krijgt een ander adres)."""

    def info(self) -> dict:
        """Wie ben je: {name, api, simulated, robot: {wheelbase, track, ...}}. Eén keer na het verbinden."""
        raise NotImplementedError

    def telemetry(self) -> Telemetry:
        raise NotImplementedError

    def stop(self) -> dict:
        raise NotImplementedError

    def missions(self) -> list[dict]:
        raise RobotError(f"{self.label} kent geen missies")

    def mission_start(self, name: str, resume: bool = False, max_kmh: float | None = None) -> dict:
        raise RobotError(f"{self.label} kent geen missies")

    def mission_stop(self) -> dict:
        raise RobotError(f"{self.label} kent geen missies")

    def send(self, kaart: dict | None = None, name: str | None = None, mission: dict | None = None,
             waypoints: list | None = None) -> dict:
        raise RobotError(f"{self.label} neemt geen kaart of missie aan")

    def video(self, breedte: int, fps: float, kwaliteit: int):
        """Open MJPEG-stroom van de camera: een bestandachtig object met `.read(n)`, `.close()` en
        `.headers['Content-Type']`. Alleen op verzoek van de gebruiker."""
        raise RobotError(f"{self.label} heeft geen camerabeeld")

    def photo(self, breedte: int, kwaliteit: int) -> bytes:
        """Eén JPEG van de camera."""
        raise RobotError(f"{self.label} heeft geen camerabeeld")


class OpenAgbotAdapter(RobotAdapter):
    """Bruut OpenAgbot over zijn HTTP-API (dezelfde die zijn eigen webinterface gebruikt)."""

    kind = "openagbot"
    label = "Bruut OpenAgbot"
    capabilities = ("stop", "missions", "map", "ui", "camera")

    # /api/status komt elke keer; de rest is trager en verandert minder snel
    SLOW_EVERY = 5

    def __init__(self, url: str, timeout: float = 1.5):
        super().__init__(url)
        self.timeout = timeout
        self._tick = 0
        self._steering: dict | None = None
        self._battery: dict = {}
        self._mission: dict | None = None
        self._live = KeepAlive(self.url, timeout)
        self._compact: bool | None = None     # robot kent /api/vloot/live (None = nog niet geprobeerd)

    def close(self) -> None:
        self._live.close()

    def _get(self, path: str, timeout: float | None = None) -> dict:
        """GET over de open verbinding van de meetthread; telt de bytes."""
        try:
            status, body, wire = self._live.get(path, timeout)
        except (http.client.HTTPException, OSError) as e:
            raise RobotError(f"geen antwoord van {self.url}: {e}") from e
        self.rx_bytes += wire
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except ValueError as e:
            raise RobotError(f"GET {path}: geen JSON") from e
        if status != 200:
            detail = data.get("detail") if isinstance(data, dict) else None
            raise RobotError(f"GET {path}: {status} {detail or ''}".strip())
        return data

    def _call(self, method: str, path: str, data=None, timeout: float | None = None):
        req = urllib.request.Request(self.url + path, method=method, headers={"Content-Type": "application/json"},
                                     data=None if data is None else json.dumps(data).encode("utf-8"))
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8")).get("detail")
            except Exception:      # noqa: BLE001
                detail = None
            raise RobotError(f"{method} {path}: {e.code} {detail or e.reason}") from e
        except (OSError, ValueError) as e:       # geen verbinding, time-out of geen JSON
            raise RobotError(f"geen antwoord van {self.url}: {getattr(e, 'reason', e)}") from e

    # ------------------------------------------------------------------ lezen
    def info(self) -> dict:
        d = self._get("/api/info", timeout=3.0)
        cfg = d.get("config", {})
        veh = cfg.get("vehicle", {})
        return {"name": d.get("naam") or self.label, "api": d.get("api"), "simulated": bool(d.get("simulatie")),
                "robot": {k: veh[k] for k in ("wheelbase_m", "track_width_m") if k in veh}}

    def telemetry(self) -> Telemetry:
        if self._compact is not False:
            try:
                d = self._get("/api/vloot/live")
                self._compact = True
                return self._from_compact(d)
            except RobotError as e:
                if " 404" not in str(e) or self._compact:
                    raise
                self._compact = False            # oudere robotsoftware: de vier losse endpoints
        return self._telemetry_old()

    def _from_compact(self, d: dict) -> Telemetry:
        """Antwoord van /api/vloot/live: alles in één klein bericht."""
        steer = d.get("stuur") or [None, None]
        soc = d.get("soc_pct")
        m = d.get("missie")
        mission = None if not m else {
            "name": m.get("naam"), "percent": m.get("procent"), "segment_label": m.get("segment_label"),
            "remaining_min": m.get("resterend_min"), "xte_m": m.get("afwijking_m"),
            "implement_down": m.get("werktuig_omlaag")}
        return Telemetry(
            lat=d.get("lat"), lon=d.get("lon"), heading=d.get("heading"),
            heading_valid=bool(d.get("heading_geldig", True)), speed_kmh=float(d.get("speed_kmh") or 0.0),
            fix=int(d.get("fix") or 0), fix_label=str(d.get("fix_soort") or ""), sats=d.get("sats"),
            correction_age_s=d.get("correctie_leeftijd_s"), wheel_left_deg=steer[0], wheel_right_deg=steer[1],
            battery_v=d.get("accu_v"), battery_soc=None if soc is None else soc / 100.0,
            mode=str(d.get("modus") or "idle"), state=str(d.get("state") or ""), message=str(d.get("bericht") or ""),
            mission=mission, fault=d.get("fout") or None, geofence=d.get("geofence") or None,
            camera=d.get("camera"))

    def _telemetry_old(self) -> Telemetry:
        s = self._get("/api/status")
        slow = self._tick % self.SLOW_EVERY == 0
        self._tick += 1
        if slow:
            self._slow(s)
        steer = (self._steering or {}).get("position") or {}
        if s.get("missie_actief"):
            mode, state, msg = "mission", s.get("missie_state"), s.get("missie_message")
        elif s.get("ab_active"):
            mode, state, msg = "ab", s.get("ab_state"), s.get("ab_message")
        elif s.get("navigator_active"):
            mode, state, msg = "waypoints", s.get("nav_state"), s.get("nav_message")
        elif abs(s.get("speed_kmh") or 0.0) > 0.2:
            mode, state, msg = "manual", "", ""
        else:
            mode, state, msg = "idle", "", ""
        gf = s.get("geofence") or {}
        blocked = gf and not (gf.get("vooruit", True) and gf.get("achteruit", True))
        return Telemetry(
            lat=s.get("lat"), lon=s.get("lon"), heading=s.get("heading"),
            heading_valid=bool(s.get("heading_geldig", True)), speed_kmh=float(s.get("speed_kmh") or 0.0),
            fix=int(s.get("fix") or 0), fix_label=str(s.get("fix_soort") or ""), sats=s.get("sats"),
            correction_age_s=s.get("correctie_leeftijd_s"),
            wheel_left_deg=steer.get("left"), wheel_right_deg=steer.get("right"),
            battery_v=self._battery.get("voltage_v", s.get("accu_v")),
            battery_soc=None if self._battery.get("soc_pct") is None else self._battery["soc_pct"] / 100.0,
            mode=mode, state=str(state or ""), message=str(msg or ""),
            mission=self._mission if mode == "mission" else None,
            fault=s.get("drive_fault") or None, geofence=(gf.get("reden") or "geofence") if blocked else None)

    def _slow(self, status: dict) -> None:
        """Stuurhoeken, accu en missievoortgang. Mislukt er één, dan blijft de vorige waarde staan: de positie
        (uit /api/status) is belangrijker dan deze extra's."""
        try:
            self._steering = self._get("/api/steering/status").get("steering")
        except RobotError:
            pass
        try:
            self._battery = self._get("/api/motors").get("battery") or {}
        except RobotError:
            pass
        if not status.get("missie_actief"):
            self._mission = None
            return
        try:
            m = self._get("/api/missie/live?spoor_vanaf=2000000000").get("missie") or {}
            self._mission = {"name": m.get("naam"), "percent": m.get("procent"),
                             "segment_label": m.get("segment_label"), "remaining_min": m.get("resterend_min"),
                             "xte_m": m.get("afwijking_m"), "implement_down": m.get("werktuig_omlaag")}
        except RobotError:
            pass

    # ------------------------------------------------------------------ commando's
    def stop(self) -> dict:
        return self._call("POST", "/api/stop", {}, timeout=3.0)

    def missions(self) -> list[dict]:
        d = self._call("GET", "/api/missies", timeout=4.0)
        progress = d.get("voortgang", {})
        return [{"name": m.get("naam"), "error": m.get("fout"), "progress": progress.get(m.get("naam")),
                 **{k: v for k, v in m.items() if k not in ("naam", "fout")}} for m in d.get("missies", [])]

    def mission_start(self, name: str, resume: bool = False, max_kmh: float | None = None) -> dict:
        try:
            return robot_link.start_mission(self.url, name, resume, max_kmh)
        except (RuntimeError, OSError) as e:
            raise RobotError(str(e)) from e

    def mission_stop(self) -> dict:
        return self._call("POST", "/api/missie/stop", {}, timeout=3.0)

    def send(self, kaart=None, name=None, mission=None, waypoints=None) -> dict:
        try:
            return robot_link.send(self.url, kaart, name, mission, waypoints)
        except (RuntimeError, OSError) as e:
            raise RobotError(str(e)) from e

    def _open_image(self, path: str, query: dict, timeout: float):
        url = f"{self.url}{path}?{urllib.parse.urlencode(query)}"
        try:
            r = urllib.request.urlopen(url, timeout=timeout)
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8")).get("detail")
            except Exception:      # noqa: BLE001
                detail = None
            raise RobotError(detail or f"camera: {e.code} {e.reason}") from e
        except OSError as e:
            raise RobotError(f"geen antwoord van {self.url}: {getattr(e, 'reason', e)}") from e
        if not r.headers.get("Content-Type", "").startswith(("multipart/", "image/")):
            r.close()                            # oude robotsoftware zonder camera antwoordt met JSON
            raise RobotError("de robot heeft geen camerabeeld")
        return r

    def video(self, breedte: int, fps: float, kwaliteit: int):
        return self._open_image("/api/video_feed", {"breedte": breedte, "fps": fps, "kwaliteit": kwaliteit}, 5.0)

    def photo(self, breedte: int, kwaliteit: int) -> bytes:
        with self._open_image("/api/video/foto", {"breedte": breedte, "kwaliteit": kwaliteit}, 8.0) as r:
            return r.read()


ADAPTERS: dict[str, type[RobotAdapter]] = {}


def register(kind: str, cls: type[RobotAdapter]) -> None:
    ADAPTERS[kind] = cls


def make(kind: str, url: str) -> RobotAdapter:
    try:
        return ADAPTERS[kind](url)
    except KeyError:
        raise ValueError(f"onbekende soort robot '{kind}' (bekend: {', '.join(sorted(ADAPTERS))})") from None


register(OpenAgbotAdapter.kind, OpenAgbotAdapter)
