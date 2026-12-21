#!/bin/bash
# Put the dashboard behind HTTPS on your own domain, with a username and password.
# Run ONCE on the VPS, after the domain's A record points at this server:
#
#     bash ~/infinity/deploy/setup-domain.sh trade.1link.so
#
# What it does:
#   1. Installs Caddy (web server; gets and renews the HTTPS certificate itself).
#   2. Asks you for a username and password and protects the whole site with them.
#      The password is typed here on the server and stored only as a hash.
#   3. Sends https://<domain> to the app on 127.0.0.1:5050.
#   4. Makes the app listen on 127.0.0.1 only and closes port 5050, so
#      http://<server>:5050 stops working.
# Safe to run again (e.g. to change the password).

set -euo pipefail

DOMAIN="${1:-}"
APP_DIR="$HOME/infinity"
SERVICE="infinity-web"
PORT="$(grep -E '^DASHBOARD_PORT=' "$APP_DIR/.env" 2>/dev/null | cut -d= -f2 || true)"
PORT="${PORT:-5050}"

if [ -z "$DOMAIN" ]; then
  echo "Usage: bash $0 your.domain.com"; exit 1
fi

echo "==> Checking that $DOMAIN points at this server..."
MY_IP="$(curl -4 -s https://ifconfig.me || true)"
DNS_IP="$(getent ahostsv4 "$DOMAIN" | awk 'NR==1{print $1}' || true)"
echo "    this server: ${MY_IP:-unknown}   $DOMAIN: ${DNS_IP:-not found}"
if [ -z "$DNS_IP" ] || { [ -n "$MY_IP" ] && [ "$DNS_IP" != "$MY_IP" ]; }; then
  echo "!!  $DOMAIN does not point at this server yet. Set an A record for it to ${MY_IP:-the IP of this server}"
  echo "    at your DNS provider, wait a few minutes and run this again."
  exit 1
fi

echo "==> Checking ports 80 and 443..."
BUSY="$(sudo ss -ltnp '( sport = :80 or sport = :443 )' | grep -v caddy | tail -n +2 || true)"
if [ -n "$BUSY" ]; then
  echo "!!  Another program is already using port 80 or 443:"
  echo "$BUSY"
  echo "    Stop it first (for example: sudo systemctl disable --now nginx  or  apache2), then run this again."
  exit 1
fi

if ! command -v caddy >/dev/null 2>&1; then
  echo "==> Installing Caddy..."
  sudo apt-get update -y
  sudo apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl gnupg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  sudo apt-get update -y
  sudo apt-get install -y caddy
fi

echo "==> Login for the dashboard"
read -rp "    Username: " USERNAME
while true; do
  read -rsp "    Password (at least 10 characters): " PASS1; echo
  read -rsp "    Password again: " PASS2; echo
  if [ "$PASS1" != "$PASS2" ]; then echo "    Passwords differ, try again."; continue; fi
  if [ "${#PASS1}" -lt 10 ]; then echo "    Too short, try again."; continue; fi
  break
done
HASH="$(caddy hash-password --plaintext "$PASS1")"
unset PASS1 PASS2

echo "==> Writing /etc/caddy/Caddyfile..."
sudo tee /etc/caddy/Caddyfile >/dev/null <<CADDY
$DOMAIN {
	encode gzip

	# The Home Screen app needs these without a login; they hold no data.
	@public path /manifest.webmanifest /static/icons/*
	handle @public {
		reverse_proxy 127.0.0.1:$PORT
	}

	# Deploy webhook: protected by its own X-Deploy-Token.
	handle /deploy {
		reverse_proxy 127.0.0.1:$PORT
	}

	handle {
		basic_auth {
			$USERNAME $HASH
		}
		reverse_proxy 127.0.0.1:$PORT
	}
}
CADDY
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile

echo "==> Making the app listen on 127.0.0.1 only..."
if grep -qE '^DASHBOARD_HOST=' "$APP_DIR/.env"; then
  sed -i 's/^DASHBOARD_HOST=.*/DASHBOARD_HOST=127.0.0.1/' "$APP_DIR/.env"
else
  printf '\nDASHBOARD_HOST=127.0.0.1\n' >> "$APP_DIR/.env"
fi
sudo systemctl restart "$SERVICE"

if command -v ufw >/dev/null 2>&1 && sudo ufw status | grep -q "Status: active"; then
  echo "==> Firewall: allowing 80/443, closing $PORT..."
  sudo ufw allow 80/tcp >/dev/null
  sudo ufw allow 443/tcp >/dev/null
  sudo ufw delete allow "$PORT" >/dev/null 2>&1 || true
  sudo ufw delete allow "$PORT/tcp" >/dev/null 2>&1 || true
fi

echo "==> Starting Caddy..."
sudo systemctl enable caddy >/dev/null 2>&1 || true
sudo systemctl reload caddy 2>/dev/null || sudo systemctl restart caddy

sleep 3
echo ""
echo "Done. Open https://$DOMAIN and log in as '$USERNAME'."
echo "The first visit can take up to a minute while Caddy gets the HTTPS certificate."
echo "If Hostinger's own firewall (hPanel > VPS > Firewall) is on, allow ports 80 and 443 there too."
echo "Check:  sudo systemctl status caddy   |   journalctl -u caddy -n 50"
