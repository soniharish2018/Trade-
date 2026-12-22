#!/usr/bin/env bash
# Sets up a fresh Ubuntu server (AWS Lightsail, Oracle Cloud, any VPS): Docker, the firewall, generated secrets, your
# keys, HTTPS, and a daily database backup. Run it from the infra folder as a user with sudo:  ./install.sh
# Run it again after updating the code or editing .env.
set -euo pipefail
cd "$(dirname "$0")"

get_env() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- || true; }
set_env() {
  local rest
  rest=$(grep -vE "^$1=" .env || true)
  printf '%s\n%s=%s\n' "$rest" "$1" "$2" > .env
}

# ---- Docker
if ! command -v docker > /dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi
DOCKER=docker
docker info > /dev/null 2>&1 || DOCKER="sudo docker"  # until the next login adds you to the docker group

# ---- firewall: SSH, HTTP and HTTPS in
if sudo iptables -C INPUT -j REJECT --reject-with icmp-host-prohibited 2> /dev/null; then
  # Oracle Cloud's Ubuntu images reject all incoming traffic except SSH in iptables. Allow 80 and 443 ahead of that.
  for port in 80 443; do
    sudo iptables -C INPUT -p tcp -m state --state NEW --dport "$port" -j ACCEPT 2> /dev/null \
      || sudo iptables -I INPUT -p tcp -m state --state NEW --dport "$port" -j ACCEPT
  done
  sudo netfilter-persistent save > /dev/null 2>&1 || true
elif command -v ufw > /dev/null; then
  sudo ufw allow OpenSSH > /dev/null
  sudo ufw allow 80/tcp > /dev/null
  sudo ufw allow 443/tcp > /dev/null
  sudo ufw --force enable > /dev/null
fi

# ---- settings
ip=$(curl -fsS https://checkip.amazonaws.com)
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  set_env DOMAIN "${ip//./-}.sslip.io"
  set_env DB_PASSWORD "$(openssl rand -hex 16)"
  set_env APP_TOKEN "$(openssl rand -hex 24)"
  set_env SECRET_KEY "$(openssl rand -hex 32)"
fi
ask() {  # name, prompt, "secret" to hide typing; uses the environment variable of that name if it is set
  local name=$1 prompt=$2 secret=${3:-} value
  [ -n "$(get_env "$name")" ] && return 0
  value=${!name:-}
  while [ -z "$value" ]; do
    if [ -n "$secret" ]; then read -r -s -p "$prompt: " value < /dev/tty; echo > /dev/tty
    else read -r -p "$prompt: " value < /dev/tty; fi
  done
  set_env "$name" "$value"
}
ask KITE_API_KEY "Zerodha Kite API key"
ask KITE_API_SECRET "Zerodha Kite API secret" secret
ask HF_TOKEN "Hugging Face token (hf_...)" secret

# ---- start
mkdir -p secrets backups
$DOCKER compose up -d --build

# Daily backup at 16:30 IST, keeping 30 days.
line="0 11 * * * cd $(pwd) && docker compose exec -T db pg_dump -U indexdesk indexdesk | gzip > backups/indexdesk-\$(date +\%F).sql.gz && find backups -name '*.sql.gz' -mtime +30 -delete"
(crontab -l 2> /dev/null | grep -v 'pg_dump -U indexdesk' || true; echo "$line") | crontab -

domain=$(get_env DOMAIN)
cat <<EOF

Index Desk is starting (the HTTPS certificate can take a minute the first time).

In the app:
  Server address   https://$domain
  App token        $(get_env APP_TOKEN)

Zerodha developer console:
  Redirect URL     https://$domain/api/kite/callback
  Static IP        $ip

Logs: $DOCKER compose logs -f app      Update: git pull, then ./install.sh again
EOF
