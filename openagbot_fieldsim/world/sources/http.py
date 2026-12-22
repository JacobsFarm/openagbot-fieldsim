"""Downloaden met cache. Alles wat de wereldbouwer ophaalt komt in worlds/<naam>/cache/, zodat opnieuw bouwen
offline kan en een wereld na één keer downloaden zonder internet werkt."""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

USER_AGENT = "openagbot-fieldsim/0.1 (Bruut OpenAgbot simulator)"


def fetch(url: str, cache_dir: str | None = None, timeout: float = 60.0, retries: int = 3) -> bytes:
    path = None
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
        path = os.path.join(cache_dir, hashlib.sha1(url.encode("utf-8")).hexdigest()[:20])
        if os.path.exists(path):
            with open(path, "rb") as fh:
                return fh.read()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            if path:
                with open(path, "wb") as fh:
                    fh.write(data)
                with open(path + ".url", "w", encoding="utf-8") as fh:
                    fh.write(url)
            return data
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"downloaden mislukt: {url}: {last}")


def fetch_json(url: str, cache_dir: str | None = None) -> dict:
    return json.loads(fetch(url, cache_dir).decode("utf-8"))


def split_bbox(bbox: str, lat_deg: float = 0.012, lon_deg: float = 0.018) -> list[str]:
    """Groot kader ("lon0,lat0,lon1,lat1") in blokken van ruwweg 1,3 km; een klein kader (tot 2 blokken) blijft heel."""
    x0, y0, x1, y1 = (float(v) for v in bbox.split(","))
    nx, ny = math.ceil((x1 - x0) / lon_deg), math.ceil((y1 - y0) / lat_deg)
    if nx <= 2 and ny <= 2:
        return [bbox]
    xs = [x0 + (x1 - x0) * i / nx for i in range(nx + 1)]
    ys = [y0 + (y1 - y0) * j / ny for j in range(ny + 1)]
    return [f"{xs[i]:.6f},{ys[j]:.6f},{xs[i + 1]:.6f},{ys[j + 1]:.6f}" for j in range(ny) for i in range(nx)]


def fetch_features_bbox(url: str, bbox: str, cache_dir: str | None = None) -> list[dict]:
    """fetch_features voor een url met {bbox}. PDOK is traag op grote kaders met veel pagina's: in blokken naast elkaar
    gaat het veel sneller. Een object dat in meer blokken ligt komt er één keer uit."""
    boxes = split_bbox(bbox)
    if len(boxes) == 1:
        return fetch_features(url.format(bbox=bbox), cache_dir)
    seen, out = set(), []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for part in pool.map(lambda b: fetch_features(url.format(bbox=b), cache_dir), boxes):
            for g in part:
                key = g.get("id") or json.dumps(g.get("geometry"))[:400]
                if key not in seen:
                    seen.add(key)
                    out.append(g)
    return out


def fetch_features(url: str, cache_dir: str | None = None, max_pages: int = 50) -> list[dict]:
    """OGC API Features: alle pagina's volgen (rel=next)."""
    out = []
    for _ in range(max_pages):
        page = fetch_json(url, cache_dir)
        out += page.get("features", [])
        nxt = [link["href"] for link in page.get("links", []) if link.get("rel") == "next"]
        if not nxt:
            break
        url = nxt[0]
    return out
