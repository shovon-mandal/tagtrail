#!/usr/bin/env bash
# Run the gt06-tee proxy on the board itself (no cloud VPS needed):
#   tracker -> public TCP tunnel / real IP -> board :5023 (gt06-tee)
#            -> your Traccar (traccar_url + traccar_port from TagTrail Settings)
#            -> the maker's platform (sms_alt_server from TagTrail Settings)
#
#   bash deploy/tee-board.sh          install / update the service
#   bash deploy/tee-board.sh remove   stop and remove it
#
# The tunnel (portmap.io, real IP port-forward, ...) must deliver to this board's port 5023.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR="$(pwd)"
USER_NAME="$(stat -c %U .)"
LISTEN_PORT="${LISTEN_PORT:-5023}"

if [ "${1:-}" = "remove" ]; then
  sudo systemctl disable --now gt06-tee 2>/dev/null || true
  sudo rm -f /etc/systemd/system/gt06-tee.service
  sudo systemctl daemon-reload
  echo "gt06-tee removed."
  exit 0
fi

# Read the two targets from TagTrail's own settings so nothing is typed twice.
read -r TRACCAR PROVIDER < <(python3 - <<'PY'
import sqlite3, os
s = {}
if os.path.exists("tagtrail.db"):
    c = sqlite3.connect("tagtrail.db")
    try:
        s = dict(c.execute("SELECT key, value FROM settings"))
    except sqlite3.Error:
        pass
url = (s.get("traccar_url") or "https://demo.traccar.org").strip()
for p in ("https://", "http://"):
    if url.startswith(p):
        url = url[len(p):]
host = url.split("/")[0].split(":")[0]
port = (s.get("traccar_port") or "5023").strip()
alt = (s.get("sms_alt_server") or "43.155.30.101,8305").replace(" ", "").replace(",", ":")
print(f"{host}:{port} {alt}")
PY
)

echo "gt06-tee on :$LISTEN_PORT"
echo "  -> Traccar : $TRACCAR   (answers the tracker)"
echo "  -> copy to : $PROVIDER"

sudo tee /etc/systemd/system/gt06-tee.service >/dev/null <<UNIT
[Unit]
Description=GT06 tee (tracker -> Traccar + maker's platform)
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
Environment=GT06_LISTEN_PORT=$LISTEN_PORT
Environment=GT06_TRACCAR=$TRACCAR
Environment=GT06_PROVIDER=$PROVIDER
ExecStart=/usr/bin/python3 $DIR/deploy/gt06-tee.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable gt06-tee
sudo systemctl restart gt06-tee
sleep 2
systemctl --no-pager --lines=5 status gt06-tee || true

cat <<EOF

Done. Test from the board:   python3 -c "import socket;socket.create_connection(('127.0.0.1',$LISTEN_PORT)).close();print('OPEN')"
Live log:                    journalctl -u gt06-tee -f
If you change the Traccar server or the maker's address in Settings, run this script again.
EOF
