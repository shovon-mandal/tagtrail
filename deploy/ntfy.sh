#!/usr/bin/env bash
# TagTrail - its own phone-alert server (ntfy) on the board, reachable from anywhere through
# Tailscale Funnel. No daily limit, nothing goes through anybody else's server.
#
#   bash deploy/ntfy.sh          install / set up (safe to run again)
#   bash deploy/ntfy.sh off      stop using it (TagTrail goes back to ntfy.sh)
#
# What it does:
#   1. installs ntfy from its official apt repository (armhf / arm64 / amd64)
#   2. runs it on 127.0.0.1:2586, logins required (nobody else can read or send)
#   3. opens it on https://<board>.ts.net:8443 with Tailscale Funnel (TagTrail stays on :443)
#   4. creates the login "tagtrail" for your phone and an access token for TagTrail
#   5. sets TagTrail to send there first, and to ntfy.sh only if that ever fails
#
# The TagTrail Android app (1.11+) listens to both by itself: nothing to do there.
# On a phone without it (ntfy app): Settings > Manage users > add the server address and the login
# this script prints; then "+" > use another server > the same address > topic it prints.
set -e
cd "$(dirname "$0")/.."

PORT=2586
FUNNEL_PORT=8443
USER_NAME=tagtrail

py() { .venv/bin/python - "$@"; }
get_setting() {
  py "$1" <<'PY'
import sys, db
db.init()
with db.session() as c:
    print(db.get_settings(c).get(sys.argv[1], ""))
PY
}
set_settings() {   # key=value ...
  py "$@" <<'PY'
import sys, db
db.init()
vals = dict(a.split("=", 1) for a in sys.argv[1:])
with db.session() as c:
    db.set_settings(c, vals)
PY
}

if [ "$1" = "off" ]; then
  BACKUP=$(get_setting notify_url2)
  if [ -n "$BACKUP" ]; then
    set_settings "notify_url=$BACKUP" "notify_token=" "notify_public=" "notify_url2=" "notify_token2="
  else
    set_settings "notify_url=" "notify_token=" "notify_public="
  fi
  sudo tailscale funnel --https=$FUNNEL_PORT off 2>/dev/null || true
  sudo systemctl disable --now ntfy 2>/dev/null || true
  echo "TagTrail sends phone alerts through ${BACKUP:-its old address} again. The board's ntfy is stopped."
  exit 0
fi

if ! command -v tailscale >/dev/null; then
  echo "Tailscale is not installed. Run: curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up"
  exit 1
fi

# ---- 1. install
if ! command -v ntfy >/dev/null; then
  ARCH=$(dpkg --print-architecture)          # armhf on the Tinker Board, arm64, amd64
  case "$ARCH" in armhf|arm64|amd64) ;; *) echo "ntfy has no package for $ARCH"; exit 1;; esac
  echo "Installing ntfy ($ARCH) ..."
  sudo mkdir -p /etc/apt/keyrings
  sudo curl -fsSL -o /etc/apt/keyrings/ntfy.gpg https://archive.ntfy.sh/apt/keyring.gpg
  echo "deb [arch=$ARCH signed-by=/etc/apt/keyrings/ntfy.gpg] https://archive.ntfy.sh/apt stable main" \
    | sudo tee /etc/apt/sources.list.d/ntfy.list >/dev/null
  sudo apt-get update -qq
  sudo apt-get install -y -qq ntfy
fi

# ---- 2. address through Funnel
HOST=$(tailscale status --json | python3 -c 'import sys,json; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')
[ -n "$HOST" ] || { echo "Could not read this board's Tailscale name. Is Tailscale logged in? (sudo tailscale up)"; exit 1; }
BASE="https://$HOST:$FUNNEL_PORT"

# ---- 3. config: local only, logins required, behind the Funnel proxy
sudo mkdir -p /etc/ntfy /var/lib/ntfy /var/cache/ntfy
sudo chown -R ntfy:ntfy /var/lib/ntfy /var/cache/ntfy 2>/dev/null || true
sudo tee /etc/ntfy/server.yml >/dev/null <<YML
# written by TagTrail deploy/ntfy.sh
base-url: "$BASE"
listen-http: "127.0.0.1:$PORT"
behind-proxy: true
cache-file: "/var/cache/ntfy/cache.db"
cache-duration: "48h"
auth-file: "/var/lib/ntfy/user.db"
auth-default-access: "deny-all"
YML
sudo systemctl enable ntfy >/dev/null 2>&1
sudo systemctl restart ntfy
sleep 2
systemctl is-active --quiet ntfy || { echo "ntfy did not start. See: sudo journalctl -u ntfy -n 30"; exit 1; }

# ---- 4. login for the phone + token for TagTrail (topic: keep the one already in use)
OLD_URL=$(get_setting notify_url)
TOPIC=$(echo "$OLD_URL" | grep -o 'tagtrail-[A-Za-z0-9_-]*' | head -1)
[ -n "$TOPIC" ] || TOPIC="tagtrail-$(openssl rand -hex 6)"
PASSFILE=/var/lib/ntfy/tagtrail-login
if ! sudo ntfy user list 2>/dev/null | grep -q "user $USER_NAME"; then
  PASS=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-16)
  sudo env NTFY_PASSWORD="$PASS" ntfy user add --role=user "$USER_NAME" >/dev/null
  echo "$PASS" | sudo tee "$PASSFILE" >/dev/null
  sudo chmod 600 "$PASSFILE"
fi
PASS=$(sudo cat "$PASSFILE" 2>/dev/null || echo "(set earlier - see $PASSFILE)")
sudo ntfy access "$USER_NAME" "tagtrail-*" rw >/dev/null
TOKEN=$(get_setting notify_token)
if [ -z "$TOKEN" ]; then
  TOKEN=$(sudo ntfy token add "$USER_NAME" 2>&1 | grep -o 'tk_[A-Za-z0-9]*' | head -1)
fi
[ -n "$TOKEN" ] || { echo "Could not create an access token (sudo ntfy token add $USER_NAME)"; exit 1; }

# ---- 5. Funnel on :8443 (TagTrail keeps :443)
echo "Opening $BASE with Tailscale Funnel ..."
echo "(If Tailscale prints a link to allow Funnel, open it, allow it, and run this script again.)"
sudo tailscale funnel --bg --https=$FUNNEL_PORT "http://127.0.0.1:$PORT" >/dev/null

# ---- 6. TagTrail: own server first (straight to it on the board, no detour through the
#         internet), ntfy.sh as backup. The phone uses the public Funnel address.
NEW_URL="http://127.0.0.1:$PORT/$TOPIC"
PUBLIC_URL="$BASE/$TOPIC"
if echo "$OLD_URL" | grep -q '^https://ntfy.sh/'; then
  set_settings "notify_url=$NEW_URL" "notify_token=$TOKEN" "notify_public=$PUBLIC_URL" "notify_url2=$OLD_URL" "notify_backup=1"
else
  set_settings "notify_url=$NEW_URL" "notify_token=$TOKEN" "notify_public=$PUBLIC_URL"
fi

code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $TOKEN" -H "Title: TagTrail" \
       -d "Your own alert server works." "$NEW_URL" || true)
pcode=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/v1/health" || true)
echo
if [ "$code" = "200" ]; then echo "Test message sent (HTTP 200)."; else echo "Test message got HTTP $code - check: sudo journalctl -u ntfy -n 30"; fi
if [ "$pcode" = "200" ]; then echo "Reachable from the internet at $BASE."; else echo "Not reachable at $BASE yet (HTTP $pcode) - check: tailscale funnel status"; fi
cat <<TXT

Done. TagTrail now sends phone alerts through the board's own ntfy:
  Server   : $BASE
  Topic    : $TOPIC
  Login    : $USER_NAME / $PASS
Backup    : ${OLD_URL:-none} (used only if the board's server fails)

The TagTrail Android app (1.11+) needs nothing more: Me > Settings > Phone alerts.
On a phone without it, in the ntfy app:
  1. Settings > Manage users > Add user: server $BASE, user $USER_NAME, the password above.
  2. "+" (subscribe) > Use another server > $BASE > topic $TOPIC.
  3. Keep the old ntfy.sh topic subscribed too - that is the backup path.
To stop using it: bash deploy/ntfy.sh off
TXT
