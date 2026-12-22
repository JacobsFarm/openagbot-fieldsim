"""API van de wizard "Nieuwe boerderij": plaats zoeken, percelen aantikken, boerderij maken.

  GET  /api/setup                                  is dit de eerste keer (nog geen eigen boerderij)?
  GET  /api/setup/search?q=&country=NL|BE          plaats, adres of postcode -> [{label, lat, lon, zoom}]
  GET  /api/setup/parcels?lon0&lat0&lon1&lat1      percelen in beeld (NL, Vlaanderen, Wallonië)
  POST /api/setup/create {label, fields, yard}     world.json maken en bouwen; voortgang via GET /api/world/build

Alleen het gezochte adres en het kaartkader gaan naar de kaartdiensten, nooit welke velden je kiest.
"""
from __future__ import annotations

import os
import threading

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from openagbot_fieldsim.world import new_farm
from openagbot_fieldsim.world.sources import parcels as src


class SetupField(BaseModel):
    name: str = ""
    crop: str = ""
    source: str = ""
    year: int | str | None = None
    polygon: list[list[float]]
    holes: list[list[list[float]]] = []


class SetupBody(BaseModel):
    label: str
    fields: list[SetupField]
    yard: list[float] | None = None              # [lat, lon]


def register(app: FastAPI, sim_app) -> None:
    lock = threading.Lock()

    @app.get("/api/setup")
    def setup():
        own = [w for w in sim_app.list_worlds() if w["name"] != "example"]
        return {"first_run": not own, "max_span_m": new_farm.MAX_SPAN_M}

    @app.get("/api/setup/search")
    def search(q: str, country: str = "NL"):
        try:
            return {"results": src.search(q, country)}
        except (RuntimeError, KeyError, ValueError):
            raise HTTPException(502, "Zoeken lukt nu niet. Is er internet? Je kunt ook zelf op de kaart inzoomen.")

    @app.get("/api/setup/parcels")
    def parcels(lon0: float, lat0: float, lon1: float, lat1: float):
        try:
            return src.parcels_in(lon0, lat0, lon1, lat1)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/setup/create")
    def create(body: SetupBody):
        label = body.label.strip()
        if not label:
            raise HTTPException(400, "geef je boerderij een naam")
        with lock:                               # dubbelklik: niet twee keer dezelfde map
            if sim_app.build_status["running"]:
                raise HTTPException(409, "er wordt al een boerderij gebouwd")
            root = sim_app.settings.worlds_dir
            name = new_farm.free_name(root, label)
            try:
                world = new_farm.farm_world(name, label, [f.model_dump() for f in body.fields], body.yard)
            except (ValueError, IndexError) as e:
                raise HTTPException(400, str(e))
            world.save(os.path.join(root, name))
            sim_app.build_world(name)
        return {"status": "ok", "world": name, "fields": len(world.fields)}
