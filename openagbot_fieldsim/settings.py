"""Instellingen en paden. Volgorde: omgevingsvariabele > settings.json naast de werelden > standaard.

  FIELDSIM_AGBOT_DIR   map van de OpenAgbot-software (Bruut_OpenAgbot), standaard F:/Agbot/Bruut_OpenAgbot
  FIELDSIM_HOME        map met worlds/ en runtime/, standaard de projectmap (of naast de .exe); in een geïnstalleerde
                       versie (Velopack) %LOCALAPPDATA%\OpenAgbot FieldSim data, want de programmamap wordt bij een
                       update vervangen
  FIELDSIM_PORT        poort van de sim-UI/API, standaard 8765
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))


# Map van het programma zelf: naast de .exe (PyInstaller) of de projectmap. Hier staan de meegeleverde agbot/ en
# worlds/example/.
APP_DIR = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(PACKAGE_DIR)


def is_installed() -> bool:
    """Geïnstalleerd met de Velopack-setup: <root>/current/openagbot-fieldsim.exe naast <root>/Update.exe."""
    return (getattr(sys, "frozen", False) and os.path.basename(APP_DIR).lower() == "current"
            and os.path.isfile(os.path.join(os.path.dirname(APP_DIR), "Update.exe")))


def _default_home() -> str:
    if is_installed():                           # current/ wordt bij elke update vervangen: data apart houden
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "OpenAgbot FieldSim data")
    return APP_DIR                               # projectmap, of naast de losse .exe


def seed_example_world(home: str) -> None:
    """Voorbeeldwereld uit het programma in de datamap zetten. world.json komt altijd mee (bronbestand, kan per
    versie beter worden); eigen werk (farm.json, missies, backups) wordt nooit overschreven."""
    src = os.path.join(APP_DIR, "worlds", "example")
    dst = os.path.join(home, "worlds", "example")
    if os.path.abspath(src) == os.path.abspath(dst) or not os.path.isdir(src):
        return
    for root, _dirs, files in os.walk(src):
        out = os.path.join(dst, os.path.relpath(root, src))
        os.makedirs(out, exist_ok=True)
        for name in files:
            target = os.path.join(out, name)
            if name == "world.json" and root == src or not os.path.exists(target):
                shutil.copy2(os.path.join(root, name), target)


@dataclass
class Settings:
    home: str
    agbot_dir: str
    ui_port: int = 8765
    agbot_port: int = 8000
    gnss_port: int = 5101
    steering_port: int = 5102
    can_port: int = 5103
    world: str = "example"
    start_agbot: bool = True
    worlds_root: str | None = None     # andere map met werelden (standaard <home>/worlds)
    fleet_autostart: bool = True       # verbinden met de robots uit fleet.json (uit in tests)

    @property
    def worlds_dir(self) -> str:
        return self.worlds_root or os.path.join(self.home, "worlds")

    @property
    def runtime_dir(self) -> str:
        return os.path.join(self.home, "runtime")

    @property
    def static_dir(self) -> str:
        return os.path.join(PACKAGE_DIR, "static")

    def save(self) -> None:
        os.makedirs(self.home, exist_ok=True)
        data = {k: v for k, v in asdict(self).items() if k != "home" and v is not None}
        with open(os.path.join(self.home, "settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=2)


def default_world(home: str) -> str:
    """Wereld die bij het opstarten laadt: 'world' in settings.json (standaard 'example')."""
    path = os.path.join(home, "settings.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh).get("world") or "example"
    except (OSError, ValueError):
        return "example"


def set_default_world(home: str, name: str) -> None:
    """Alleen 'world' in settings.json aanpassen; de rest van het bestand blijft zoals het is."""
    path = os.path.join(home, "settings.json")
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    data["world"] = name
    os.makedirs(home, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


def load_settings() -> Settings:
    home = os.environ.get("FIELDSIM_HOME") or _default_home()
    data = {}
    path = os.path.join(home, "settings.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    # Meegeleverde OpenAgbot (naast de .exe, zie packaging/build_exe.py --with-agbot) gaat voor de vaste map
    bundled = os.path.join(APP_DIR, "agbot")
    default_agbot = bundled if os.path.isdir(os.path.join(bundled, "app")) else r"F:\Agbot\Bruut_OpenAgbot"
    seed_example_world(home)
    s = Settings(home=home, agbot_dir=data.get("agbot_dir") or default_agbot)
    for key in ("ui_port", "agbot_port", "gnss_port", "steering_port", "can_port", "world", "start_agbot",
                "worlds_root", "fleet_autostart"):
        if key in data:
            setattr(s, key, data[key])
    if os.environ.get("FIELDSIM_AGBOT_DIR"):
        s.agbot_dir = os.environ["FIELDSIM_AGBOT_DIR"]
    if os.environ.get("FIELDSIM_PORT"):
        s.ui_port = int(os.environ["FIELDSIM_PORT"])
    return s
