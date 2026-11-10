#!/usr/bin/env bash
# TagTrail - open TagTrail to the internet with Tailscale Funnel, so share links work for anyone
# (family outside your home network, without Tailscale on their phone).
#
#   bash deploy/funnel.sh        turn it on  (asks for a web password first if there is none)
#   bash deploy/funnel.sh off    turn it off again
#
# Funnel gives TagTrail a public https address like https://tinkerboard.tail1234.ts.net.
# Share links (/s/...) open without a password; everything else needs the TagTrail password.
set -e
cd "$(dirname "$0")/.."

if ! command -v tailscale >/dev/null; then
  echo "Tailscale is not installed. Run: curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up"
  exit 1
fi

ENVLINE=$(systemctl show tagtrail-web -p Environment 2>/dev/null || true)
PORT=$(echo "$ENVLINE" | grep -o 'TAGTRAIL_PORT=[0-9]*' | cut -d= -f2)
PORT=${PORT:-8080}

set_public_url() {
  .venv/bin/python - "$1" <<'PY'
import sys
import db
db.init()
with db.session() as c:
    db.set_settings(c, {"public_url": sys.argv[1]})
PY
}

if [ "$1" = "off" ]; then
  sudo tailscale funnel --https=443 off || sudo tailscale funnel reset || true
  set_public_url ""
  echo "Funnel is off. TagTrail is only reachable at home and over Tailscale again."
  exit 0
fi

# Never put TagTrail on the internet without a password.
PASS=$(echo "$ENVLINE" | grep -o 'TAGTRAIL_PASSWORD=[^ "]*' | cut -d= -f2-)
if [ -z "$PASS" ]; then
  echo "TagTrail has no web password yet. It needs one before it goes on the internet."
  while true; do
    read -r -s -p "New password for the TagTrail page (at least 8 characters): " NEWPASS; echo
    [ ${#NEWPASS} -ge 8 ] && break
    echo "Too short, try again."
  done
  sudo mkdir -p /etc/systemd/system/tagtrail-web.service.d
  printf '[Service]\nEnvironment="TAGTRAIL_PASSWORD=%s"\n' "$NEWPASS" | sudo tee /etc/systemd/system/tagtrail-web.service.d/password.conf >/dev/null
  sudo chmod 600 /etc/systemd/system/tagtrail-web.service.d/password.conf
  sudo systemctl daemon-reload
  sudo systemctl restart tagtrail-web
  echo "Password set. The phone app asks for it once."
fi

echo "Turning on Tailscale Funnel for port $PORT ..."
echo "(If Tailscale prints a link to enable Funnel or HTTPS for your tailnet, open it, allow it, and run this script again.)"
sudo tailscale funnel --bg "$PORT"

URL=$(tailscale funnel status 2>/dev/null | grep -o 'https://[^ /]*' | head -1)
if [ -z "$URL" ]; then
  echo "Funnel did not report an address. Check: tailscale funnel status"
  exit 1
fi
set_public_url "$URL"
echo
echo "Done. TagTrail is reachable at: $URL"
echo "New share links use this address, so anyone with a link can open it."
echo "To turn it off: bash deploy/funnel.sh off"
