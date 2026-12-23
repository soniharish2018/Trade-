#!/usr/bin/env bash
# Launch the stand-ins and the backend for a rehearsal. Logs go to /tmp/e2e-*.log.
set -euo pipefail
cd "$(dirname "$0")"
TOOLS=$(pwd); BACKEND=$(cd ../backend && pwd)
pkill -f fakekite.py || true; pkill -f fakeupstox.py || true; pkill -f fakehf.py || true; pkill -f e2e_server.py || true
sleep 1
su postgres -c "dropdb --if-exists indexdesk_e2e" && su postgres -c "createdb -O indexdesk indexdesk_e2e"
# Market time for the rehearsal: today 10:57:00 IST
export FAKE_OFFSET_S=$(python3 -c "
from datetime import datetime, time, timezone; from zoneinfo import ZoneInfo
ist=ZoneInfo('Asia/Kolkata'); now=datetime.now(timezone.utc); t=datetime.combine(now.astimezone(ist).date(), time(10,57,0), ist)
print((t-now).total_seconds())")
export APP_TOKEN=rehearsal-app-token-0123456789abcdef SECRET_KEY=rehearsal-secret-key-0123456789abcdef
export DATABASE_URL=postgresql://indexdesk:indexdesk@localhost:5432/indexdesk_e2e PUBLIC_BASE_URL=http://127.0.0.1:8000
BROKER=${BROKER:-zerodha}
if [ "$BROKER" = upstox ]; then
  U=http://127.0.0.1:9003
  export BROKER UPSTOX_API_KEY=fakekey UPSTOX_API_SECRET=fakesecret UPSTOX_BASE_URL=$U UPSTOX_HFT_URL=$U UPSTOX_WS_URL=ws://127.0.0.1:9003/feed
  export UPSTOX_ASSETS_URL=$U/assets UPSTOX_LOGIN_URL=$U/v2/login/authorization/dialog
  FAKE=fakeupstox.py
else
  export BROKER KITE_API_KEY=fakekey KITE_API_SECRET=fakesecret KITE_BASE_URL=http://127.0.0.1:9001 KITE_WS_URL=ws://127.0.0.1:9001/ws
  export KITE_LOGIN_URL=http://127.0.0.1:9001/connect/login
  FAKE=fakekite.py
fi
export HF_TOKEN=hf_rehearsal HF_BASE_URL=http://127.0.0.1:9002/v1 NEWS_POLL_S=15 LOG_LEVEL=INFO
rm -f /tmp/fakehf.log
(cd "$TOOLS" && nohup python3 "$FAKE" > /tmp/e2e-broker.log 2>&1 &)
(cd "$TOOLS" && nohup python3 fakehf.py > /tmp/e2e-hf.log 2>&1 &)
sleep 2
# Point the news reader at the stand-in wire only.
(cd "$BACKEND" && PYTHONPATH="$BACKEND" nohup python3 "$TOOLS/e2e_server.py" > /tmp/e2e-backend.log 2>&1 &)
