"""API van de vloot: echte robots toevoegen, live volgen en commando's sturen.

  GET    /api/fleet                         alle robots met hun stand (zonder spoor; dat gaat over /ws)
  POST   /api/fleet {name, url, kind?, color?}   robot toevoegen
  PUT    /api/fleet/{id} {name?, url?, color?, kind?, enabled?}
  DELETE /api/fleet/{id}
  POST   /api/fleet/probe {url, kind?}      adres testen zonder iets te bewaren
  POST   /api/fleet/stop                    ALLE robots stoppen
  POST   /api/fleet/{id}/stop               deze robot stoppen
  POST   /api/fleet/{id}/trail/clear        gereden spoor wissen
  GET    /api/fleet/{id}/missions           missies die op de robot staan
  POST   /api/fleet/{id}/mission/start {name, resume?, max_kmh?, confirm}   rijdt weg: `confirm` moet true zijn
  POST   /api/fleet/{id}/mission/stop
  POST   /api/fleet/{id}/map                veiligheidskaart van de geladen wereld naar de robot
  POST   /api/fleet/{id}/video {on}         camerabeeld toestaan (opt-in) of uitzetten
  GET    /api/fleet/{id}/video              MJPEG via de sim, alleen als het beeld aan staat; één kijker tegelijk
  GET    /api/fleet/{id}/photo              één foto op verzoek

De live stand (omgerekend naar de geladen wereld) zit in het bericht van /ws onder `fleet`. Hoe vaak er gemeten
wordt en hoe groot het beeld is hangt af van de datastand per robot (`data_mode`: zuinig of normaal), zie
fleet/model.py. Beelden en detectiefoto's die de robot zelf bewaart worden niet gesynchroniseerd.
"""
from __future__ import annotations

import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from openagbot_fieldsim.app import SimApp
from openagbot_fieldsim.fleet import RobotError, adapters
from openagbot_fieldsim.fleet.model import clean_url


class NewRobot(BaseModel):
    name: str
    url: str
    kind: str = "openagbot"
    color: str | None = None
    data_mode: str | None = None


class EditRobot(BaseModel):
    name: str | None = None
    url: str | None = None
    kind: str | None = None
    color: str | None = None
    enabled: bool | None = None
    data_mode: str | None = None


class Video(BaseModel):
    on: bool


class Probe(BaseModel):
    url: str
    kind: str = "openagbot"


class MissionStart(BaseModel):
    name: str
    resume: bool = False
    max_kmh: float | None = None
    confirm: bool = False


def register(app: FastAPI, sim_app: SimApp) -> None:
    fleet = sim_app.fleet

    def link(robot_id: str):
        try:
            return fleet.get(robot_id)
        except KeyError as e:
            raise HTTPException(404, str(e.args[0]))

    def robot_call(fn, *args, **kw):
        """Een commando naar de robot; zijn weigering of stilte wordt een nette fout voor de UI."""
        try:
            return fn(*args, **kw)
        except RobotError as e:
            raise HTTPException(502, str(e))

    def frame_terrain():
        sim = sim_app.sim
        return (None, None) if sim is None else (sim.world.frame, sim.terrain)

    @app.get("/api/fleet")
    def fleet_list():
        d = fleet.snapshot(*frame_terrain())
        for r in d["robots"]:
            r.pop("trail", None)
        return d

    @app.post("/api/fleet")
    def fleet_add(body: NewRobot):
        try:
            l = fleet.add(body.name, body.url, body.kind, body.color, data_mode=body.data_mode)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"status": "ok", "robot": l.config.to_dict()}

    @app.post("/api/fleet/probe")
    def fleet_probe(body: Probe):
        try:
            a = adapters.make(body.kind, clean_url(body.url))
        except ValueError as e:
            raise HTTPException(400, str(e))
        tel = robot_call(a.telemetry)
        try:
            info = a.info()
        except RobotError:
            info = {}
        pose = None
        frame, terrain = frame_terrain()
        if frame is not None and tel.has_position:
            from openagbot_fieldsim.fleet.manager import _in_terrain
            x, y = frame.to_xy(tel.lat, tel.lon)
            pose = {"x": round(x, 2), "y": round(y, 2), "in_world": _in_terrain(terrain, x, y)}
        return {"status": "ok", "info": info, "fix": tel.fix, "fix_label": tel.fix_label,
                "has_position": tel.has_position, "pose": pose}

    @app.post("/api/fleet/stop")
    def fleet_stop_all():
        return {"status": "ok", "robots": fleet.stop_all()}

    @app.put("/api/fleet/{robot_id}")
    def fleet_edit(robot_id: str, body: EditRobot):
        link(robot_id)
        try:
            l = fleet.update(robot_id, **body.model_dump())
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"status": "ok", "robot": l.config.to_dict()}

    @app.delete("/api/fleet/{robot_id}")
    def fleet_remove(robot_id: str):
        link(robot_id)
        fleet.remove(robot_id)
        return {"status": "ok"}

    @app.post("/api/fleet/{robot_id}/stop")
    def fleet_stop(robot_id: str):
        l = link(robot_id)
        r = robot_call(l.adapter.stop)
        l.kick()
        return {"status": "ok", "robot": r}

    @app.post("/api/fleet/{robot_id}/trail/clear")
    def fleet_trail_clear(robot_id: str):
        link(robot_id).clear_trail()
        return {"status": "ok"}

    @app.get("/api/fleet/{robot_id}/missions")
    def fleet_missions(robot_id: str):
        return {"missions": robot_call(link(robot_id).adapter.missions)}

    @app.post("/api/fleet/{robot_id}/mission/start")
    def fleet_mission_start(robot_id: str, body: MissionStart):
        l = link(robot_id)
        if not body.confirm:
            raise HTTPException(400, "een missie starten laat de echte robot wegrijden: stuur confirm = true mee")
        r = robot_call(l.adapter.mission_start, body.name, body.resume, body.max_kmh)
        l.clear_trail()
        l.kick()
        return {"status": "started", "robot": r}

    @app.post("/api/fleet/{robot_id}/mission/stop")
    def fleet_mission_stop(robot_id: str):
        l = link(robot_id)
        r = robot_call(l.adapter.mission_stop)
        l.kick()
        return {"status": "ok", "robot": r}

    @app.post("/api/fleet/{robot_id}/map")
    def fleet_map(robot_id: str):
        """Veiligheidskaart (sloten, verboden gebieden) van de geladen wereld naar deze robot. Start niets."""
        if sim_app.sim is None:
            raise HTTPException(503, "geen wereld geladen")
        return {"status": "ok", "sent": robot_call(link(robot_id).adapter.send, sim_app.kaart())}

    # ------------------------------------------------------------------ camera: alleen op verzoek
    @app.post("/api/fleet/{robot_id}/video")
    def fleet_video_toggle(robot_id: str, body: Video):
        l = link(robot_id)
        if body.on and "camera" not in l.adapter.capabilities:
            raise HTTPException(400, f"{l.adapter.label} heeft geen camera")
        l.set_video(body.on)
        return {"status": "ok", "video_on": l.video_on}

    @app.get("/api/fleet/{robot_id}/video")
    def fleet_video(robot_id: str):
        """Het beeld loopt via de sim, zodat de datastand (maat, fps, tijdslimiet) en de teller altijd gelden.
        Een nieuwe kijker sluit de vorige stroom: er gaat nooit twee keer hetzelfde beeld over 4G."""
        l = link(robot_id)
        if not l.video_on:
            raise HTTPException(409, "camerabeeld staat uit: zet het eerst aan (opt-in)")
        v = l.video_settings()
        upstream = robot_call(l.adapter.video, v["breedte"], v["fps"], v["kwaliteit"])
        with l._lock:
            l.video_gen += 1
            gen = l.video_gen

        def chunks():
            try:
                while l.video_on and l.video_gen == gen:
                    try:
                        data = upstream.read1(16384) if hasattr(upstream, "read1") else upstream.read(16384)
                    except OSError:
                        break
                    if not data:
                        break
                    l.count("video", len(data))
                    yield data
            finally:
                try:
                    upstream.close()
                except OSError:
                    pass

        ctype = upstream.headers.get("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        return StreamingResponse(chunks(), media_type=ctype, headers={"Cache-Control": "no-store"})

    @app.get("/api/fleet/{robot_id}/photo")
    def fleet_photo(robot_id: str):
        """Eén foto, alleen als je erom vraagt. Kost ongeveer één beeld (~20-60 kB)."""
        l = link(robot_id)
        v = l.video_settings()
        jpg = robot_call(l.adapter.photo, max(v["breedte"], 640), 70)
        l.count("photo", len(jpg))
        return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store",
                                                                "X-Taken": str(round(time.time(), 1))})
