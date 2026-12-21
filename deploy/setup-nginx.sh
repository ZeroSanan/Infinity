#!/bin/bash
# Serve the dashboard on a domain that EXISTING nginx already handles (AlmaLinux / RHEL
# or Debian), with the HTTPS certificate you already have and a username + password.
#
#     bash ~/infinity/deploy/setup-nginx.sh trade.1link.so
#
#   1. Backs up every nginx file that defines the domain, then removes those
#      server blocks (other sites are not touched).
#   2. Writes /etc/nginx/conf.d/<domain>.conf: http -> https, the existing
#      Let's Encrypt certificate, a login, and the app on 127.0.0.1:5050.
#   3. Tests the nginx config; if the test fails, restores the backups and stops.
#   4. Makes the app listen on 127.0.0.1 only and closes port 5050 in firewalld.
# Safe to run again (e.g. to change the password).

set -euo pipefail
DOMAIN="${1:-}"
APP_DIR="$HOME/infinity"
SERVICE="infinity-web"
PORT="$(grep -E '^DASHBOARD_PORT=' "$APP_DIR/.env" 2>/dev/null | cut -d= -f2 || true)"; PORT="${PORT:-5050}"
CERT="/etc/letsencrypt/live/$DOMAIN"
PASSFILE="/etc/nginx/infinity.htpasswd"
STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP="/root/nginx-backup-$STAMP"

[ -n "$DOMAIN" ] || { echo "Usage: bash $0 your.domain.com"; exit 1; }
[ "$(id -u)" -eq 0 ] || { echo "Run as root."; exit 1; }
command -v nginx >/dev/null || { echo "nginx is not installed."; exit 1; }
if [ ! -f "$CERT/fullchain.pem" ] || [ ! -f "$CERT/privkey.pem" ]; then
  echo "!!  No certificate at $CERT. Get one first:  certbot certonly --nginx -d $DOMAIN"; exit 1
fi

echo "==> Login for the dashboard"
read -rp "    Username: " USERNAME
[[ "$USERNAME" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "Use letters, digits, . _ - only."; exit 1; }
while true; do
  read -rsp "    Password (at least 10 characters): " P1; echo
  read -rsp "    Password again: " P2; echo
  [ "$P1" = "$P2" ] || { echo "    Passwords differ, try again."; continue; }
  [ "${#P1}" -ge 10 ] || { echo "    Too short, try again."; continue; }
  break
done
HASH="$(printf '%s' "$P1" | openssl passwd -apr1 -stdin)"
unset P1 P2

echo "==> Backing up nginx config to $BACKUP ..."
mkdir -p "$BACKUP"
cp -a /etc/nginx "$BACKUP/"
FILES="$(grep -rlE "server_name[^;]*\b${DOMAIN//./\\.}\b" /etc/nginx/ --include='*.conf' 2>/dev/null || true)"

restore() {
  echo "!!  nginx rejected the new config. Restoring the backup..."
  rm -rf /etc/nginx && cp -a "$BACKUP/nginx" /etc/nginx
  nginx -t && systemctl reload nginx || true
  echo "    Restored; nothing changed. Paste the error above to get help."
  exit 1
}

echo "==> Removing the old server blocks for $DOMAIN from:"
for f in $FILES; do
  echo "    $f"
  python3 - "$f" "$DOMAIN" <<'PY'
import re, sys
path, dom = sys.argv[1], sys.argv[2]
s = open(path).read()
out, i, n = [], 0, len(s)
pat = re.compile(r'\bserver\s*\{')
while True:
    m = pat.search(s, i)
    if not m:
        out.append(s[i:]); break
    # find the matching brace (nginx comments start with #)
    j, depth, k = m.end(), 1, m.end()
    while k < n and depth:
        ch = s[k]
        if ch == '#':
            k = s.find('\n', k); k = n if k < 0 else k; continue
        if ch == '{': depth += 1
        elif ch == '}': depth -= 1
        k += 1
    block = s[m.start():k]
    names = re.findall(r'^\s*server_name\s+([^;]*);', block, re.M)
    if any(dom in nm.split() for nm in names):
        out.append(s[i:m.start()]); out.append(f"# server block for {dom} moved to conf.d/{dom}.conf by setup-nginx.sh\n")
    else:
        out.append(s[i:k])
    i = k
open(path, 'w').write(''.join(out))
PY
done

echo "==> Writing /etc/nginx/conf.d/$DOMAIN.conf ..."
printf '%s:%s\n' "$USERNAME" "$HASH" > "$PASSFILE"
chown root:nginx "$PASSFILE" 2>/dev/null || chown root:www-data "$PASSFILE" 2>/dev/null || true
chmod 640 "$PASSFILE"
cat > "/etc/nginx/conf.d/$DOMAIN.conf" <<NGINX
# Infinity dashboard (written by ~/infinity/deploy/setup-nginx.sh on $STAMP)
server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;
    location /.well-known/acme-challenge/ { root /usr/share/nginx/html; }
    location / { return 301 https://\$host\$request_uri; }
}

server {
    listen 443 ssl http2;
    listen [::]:443 ssl http2;
    server_name $DOMAIN;

    ssl_certificate     $CERT/fullchain.pem;
    ssl_certificate_key $CERT/privkey.pem;

    client_max_body_size 5m;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_read_timeout 180s;

    # The Home Screen app needs these without a login; they hold no data.
    location = /manifest.webmanifest { proxy_pass http://127.0.0.1:$PORT; }
    location /static/icons/        { proxy_pass http://127.0.0.1:$PORT; }
    # Deploy webhook: protected by its own X-Deploy-Token.
    location = /deploy              { proxy_pass http://127.0.0.1:$PORT; }

    location / {
        auth_basic "Infinity";
        auth_basic_user_file $PASSFILE;
        proxy_pass http://127.0.0.1:$PORT;
    }
}
NGINX

echo "==> Testing nginx config..."
nginx -t || restore

if command -v getenforce >/dev/null && [ "$(getenforce)" = "Enforcing" ]; then
  echo "==> SELinux: allowing nginx to reach the app..."
  setsebool -P httpd_can_network_connect 1 || true
fi

echo "==> Making the app listen on 127.0.0.1 only..."
if grep -qE '^DASHBOARD_HOST=' "$APP_DIR/.env"; then
  sed -i 's/^DASHBOARD_HOST=.*/DASHBOARD_HOST=127.0.0.1/' "$APP_DIR/.env"
else
  printf '\nDASHBOARD_HOST=127.0.0.1\n' >> "$APP_DIR/.env"
fi
systemctl restart "$SERVICE"

if command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  if firewall-cmd --permanent --query-port="$PORT/tcp" >/dev/null 2>&1; then
    echo "==> firewalld: closing port $PORT..."
    firewall-cmd --permanent --remove-port="$PORT/tcp" >/dev/null && firewall-cmd --reload >/dev/null
  fi
fi

echo "==> Reloading nginx..."
systemctl reload nginx
sleep 2
CODE="$(curl -s -o /dev/null -w '%{http_code}' --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/" || true)"
echo ""
echo "Done. https://$DOMAIN now asks for a login (test answer: HTTP $CODE, 401 = login required, as expected)."
echo "Log in as '$USERNAME'. The old address :$PORT no longer works."
echo "Backup of the previous nginx config: $BACKUP"
