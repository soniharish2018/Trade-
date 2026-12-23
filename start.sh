#!/usr/bin/env bash
# Index Desk: get the code from GitHub, install everything, run the server, and open an HTTPS tunnel to it.
# Works in Termux on Android and on Ubuntu/Debian. Run it again at any time to update the code and restart.
#
#   bash start.sh          install or update, ask which broker to use (Zerodha or Upstox), open the tunnel, wait
#                          until you have saved its address as the broker's redirect URL, then start the server
#   bash start.sh stop     stop the server and the tunnel
#   bash start.sh logs     follow the logs
#   bash start.sh url      print the current HTTPS address
#
# Settings, as environment variables (all optional):
#   BROKER=zerodha|upstox                     skip the broker question
#   KITE_API_KEY, KITE_API_SECRET             Zerodha; asked for when Zerodha is chosen and they are not saved yet
#   UPSTOX_API_KEY, UPSTOX_API_SECRET         Upstox; asked for when Upstox is chosen and they are not saved yet
#   HF_TOKEN                                  asked for on the first run when not set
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
# True while the loop recorded in $RUN/<name>.pid runs. Matching its command line guards against a pid file left over
# from before a reboot, whose number may now belong to something else.
loop_alive() {
  local f="$RUN/$1.pid" pid
  pid=$(cat "$f" 2>/dev/null) || return 1
  case "$(tr '\0' ' ' 2>/dev/null < "/proc/$pid/cmdline")" in
    *"$f"*) return 0 ;;
    *) return 1 ;;
  esac
}
stop_loop() {
  local f="$RUN/$1.pid" pid
  if loop_alive "$1"; then
    pid=$(cat "$f")
    kill -- "-$pid" 2>/dev/null || true
    # Give it up to 10 s to shut down, so a new server finds the port free.
    for _ in $(seq 1 20); do kill -0 -- "-$pid" 2>/dev/null || break; sleep 0.5; done
  fi
  rm -f "$f"
}
quick_url() { grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "$LOGS/tunnel.log" 2>/dev/null | tail -1 || true; }
tunnel_url() { if [ -n "${PUBLIC_URL:-}" ]; then echo "${PUBLIC_URL%/}"; else quick_url; fi; }
get_env() { if [ -f "$ENVF" ]; then grep -E "^$1=" "$ENVF" | tail -1 | cut -d= -f2- || true; fi; }
# Replace or add one setting in .env, keeping its permissions.
set_env() {
  local tmp
  tmp=$(mktemp)
  { grep -vE "^$1=" "$ENVF" 2>/dev/null || true; printf '%s=%s\n' "$1" "$2"; } > "$tmp"
  cat "$tmp" > "$ENVF"
  rm -f "$tmp"
}
has_tty() { { : < /dev/tty; } 2>/dev/null; }
# ask VAR "prompt" [secret]: uses $VAR when it is already set, otherwise asks until something is typed.
ask() {
  local var=$1 prompt=$2 secret=${3:-} val=${!1:-}
  while [ -z "$val" ]; do
    has_tty || fail "$var is not set and there is no terminal to ask in. Set it and run again."
    if [ -n "$secret" ]; then read -r -s -p "$prompt: " val < /dev/tty; echo > /dev/tty
    else read -r -p "$prompt: " val < /dev/tty; fi
  done
  printf -v "$var" '%s' "$val"
}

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

# ---------------------------------------------------------------- settings

if [ ! -f "$ENVF" ]; then
  say "Your keys (saved only in $ENVF on this device)"
  ask HF_TOKEN "Hugging Face token (hf_...)" secret
  (
    umask 077
    cat > "$ENVF" <<EOF
APP_TOKEN=$(rand 24)
SECRET_KEY=$(rand 32)
DATABASE_URL=$DB_URL
HF_TOKEN=$HF_TOKEN
HF_DAILY_BUDGET_USD=3
EOF
  )
  # Settings files made before the broker question existed are Zerodha ones.
elif [ -z "$(get_env BROKER)" ] && [ -n "$(get_env KITE_API_KEY)" ]; then
  set_env BROKER zerodha
fi

# The broker logs in, streams prices and takes the orders. Asked every time; Enter keeps the last choice.
CURRENT=$(get_env BROKER)
CURRENT=${CURRENT:-zerodha}
CHOICE=$(printf '%s' "${BROKER:-}" | tr '[:upper:]' '[:lower:]')
if [ -z "$CHOICE" ] && has_tty; then
  say "Which broker should the server use?"
  echo "  1) Zerodha  (Kite Connect, Rs 500 a month)"
  echo "  2) Upstox   (Upstox API, free)"
  read -r -p "Type 1 or 2 (Enter keeps ${CURRENT^}): " ans < /dev/tty || ans=""
  case "$ans" in
    1 | [zZ]*) CHOICE=zerodha ;;
    2 | [uU]*) CHOICE=upstox ;;
    *) CHOICE=$CURRENT ;;
  esac
fi
CHOICE=${CHOICE:-$CURRENT}
case "$CHOICE" in
  zerodha) BROKER_NAME=Zerodha; CALLBACK=/api/kite/callback; KEY_VAR=KITE_API_KEY; SECRET_VAR=KITE_API_SECRET ;;
  upstox) BROKER_NAME=Upstox; CALLBACK=/api/upstox/callback; KEY_VAR=UPSTOX_API_KEY; SECRET_VAR=UPSTOX_API_SECRET ;;
  *) fail "BROKER must be zerodha or upstox, not '$CHOICE'." ;;
esac
[ "$(get_env BROKER)" = "$CHOICE" ] || set_env BROKER "$CHOICE"

# ---------------------------------------------------------------- HTTPS tunnel

# Opened before the server, so its address can be saved at the broker first. A tunnel that is already open is kept:
# a free trycloudflare address changes whenever the tunnel restarts, and the broker would then send the login elsewhere.
URL=""
if [ "${TUNNEL:-cloudflare}" != none ]; then
  if [ -n "${CF_TUNNEL_TOKEN:-}" ]; then
    [ -n "${PUBLIC_URL:-}" ] || fail "With CF_TUNNEL_TOKEN, also set PUBLIC_URL to the tunnel's address, e.g. https://desk.example.com"
    say "Opening the HTTPS tunnel"
    stop_loop tunnel
    : > "$LOGS/tunnel.log"
    export TUNNEL_TOKEN="$CF_TUNNEL_TOKEN"
    start_loop tunnel cloudflared tunnel --no-autoupdate run
    echo named > "$RUN/tunnel.mode"
    URL=${PUBLIC_URL%/}
  elif loop_alive tunnel && [ "$(cat "$RUN/tunnel.mode" 2>/dev/null)" = "quick:$PORT" ] && [ -n "$(quick_url)" ]; then
    say "Keeping the HTTPS tunnel that is already open"
    URL=$(quick_url)
  else
    say "Opening the HTTPS tunnel"
    stop_loop tunnel
    : > "$LOGS/tunnel.log"
    start_loop tunnel cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT"
    echo "quick:$PORT" > "$RUN/tunnel.mode"
    for _ in $(seq 1 60); do
      URL=$(quick_url)
      [ -n "$URL" ] && break
      sleep 1
    done
    [ -n "$URL" ] || { tail -n 20 "$LOGS/tunnel.log" >&2; fail "The tunnel did not come up; its log is above."; }
  fi
fi

# ---------------------------------------------------------------- broker keys and redirect URL

# The server's address as the broker sees it. Upstox is told this address at every login, so it must match the app.
BASE=${URL:-http://localhost:$PORT}
REDIRECT="$BASE$CALLBACK"
if [ "$CHOICE" = upstox ]; then APPS="account.upstox.com/developer/apps"; else APPS="developers.kite.trade > My apps"; fi

if [ -z "$(get_env "$KEY_VAR")" ] || [ -z "$(get_env "$SECRET_VAR")" ]; then
  say "$BROKER_NAME needs an API app. What to do:"
  if [ "$CHOICE" = upstox ]; then
    echo "  1. Sign in at https://account.upstox.com/developer/apps and create a new app (free)."
    echo "  2. Redirect URL: $REDIRECT"
    echo "  3. Static IP: only needed for live orders; prices and paper trading work from any connection."
    echo "  4. Copy the app's API key and API secret, and paste them below."
  else
    echo "  1. Sign in at https://developers.kite.trade and create a Connect app (Rs 500 a month, includes live prices)."
    echo "  2. Redirect URL: $REDIRECT"
    echo "  3. Static IP: only needed for live orders, under Profile > IP Whitelist."
    echo "  4. Copy the app's API key and API secret, and paste them below."
  fi
  ask "$KEY_VAR" "$BROKER_NAME API key"
  ask "$SECRET_VAR" "$BROKER_NAME API secret" secret
  set_env "$KEY_VAR" "${!KEY_VAR}"
  set_env "$SECRET_VAR" "${!SECRET_VAR}"
  rm -f "$RUN/redirect"  # the new app has to be told the address
fi

# The broker sends the browser back to this address after you log in, so the server starts only once it is saved there.
if [ -n "$URL" ]; then
  if [ "$(cat "$RUN/redirect" 2>/dev/null)" = "$CHOICE $REDIRECT" ]; then
    say "$BROKER_NAME redirect URL unchanged: $REDIRECT"
  elif ! has_tty; then
    say "Set this as the Redirect URL of your $BROKER_NAME app: $REDIRECT"
    echo "There is no terminal to ask in, so the server starts without waiting."
  else
    say "Before the server starts, set the Redirect URL of your $BROKER_NAME app"
    echo "$APPS > your app > Redirect URL:"
    printf '\n  \033[1m%s\033[0m\n\n' "$REDIRECT"
    while true; do
      ans=""
      read -r -p "Saved it? Type y to start the server, or q to quit: " ans < /dev/tty || ans=q
      case "$ans" in
        [yY] | [yY][eE][sS]) break ;;
        [qQ])
          stop_loop tunnel
          stop_loop server
          if [ "$OS" = termux ]; then termux-wake-unlock 2>/dev/null || true; fi
          say "Stopped. Run bash $DIR/start.sh again when you are ready; the tunnel will get a new address."
          exit 0 ;;
      esac
    done
    echo "$CHOICE $REDIRECT" > "$RUN/redirect"
  fi
fi

# ---------------------------------------------------------------- server

say "Starting the server ($BROKER_NAME)"
stop_loop server
export PUBLIC_BASE_URL="$BASE"
start_loop server "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --proxy-headers --forwarded-allow-ips '*'
for i in $(seq 1 120); do
  curl -fsS "http://127.0.0.1:$PORT/healthz" > /dev/null 2>&1 && break
  if [ "$i" = 120 ]; then tail -n 30 "$LOGS/server.log" >&2; fail "The server did not start; its log is above."; fi
  sleep 1
done

# ---------------------------------------------------------------- done

printf '\n\033[1;32mIndex Desk is running.\033[0m\n\n'
echo "In the app:"
echo "  App token        $(get_env APP_TOKEN)"
if [ -n "$URL" ]; then echo "  Server address   $URL"; fi
if [ "$OS" = termux ]; then echo "  or, on this phone only: http://localhost:$PORT"; fi
echo
echo "Broker: $BROKER_NAME    Redirect URL: $REDIRECT"
if [ -z "$URL" ]; then
  if [ "$OS" = termux ]; then echo "(No tunnel: log in to $BROKER_NAME from this phone.)"
  else echo "No tunnel: only this machine can reach the server. Run without TUNNEL=none so your phone can."; fi
fi
if [ -n "$URL" ] && [ -z "${CF_TUNNEL_TOKEN:-}" ]; then
  echo
  echo "The trycloudflare address changes whenever the tunnel restarts (after stop or a reboot). Running this script"
  echo "again keeps an open tunnel, and asks you again only if the address has changed. For an address that never"
  echo "changes, use your own Cloudflare tunnel: CF_TUNNEL_TOKEN=... PUBLIC_URL=https://desk.yourdomain.com bash $DIR/start.sh"
fi
echo
# Orders go out over IPv4 (see ORDERS_IPV4), so this is the address the broker will see.
PUBLIC_IP=$(curl -4 -fsS --max-time 5 https://checkip.amazonaws.com 2>/dev/null | tr -d '[:space:]' || true)
if [ "$CHOICE" = upstox ]; then
  echo "Upstox takes orders only from a static IP saved in your app at account.upstox.com/developer/apps."
else
  echo "Zerodha takes orders only from a static IP saved under developers.kite.trade > Profile > IP Whitelist."
fi
if [ -n "$PUBLIC_IP" ]; then
  echo "Orders from here leave from $PUBLIC_IP. Unless that is your ISP's static IP and it is whitelisted, keep the app on Paper."
else
  echo "Unless this connection has a static IP from your ISP and it is whitelisted, keep the app on Paper."
fi
echo "Stop: bash $DIR/start.sh stop    Logs: bash $DIR/start.sh logs    Address: bash $DIR/start.sh url"
