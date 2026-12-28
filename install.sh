#!/bin/sh
# Install or update BroBot. Run it as your normal user: ./install.sh
set -eu

APP=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
ENV_FILE="$APP/.env"
PYTHON="$APP/.venv/bin/python"
UNIT=/etc/systemd/system/brobot.service
DEFAULT_MODEL=qwen2.5:3b
DEFAULT_PORT=8000
DEFAULT_OLLAMA_URL=http://127.0.0.1:11434
SERVICE=yes
MODEL=
PORT=

usage() {
    cat <<'TEXT'
Usage: ./install.sh [options]

  --model NAME    Ollama model to use (default: qwen2.5:3b). After the first start,
                  the model chosen in the dashboard settings counts
  --port NUMBER   port of the dashboard (default: 8000)
  --no-service    do not install the systemd service, so sudo is not needed
  -h, --help      show this text

Run it again after "git pull" to update. Your settings and data are kept.
TEXT
}

say() { printf '\n==> %s\n' "$*"; }
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }
confirm() {
    printf '%s [y/N] ' "$1"
    read -r answer || answer=
    case "$answer" in [yY]*) return 0 ;; *) return 1 ;; esac
}
setting() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; }
change_setting() {
    if grep -q "^$1=" "$ENV_FILE"; then
        sed -i "s|^$1=.*|$1=$2|" "$ENV_FILE"
    else
        printf '\n%s=%s\n' "$1" "$2" >> "$ENV_FILE"
    fi
}
# The address where the dashboard answers on this machine.
dashboard_host() {
    host=$(setting BIND_HOST)
    case "$host" in ''|0.0.0.0) echo 127.0.0.1 ;; *) echo "$host" ;; esac
}

read_options() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --model) [ $# -ge 2 ] || fail "--model needs a name"; MODEL=$2; shift ;;
            --port) [ $# -ge 2 ] || fail "--port needs a number"; PORT=$2; shift ;;
            --no-service) SERVICE=no ;;
            -h|--help) usage; exit 0 ;;
            *) usage >&2; fail "unknown option: $1" ;;
        esac
        shift
    done
    case "$MODEL" in *[!A-Za-z0-9_.:/-]*) fail "this is not a model name: $MODEL" ;; esac
    case "$PORT" in *[!0-9]*) fail "this is not a port: $PORT" ;; esac
    [ -z "$PORT" ] || { [ "$PORT" -ge 1024 ] && [ "$PORT" -le 65535 ]; } || fail "choose a port from 1024 to 65535"
}

check_system() {
    [ "$(uname -s)" = Linux ] || fail "BroBot runs on Linux only."
    [ "$(id -u)" -ne 0 ] || fail "run this as your normal user, without sudo. It asks for sudo when needed."
    case "$APP" in *[!A-Za-z0-9_./-]*) fail "move this folder to a path without spaces or special characters: $APP" ;; esac
    command -v python3 >/dev/null || fail "Python is missing. Try: sudo apt install python3 python3-venv"
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || fail "Python 3.12 or newer is needed. You have: $(python3 --version)"
    python3 -c 'import ensurepip, venv' 2>/dev/null || fail "Python venv is missing. Try: sudo apt install python3-venv"
    command -v curl >/dev/null || fail "curl is missing. Try: sudo apt install curl"
    [ "$SERVICE" = yes ] || return 0
    command -v systemctl >/dev/null || fail "systemd is missing. Use --no-service and start BroBot yourself."
    command -v sudo >/dev/null || fail "sudo is missing. Use --no-service and start BroBot yourself."
}

install_packages() {
    say "Installing the Python packages in .venv"
    # Also repairs it after an interrupted run or a Python upgrade.
    "$PYTHON" -m pip --version >/dev/null 2>&1 || python3 -m venv --clear "$APP/.venv"
    "$PYTHON" -m pip install --quiet --disable-pip-version-check -r "$APP/requirements.txt"
}

write_settings() {
    if [ ! -f "$ENV_FILE" ]; then
        say "Creating .env (dry run is on, so your emails and calendar are not changed)"
        final=$ENV_FILE
        ENV_FILE="$final.new"
        (umask 077; cp "$APP/.env.example" "$ENV_FILE")
        zone=$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || true)
        change_setting TIMEZONE "${zone:-UTC}"
        cores=$(nproc)
        [ "$cores" -le 16 ] || cores=16
        change_setting OLLAMA_THREADS "$([ "$cores" -gt 1 ] && echo $((cores - 1)) || echo 1)"
        mv "$ENV_FILE" "$final"
        ENV_FILE=$final
    fi
    chmod 600 "$ENV_FILE"
    mkdir -p -m 700 "$APP/data" "$APP/secrets"
}

choose_port() {
    current=$(setting BIND_PORT)
    PORT=${PORT:-${current:-$DEFAULT_PORT}}
    if [ "$SERVICE" = yes ] && [ "$PORT" = "$current" ] && systemctl is-active --quiet brobot; then return; fi
    if python3 -c 'import socket, sys; sys.exit(socket.socket().connect_ex((sys.argv[1], int(sys.argv[2]))))' "$(dashboard_host)" "$PORT"; then
        fail "port $PORT is already used by another program. Choose another one, for example: ./install.sh --port 8001"
    fi
    change_setting BIND_PORT "$PORT"
}

set_password() {
    case "$(setting DASHBOARD_PASSWORD_HASH)" in scrypt:*) return ;; esac
    say "Choose the password of the dashboard"
    (cd "$APP" && "$PYTHON" -m scripts.set_password)
}

prepare_ollama() {
    if ! command -v ollama >/dev/null; then
        say "Ollama, which runs the AI model on this machine, is not installed"
        confirm "Download and run its official installer from https://ollama.com/install.sh?" \
            || fail "install Ollama from https://ollama.com and run ./install.sh again."
        installer=$(mktemp)
        curl -fsSL -o "$installer" https://ollama.com/install.sh || fail "the download failed. Check your connection and try again."
        sh "$installer"
        rm -f "$installer"
    fi
    url=$(setting OLLAMA_URL)
    url=${url:-$DEFAULT_OLLAMA_URL}
    chosen=$MODEL
    [ -n "$MODEL" ] || MODEL=$(setting OLLAMA_MODEL)
    MODEL=${MODEL:-$DEFAULT_MODEL}
    tries=0
    until curl -fsS -o /dev/null "$url/api/version" 2>/dev/null; do
        tries=$((tries + 1))
        [ "$tries" -lt 15 ] || fail "Ollama does not answer at $url. Start it with: sudo systemctl start ollama"
        sleep 1
    done
    if ! ollama show "$MODEL" >/dev/null 2>&1; then
        say "Downloading the AI model $MODEL (about 2 GB for the default model)"
        ollama pull "$MODEL" || fail "the model $MODEL could not be downloaded. Check its name and your connection."
    fi
    change_setting OLLAMA_MODEL "$MODEL"
    if [ -n "$chosen" ] && [ -f "$APP/data/assistant.db" ]; then
        echo "Also select $MODEL in the dashboard, under Settings: that choice counts."
    fi
}

install_service() {
    say "Installing the service (sudo may ask for your password)"
    unit=$(mktemp)
    sed "s|@USER@|$(id -un)|g; s|@APP@|$APP|g" "$APP/systemd/brobot.service" > "$unit"
    sudo install -m 644 "$unit" "$UNIT"
    rm -f "$unit"
    sudo systemctl daemon-reload
    sudo systemctl enable --quiet brobot
    sudo systemctl restart brobot
    tries=0
    until curl -fsS -o /dev/null "http://$(dashboard_host):$PORT/" 2>/dev/null; do
        tries=$((tries + 1))
        [ "$tries" -lt 40 ] || fail "BroBot did not start. Look at the log: journalctl -u brobot -n 50"
        sleep 1
    done
}

finish() {
    say "BroBot is ready"
    if [ "$SERVICE" = no ]; then
        printf 'Start it with:  cd %s && .venv/bin/python -m app.main\n' "$APP"
    fi
    cat <<TEXT
On this machine, open:  http://localhost:$PORT
From another computer, keep this running and open the same address there:
  ssh -N -L $PORT:127.0.0.1:$PORT $(id -un)@$(hostname)
Time zone: $(setting TIMEZONE) (you can change it in .env)
Next step: connect Google, see docs/google.md
TEXT
}

read_options "$@"
check_system
install_packages
write_settings
choose_port
set_password
prepare_ollama
[ "$SERVICE" = no ] || install_service
finish
