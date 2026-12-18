"""Updates van de geïnstalleerde FieldSim via Velopack (zelfde aanpak als ai-detector op Windows).

De setup (OpenAgbotFieldSim-win-Setup.exe uit de GitHub-release) installeert naar %LOCALAPPDATA%\\OpenAgbotFieldSim\\current.
Bij het starten kijkt de sim of er op GitHub een nieuwere release is; de gebruiker kiest zelf wanneer hij downloadt en
herstart. Er wordt niets stil geïnstalleerd. Alleen het nieuwe pakket komt binnen, de werelden en instellingen staan
in een eigen datamap (zie settings.py) en blijven staan.

Buiten een Velopack-installatie (python -m openagbot_fieldsim, of de losse dist-map) doet dit niets.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable

log = logging.getLogger(__name__)

REPO_URL = "https://github.com/JacobsFarm/openagbot-fieldsim"


def run_velopack_hooks() -> None:
    """Moet als eerste in main(): Velopack start de .exe kort met eigen argumenten bij installeren/updaten/verwijderen."""
    try:
        import velopack
    except ImportError:
        return
    try:
        velopack.App().run()
    except Exception as e:                       # buiten een installatie mag dit nooit het starten tegenhouden
        log.debug("velopack: %s", e)


class Updater:
    def __init__(self, repo_url: str = REPO_URL, prerelease: bool = False):
        self.repo_url = repo_url
        self.prerelease = prerelease
        self.on_quit: Callable[[], None] | None = None    # zet __main__: venster/server netjes sluiten
        self._lock = threading.Lock()
        self._info = None
        self._mgr = None
        self.state = "idle"          # idle | checking | available | downloading | ready | applying | error | none
        self.progress = 0
        self.error = ""
        self.available = None
        try:
            import velopack
            self._mgr = velopack.UpdateManager(velopack.GithubSource(repo_url, None, prerelease))
            self.current = self._mgr.get_current_version()
        except Exception as e:                   # niet geïnstalleerd met Velopack (ontwikkelen, losse map)
            log.debug("geen Velopack-installatie: %s", e)
            self.current = None

    @property
    def installed(self) -> bool:
        return self._mgr is not None

    def status(self) -> dict:
        return {"installed": self.installed, "current": self.current, "available": self.available,
                "state": self.state, "progress": self.progress, "error": self.error, "repo": self.repo_url}

    def _bg(self, fn) -> None:
        threading.Thread(target=fn, daemon=True, name="updater").start()

    def check(self, background: bool = True) -> dict:
        if not self.installed or self.state in ("checking", "downloading", "applying"):
            return self.status()

        def work():
            with self._lock:
                self.state, self.error = "checking", ""
                try:
                    info = self._mgr.check_for_updates()
                    self._info = info
                    self.available = info.TargetFullRelease.Version if info else None
                    self.state = "available" if info else "none"
                except Exception as e:           # geen internet, GitHub-limiet: rustig melden, niets kapot
                    self.state, self.error = "error", f"controleren mislukt: {e}"
                    log.warning("update controleren: %s", e)

        if background:
            self._bg(work)
        else:
            work()
        return self.status()

    def download(self) -> dict:
        if self._info is None or self.state not in ("available", "error"):
            return self.status()

        def progress(p):
            self.progress = int(p)

        def work():
            with self._lock:
                self.state, self.error, self.progress = "downloading", "", 0
                try:
                    self._mgr.download_updates(self._info, progress)
                    self.state, self.progress = "ready", 100
                except Exception as e:           # de draaiende versie blijft gewoon staan
                    self.state, self.error = "error", f"downloaden mislukt: {e}"
                    log.warning("update downloaden: %s", e)

        self._bg(work)
        return self.status()

    def apply(self) -> dict:
        """Velopack wacht tot dit proces weg is, zet de nieuwe versie neer en start hem opnieuw."""
        if self.state != "ready" or self._info is None:
            return self.status()
        self.state = "applying"
        try:
            self._mgr.wait_exit_then_apply_updates(self._info, False, True, [])
        except Exception as e:
            self.state, self.error = "error", f"installeren mislukt: {e}"
            return self.status()
        if self.on_quit:
            threading.Timer(0.5, self.on_quit).start()     # eerst het antwoord naar de UI, dan afsluiten
        return self.status()


def register(app, sim_app) -> None:
    # __main__ zet sim_app.updater (met on_quit); in tests en zonder installatie een lege die niets doet
    up: Updater = getattr(sim_app, "updater", None) or Updater()

    @app.get("/api/update")
    def update_status():
        return up.status()

    @app.post("/api/update/check")
    def update_check():
        return up.check()

    @app.post("/api/update/download")
    def update_download():
        return up.download()

    @app.post("/api/update/apply")
    def update_apply():
        return up.apply()
