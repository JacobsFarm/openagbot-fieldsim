#!/usr/bin/env bash
# Start OpenAgbot FieldSim op een Jetson (Ubuntu, aarch64) of andere Linux-machine.
#
# Gebruik:   ./start_simworld.sh                   (sim + OpenAgbot, opent Chromium als er een scherm is)
#            ./start_simworld.sh --headless        (alleen de server, bv. via SSH)
#            ./start_simworld.sh --world NAAM      (andere wereld; alle opties gaan door naar de sim)
#            ./start_simworld.sh --setup           (alleen .venv aanmaken/bijwerken en UI bouwen, niet starten)
#
# Eenmalig: chmod +x start_simworld.sh
#
# De Jetson heeft vaak Python 3.8/3.10; de sim wil 3.11+. Daarom maakt dit script met uv een .venv
# met Python 3.12 (uv haalt die zelf op). uv wordt geinstalleerd als het er nog niet is.
#
# OpenAgbot-map: FIELDSIM_AGBOT_DIR, of agbot_dir in settings.json, anders zoekt het script
# ../Bruut_OpenAgbot en ~/Bruut_OpenAgbot.
#
# Vanaf een laptop meekijken (sim en robot-UI luisteren alleen op 127.0.0.1):
#   ssh -L 8765:localhost:8765 -L 8005:localhost:8005 gebruiker@jetson
#   en dan op de laptop http://localhost:8765  (8005 = agbot_port uit settings.json, standaard 8000)

set -u
cd "$(dirname "$(readlink -f "$0")")" || exit 1
HERE="$(pwd)"

SETUP_ONLY=0
ARGS=()
for arg in "$@"; do
    case "$arg" in
        --setup)   SETUP_ONLY=1 ;;
        -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
        *)         ARGS+=("$arg") ;;
    esac
done

# --- uv ---
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
    echo "[sim] uv niet gevonden, installeren naar ~/.local/bin"
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh || { echo "[sim] uv installeren mislukt"; exit 1; }
    else
        echo "[sim] curl ontbreekt: sudo apt install curl   (of: pip3 install --user uv)"; exit 1
    fi
fi

# --- .venv met Python 3.12 ---
PY="$HERE/.venv/bin/python"
if [ ! -x "$PY" ]; then
    # Een .venv van Windows (Scripts/python.exe) werkt hier niet: opnieuw maken
    [ -d .venv ] && echo "[sim] bestaande .venv is niet voor Linux, opnieuw maken" && rm -rf .venv
    echo "[sim] .venv maken met Python 3.12"
    uv venv --python 3.12 .venv || exit 1
    NEED_INSTALL=1
else
    NEED_INSTALL=0
fi
# Opnieuw installeren als pyproject.toml nieuwer is dan de laatste installatie
if [ "$NEED_INSTALL" = 1 ] || [ ! -f .venv/.installed ] || [ pyproject.toml -nt .venv/.installed ]; then
    echo "[sim] pakketten installeren (eerste keer duurt even)"
    # Zonder [app]: pywebview heeft op de Jetson GTK/Qt nodig, de sim valt dan terug op de browser
    VIRTUAL_ENV="$HERE/.venv" uv pip install -e . || exit 1
    touch .venv/.installed
fi

# --- UI (openagbot_fieldsim/static, niet in git) ---
if [ ! -f openagbot_fieldsim/static/index.html ]; then
    if command -v npm >/dev/null 2>&1 && node -e 'process.exit(parseInt(process.versions.node) >= 18 ? 0 : 1)' 2>/dev/null; then
        echo "[sim] UI bouwen"
        ( cd ui && npm install && npm run build ) || { echo "[sim] UI bouwen mislukt"; exit 1; }
    else
        echo "[sim] De UI is nog niet gebouwd en Node 18+ ontbreekt."
        echo "      Kopieer openagbot_fieldsim/static van je Windows-pc naar $HERE/openagbot_fieldsim/static"
        echo "      of installeer Node 18+ (bv. via nvm) en start dit script opnieuw."
        exit 1
    fi
fi

[ "$SETUP_ONLY" = 1 ] && { echo "[sim] setup klaar"; exit 0; }

# --- OpenAgbot-map ---
if [ -z "${FIELDSIM_AGBOT_DIR:-}" ] && ! grep -q '"agbot_dir"' settings.json 2>/dev/null; then
    for d in "$HERE/../Bruut_OpenAgbot" "$HOME/Bruut_OpenAgbot"; do
        if [ -d "$d/app" ]; then
            FIELDSIM_AGBOT_DIR="$(readlink -f "$d")"
            export FIELDSIM_AGBOT_DIR
            break
        fi
    done
fi
case " ${ARGS[*]-} " in
    *" --no-agbot "*) ;;
    *)
        if [ -z "${FIELDSIM_AGBOT_DIR:-}" ] && ! grep -q '"agbot_dir"' settings.json 2>/dev/null; then
            echo "[sim] OpenAgbot niet gevonden. Zet FIELDSIM_AGBOT_DIR=/pad/naar/Bruut_OpenAgbot"
            echo "      of start met --no-agbot om alleen de wereld te bekijken."
            exit 1
        fi
        echo "[sim] OpenAgbot: ${FIELDSIM_AGBOT_DIR:-uit settings.json}"
        ;;
esac

# --- Weergave: browser met scherm, anders headless ---
case " ${ARGS[*]-} " in
    *" --headless "*|*" --browser "*) ;;
    *)
        if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then ARGS+=("--browser"); else ARGS+=("--headless"); fi
        ;;
esac

# Geen conda/systeem-paden laten doorlekken naar de venv-Python
unset PYTHONHOME PYTHONPATH

echo "[sim] starten (Ctrl+C om te stoppen)"
exec "$PY" -m openagbot_fieldsim "${ARGS[@]}"
