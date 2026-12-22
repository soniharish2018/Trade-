#!/usr/bin/env bash
# Index Desk: get the code from GitHub, install everything, run the server, and open an HTTPS tunnel to it.
# Works in Termux on Android and on Ubuntu/Debian. Run it again at any time to update the code and restart.
#
#   bash start.sh          install or update, start, print the addresses
#   bash start.sh stop     stop the server and the tunnel
#   bash start.sh logs     follow the logs
#   bash start.sh url      print the current HTTPS address
#
# Settings, as environment variables (all optional):
#   KITE_API_KEY, KITE_API_SECRET, HF_TOKEN   asked for on the first run when not set
#   CF_TUNNEL_TOKEN and PUBLIC_URL            your own Cloudflare tunnel, for an address that never changes
#   TUNNEL=none                               no tunnel; an app on the same phone can use http://localhost:8000
#   DIR (default ~/index-desk), BRANCH, PORT (default 8000), UPGRADE=1 to reinstall system packages
set -euo pipefail

GH_REPO=soniharish2018/Trade-
REPO="https://github.com/$GH_REPO.git"
DIR=${DIR:-$HOME/index-desk}
PORT=${PORT:-8000}
RUN="$DIR/.run"
LOGS="$DIR/logs"
ENVF="$DIR/backend/.env"

say() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
fail() { printf '\n\033[1;31m%s\033[0m\n' "$*" >&2; exit 1; }

if [[ "${PREFIX:-}" == *com.termux* ]]; then
  OS=termux
elif command -v apt-get >/dev/null 2>&1; then
  OS=debian
else
  fail "This script supports Termux on Android and Ubuntu/Debian."
fi
SUDO=""
if [ "$OS" = debian ] && [ "$(id -u)" -ne 0 ]; then SUDO=sudo; fi

# Each service runs in its own process group, restarted if it stops, so `stop` can end it and everything it started.
start_loop() {
  local name=$1
  shift
  nohup setsid bash -c 'echo $$ > "$0"; while true; do "$@"; echo "[$(date +%T)] stopped; restarting in 5 s"; sleep 5; done' \
    "$RUN/$name.pid" "$@" >> "$LOGS/$name.log" 2>&1 < /dev/null &
}
stop_loop() {
  local f="$RUN/$1.pid"
  if [ -f "$f" ]; then
    kill -- "-$(cat "$f")" 2>/dev/null || true
    rm -f "$f"
  fi
}
tunnel_url() {
  if [ -n "${PUBLIC_URL:-}" ]; then echo "${PUBLIC_URL%/}"; return; fi
  grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "$LOGS/tunnel.log" 2>/dev/null | tail -1 || true
}
get_env() { if [ -f "$ENVF" ]; then grep -E "^$1=" "$ENVF" | tail -1 | cut -d= -f2- || true; fi; }

case "${1:-start}" in
  stop)
    stop_loop tunnel
    stop_loop server
    if [ "$OS" = termux ]; then termux-wake-unlock 2>/dev/null || true; fi
    say "Stopped."
    exit 0 ;;
  logs) exec tail -n 40 -F "$LOGS/server.log" "$LOGS/tunnel.log" ;;
  url) tunnel_url; exit 0 ;;
  start) ;;
  *) fail "Usage: bash start.sh [start|stop|logs|url]" ;;
esac
if [ "$OS" = termux ]; then termux-wake-lock 2>/dev/null || true; fi

# ---------------------------------------------------------------- system packages (first run only)

if [ ! -f "$RUN/installed" ] || [ "${UPGRADE:-}" = 1 ]; then
  say "Installing system packages"
  if [ "$OS" = termux ]; then
    pkg update -y
    DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confnew upgrade
    pkg install -y git curl util-linux python postgresql cloudflared rust binutils clang make pkg-config libffi openssl \
      python-numpy python-cryptography
  else
    $SUDO apt-get update -qq
    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git curl python3 python3-venv python3-pip postgresql
    if [ "${TUNNEL:-}" != none ] && ! command -v cloudflared >/dev/null 2>&1; then
      curl -fsSL -o /tmp/cloudflared.deb \
        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$(dpkg --print-architecture).deb"
      $SUDO dpkg -i /tmp/cloudflared.deb
    fi
  fi
fi

# ---------------------------------------------------------------- code

say "Getting the code"
if [ -z "${BRANCH:-}" ]; then
  if curl -fsI "https://raw.githubusercontent.com/$GH_REPO/main/backend/pyproject.toml" >/dev/null 2>&1; then
    BRANCH=main
  else
    BRANCH=add-index-desk
  fi
fi
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" fetch -q origin "$BRANCH"
  git -C "$DIR" checkout -q "$BRANCH" 2>/dev/null || git -C "$DIR" checkout -q -b "$BRANCH" "origin/$BRANCH"
  git -C "$DIR" merge -q --ff-only "origin/$BRANCH" || fail "Your copy in $DIR has local changes; commit or discard them first."
elif [ -e "$DIR" ]; then
  fail "$DIR already exists and is not a copy of the repository. Move it away or set DIR to another folder."
else
  git clone -q -b "$BRANCH" "$REPO" "$DIR"
fi
mkdir -p "$RUN" "$LOGS"
cd "$DIR/backend"

# ---------------------------------------------------------------- Python packages

if [ "$OS" = termux ]; then
  PY=python
  # Rust packages (pydantic, orjson) need this to compile on Android.
  ANDROID_API_LEVEL=$(getprop ro.build.version.sdk)
  export ANDROID_API_LEVEL
  say "Installing Python packages (the first time, a phone compiles pydantic-core and orjson: allow 20-40 minutes)"
  echo "To watch the compiler work: swipe in from the left edge, open a new session and run: top"
else
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || fail "Python 3.12 or newer is needed (Ubuntu 24.04 or later)."
  [ -d "$DIR/.venv" ] || python3 -m venv "$DIR/.venv"
  PY="$DIR/.venv/bin/python"
  "$PY" -m pip install -q --upgrade pip
  say "Installing Python packages"
fi
# The dependency list comes from pyproject.toml. On Termux, numpy and cryptography come ready-built from pkg instead,
# and uvicorn runs without its optional compiled extras.
"$PY" - "$OS" > "$RUN/requirements.txt" <<'PYEOF'
import re, sys, tomllib
deps = tomllib.load(open("pyproject.toml", "rb"))["project"]["dependencies"]
for d in deps:
    name = re.split(r"[\[=<>~! ]", d, maxsplit=1)[0].lower()
    if sys.argv[1] == "termux":
        if name in ("numpy", "cryptography"):
            continue
        d = re.sub(r"\[.*?\]", "", d)
    print(d)
PYEOF
"$PY" -m pip install --progress-bar on -r "$RUN/requirements.txt"
touch "$RUN/installed"

rand() { "$PY" -c "import secrets; print(secrets.token_hex($1))"; }

# ---------------------------------------------------------------- database

say "Starting PostgreSQL"
if [ "$OS" = termux ]; then
  PGDATA="$PREFIX/var/lib/postgresql"
  [ -f "$PGDATA/PG_VERSION" ] || initdb -D "$PGDATA" > /dev/null
  pg_ctl -D "$PGDATA" status > /dev/null 2>&1 || pg_ctl -D "$PGDATA" -l "$PGDATA/server.log" -w start > /dev/null
  [ "$(psql -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='indexdesk'")" = 1 ] || createdb indexdesk
  DB_URL="postgresql://$(whoami)@127.0.0.1:5432/indexdesk"
else
  $SUDO systemctl start postgresql 2> /dev/null || $SUDO service postgresql start > /dev/null 2>&1 || true
  for _ in $(seq 1 30); do pg_isready -q -h 127.0.0.1 && break; sleep 1; done
  pgsql() {
    if [ "$(id -u)" -eq 0 ]; then su postgres -s /bin/sh -c "psql -v ON_ERROR_STOP=1 -tAc \"$1\""
    else sudo -u postgres psql -v ON_ERROR_STOP=1 -tAc "$1"; fi
  }
  DB_URL=$(get_env DATABASE_URL)
  if [ -z "$DB_URL" ]; then
    DB_PASS=$(rand 16)
    DB_URL="postgresql://indexdesk:$DB_PASS@127.0.0.1:5432/indexdesk"
  else
    DB_PASS=$(echo "$DB_URL" | sed -E 's|^postgresql://[^:]+:([^@]*)@.*|\1|')
  fi
  [ "$(pgsql "SELECT 1 FROM pg_roles WHERE rolname='indexdesk'")" = 1 ] || pgsql "CREATE ROLE indexdesk LOGIN" > /dev/null
  pgsql "ALTER ROLE indexdesk PASSWORD '$DB_PASS'" > /dev/null
  [ "$(pgsql "SELECT 1 FROM pg_database WHERE datname='indexdesk'")" = 1 ] || pgsql "CREATE DATABASE indexdesk OWNER indexdesk" > /dev/null
fi

# ---------------------------------------------------------------- settings (first run only)

if [ ! -f "$ENVF" ]; then
  say "Your keys (saved only in $ENVF on this device)"
  ask() {
    local var=$1 prompt=$2 secret=${3:-} val=${!1:-}
    while [ -z "$val" ]; do
      if [ -n "$secret" ]; then read -r -s -p "$prompt: " val < /dev/tty; echo > /dev/tty
      else read -r -p "$prompt: " val < /dev/tty; fi
    done
    printf -v "$var" '%s' "$val"
  }
  ask KITE_API_KEY "Zerodha Kite API key"
  ask KITE_API_SECRET "Zerodha Kite API secret" secret
  ask HF_TOKEN "Hugging Face token (hf_...)" secret
  (
    umask 077
    cat > "$ENVF" <<EOF
APP_TOKEN=$(rand 24)
SECRET_KEY=$(rand 32)
DATABASE_URL=$DB_URL
KITE_API_KEY=$KITE_API_KEY
KITE_API_SECRET=$KITE_API_SECRET
HF_TOKEN=$HF_TOKEN
HF_DAILY_BUDGET_USD=3
EOF
  )
fi

# ---------------------------------------------------------------- server

say "Starting the server"
stop_loop server
start_loop server "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --proxy-headers --forwarded-allow-ips '*'
for i in $(seq 1 120); do
  curl -fsS "http://127.0.0.1:$PORT/healthz" > /dev/null 2>&1 && break
  if [ "$i" = 120 ]; then tail -n 30 "$LOGS/server.log" >&2; fail "The server did not start; its log is above."; fi
  sleep 1
done

# ---------------------------------------------------------------- HTTPS tunnel

URL=""
if [ "${TUNNEL:-cloudflare}" != none ]; then
  say "Opening the HTTPS tunnel"
  stop_loop tunnel
  : > "$LOGS/tunnel.log"
  if [ -n "${CF_TUNNEL_TOKEN:-}" ]; then
    [ -n "${PUBLIC_URL:-}" ] || fail "With CF_TUNNEL_TOKEN, also set PUBLIC_URL to the tunnel's address, e.g. https://desk.example.com"
    export TUNNEL_TOKEN="$CF_TUNNEL_TOKEN"
    start_loop tunnel cloudflared tunnel --no-autoupdate run
    URL=${PUBLIC_URL%/}
  else
    start_loop tunnel cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT"
    for _ in $(seq 1 60); do
      URL=$(tunnel_url)
      [ -n "$URL" ] && break
      sleep 1
    done
    [ -n "$URL" ] || { tail -n 20 "$LOGS/tunnel.log" >&2; fail "The tunnel did not come up; its log is above."; }
  fi
fi

# ---------------------------------------------------------------- done

printf '\n\033[1;32mIndex Desk is running.\033[0m\n\n'
echo "In the app:"
echo "  App token        $(get_env APP_TOKEN)"
if [ -n "$URL" ]; then echo "  Server address   $URL"; fi
if [ "$OS" = termux ]; then echo "  or, on this phone only: http://localhost:$PORT"; fi
echo
if [ -n "$URL" ] || [ "$OS" = termux ]; then
  echo "Zerodha developer console > your app > Redirect URL, one of:"
  if [ "$OS" = termux ]; then
    echo "  http://127.0.0.1:$PORT/api/kite/callback   (never changes; log in to Zerodha from this phone)"
  fi
  if [ -n "$URL" ]; then echo "  $URL/api/kite/callback"; fi
else
  echo "No tunnel: only this machine can reach the server. Run without TUNNEL=none so your phone can."
fi
if [ -n "$URL" ] && [ -z "${CF_TUNNEL_TOKEN:-}" ]; then
  echo
  echo "The trycloudflare address changes whenever the tunnel restarts. For one that stays the same, use your own"
  echo "Cloudflare tunnel: CF_TUNNEL_TOKEN=... PUBLIC_URL=https://desk.yourdomain.com bash $DIR/start.sh"
fi
echo
echo "Paper trading only from here: Zerodha refuses orders that don't come from your registered static IP."
echo "Stop: bash $DIR/start.sh stop    Logs: bash $DIR/start.sh logs    Address: bash $DIR/start.sh url"
