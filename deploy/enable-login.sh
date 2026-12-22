#!/bin/bash
# Switch from the browser's login pop-up (nginx basic auth) to the dashboard's own
# sign-in page, which remembers you for 90 days per device and lets Safari / iCloud
# Keychain save the password.
#
#     bash ~/infinity/deploy/enable-login.sh trade.1link.so
#
#   1. Asks for a username and password; stores only a hash in ~/infinity/.env
#      (DASHBOARD_USER, DASHBOARD_PASSWORD_HASH) plus a random SECRET_KEY.
#   2. Restarts the app: from now on every page and API needs the login.
#   3. Removes the nginx basic-auth lines for the domain (backup first; restored
#      if nginx rejects the change).
# Run it again any time to change the username or password (that also signs out
# every device).

set -euo pipefail
DOMAIN="${1:-}"
APP_DIR="$HOME/infinity"
ENV="$APP_DIR/.env"
PY="$APP_DIR/venv/bin/python"
SERVICE="infinity-web"
[ -x "$PY" ] || PY="$(command -v python3)"
[ -f "$ENV" ] || { echo "No $ENV"; exit 1; }

echo "==> Dashboard login"
read -rp "    Username: " USERNAME
[[ "$USERNAME" =~ ^[A-Za-z0-9._@-]+$ ]] || { echo "Use letters, digits, . _ @ - only."; exit 1; }
while true; do
  read -rsp "    Password (at least 10 characters): " P1; echo
  read -rsp "    Password again: " P2; echo
  [ "$P1" = "$P2" ] || { echo "    Passwords differ, try again."; continue; }
  [ "${#P1}" -ge 10 ] || { echo "    Too short, try again."; continue; }
  break
done
HASH="$(printf '%s' "$P1" | "$PY" -c 'import sys; from werkzeug.security import generate_password_hash as g; print(g(sys.stdin.read()))')"
unset P1 P2

setkv() {   # setkv KEY VALUE  (single-quoted so neither dotenv nor systemd expands it)
  local k="$1" v="$2" tmp
  tmp="$(mktemp)"
  grep -vE "^$k=" "$ENV" > "$tmp" || true
  printf "%s='%s'\n" "$k" "$v" >> "$tmp"
  cat "$tmp" > "$ENV"; rm -f "$tmp"
}
cp -a "$ENV" "$ENV.bak-$(date +%Y%m%d-%H%M%S)"
setkv DASHBOARD_USER "$USERNAME"
setkv DASHBOARD_PASSWORD_HASH "$HASH"
setkv SECRET_KEY "$("$PY" -c 'import secrets; print(secrets.token_hex(32))')"
chmod 600 "$ENV"
echo "==> Saved the login in $ENV (password as a hash only)."

echo "==> Restarting the app..."
systemctl restart "$SERVICE"
sleep 3

if [ -n "$DOMAIN" ] && [ -f "/etc/nginx/conf.d/$DOMAIN.conf" ] && grep -q "auth_basic" "/etc/nginx/conf.d/$DOMAIN.conf"; then
  CONF="/etc/nginx/conf.d/$DOMAIN.conf"
  BAK="/root/$DOMAIN.conf.bak-$(date +%Y%m%d-%H%M%S)"
  cp -a "$CONF" "$BAK"
  echo "==> Removing the browser pop-up login from nginx ($CONF)..."
  sed -i '/auth_basic/d' "$CONF"
  if nginx -t; then systemctl reload nginx
  else echo "!!  nginx rejected the change; restoring it."; cp -a "$BAK" "$CONF"; nginx -t && systemctl reload nginx; fi
fi

PORT="$(grep -E '^DASHBOARD_PORT=' "$ENV" | cut -d= -f2 | tr -d "'\"" || true)"; PORT="${PORT:-5050}"
CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/api/signal_state" || true)"
echo ""
if [ "$CODE" = "401" ]; then
  echo "Done. The dashboard now has its own sign-in page (API without login: HTTP 401, as expected)."
else
  echo "Check: the app answered HTTP $CODE without a login (expected 401). See: journalctl -u $SERVICE -n 50"
fi
[ -n "$DOMAIN" ] && echo "Open https://$DOMAIN and sign in as '$USERNAME'. Let Safari save the password."
