#!/usr/bin/env bash
# Sets up a fresh Ubuntu server: Docker, a firewall, generated secrets, and a daily database backup.
# Run as a normal user with sudo, from the infra folder:  ./install.sh
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
  echo "Docker installed. Log out and back in once, then run ./install.sh again."
  exit 0
fi

if command -v ufw >/dev/null; then
  sudo ufw allow OpenSSH >/dev/null; sudo ufw allow 80/tcp >/dev/null; sudo ufw allow 443/tcp >/dev/null
  sudo ufw --force enable >/dev/null
fi

if [ ! -f .env ]; then
  cp .env.example .env
  ip=$(curl -fsS https://checkip.amazonaws.com)
  sed -i "s|^DOMAIN=.*|DOMAIN=${ip//./-}.sslip.io|" .env
  sed -i "s|^DB_PASSWORD=.*|DB_PASSWORD=$(openssl rand -hex 16)|" .env
  sed -i "s|^APP_TOKEN=.*|APP_TOKEN=$(openssl rand -hex 24)|" .env
  sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(openssl rand -hex 32)|" .env
  chmod 600 .env
  echo "Created .env. This server's outgoing IP is $ip: register it as the static IP in the Kite developer console."
  echo "Now fill in KITE_API_KEY, KITE_API_SECRET and HF_TOKEN in .env, then run ./install.sh again."
  exit 0
fi

grep -q '^KITE_API_KEY=.\+' .env && grep -q '^HF_TOKEN=.\+' .env || { echo "Fill in KITE_API_KEY, KITE_API_SECRET and HF_TOKEN in .env first."; exit 1; }
mkdir -p secrets backups
docker compose up -d --build

# Daily backup at 16:30 IST, keeping 30 days.
line="0 11 * * * cd $(pwd) && docker compose exec -T db pg_dump -U indexdesk indexdesk | gzip > backups/indexdesk-\$(date +\%F).sql.gz && find backups -name '*.sql.gz' -mtime +30 -delete"
( crontab -l 2>/dev/null | grep -v 'pg_dump -U indexdesk' ; echo "$line" ) | crontab -

. ./.env
echo
echo "Running. In the phone app use:"
echo "  Server address: https://$DOMAIN"
echo "  App token:      $APP_TOKEN"
echo "Kite developer console redirect URL: https://$DOMAIN/api/kite/callback"
