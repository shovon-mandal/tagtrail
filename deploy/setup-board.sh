#!/usr/bin/env bash
# TagTrail - 24/7 setup for a Linux board (ASUS Tinker Board, Raspberry Pi, any Debian/Ubuntu box).
#
# The board runs the code straight from GitHub and keeps itself up to date:
# push from the PC -> within 2 minutes the board pulls it and restarts TagTrail.
#
# Before running (see SETUP-BN.md):
#   1. git clone the repo to ~/tagtrail
#   2. copy secrets.json from the PC to ~/tagtrail/GoogleFindMyTools/Auth/secrets.json
#      (Google login needs Chrome, which ARM boards do not have, so it is done on the PC once)
#
# Run from the tagtrail folder:   bash deploy/setup-board.sh
set -e
cd "$(dirname "$0")/.."
DIR="$(pwd)"
USER_NAME="$(whoami)"

echo "== 1/6  System packages"
sudo apt-get update || echo "(apt-get update showed warnings - continuing)"
sudo apt-get install -y git python3 python3-venv python3-dev build-essential libffi-dev libssl-dev curl

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)'; then
  echo
  echo "Python 3.9 or newer is needed. This system has $(python3 --version 2>&1)."
  echo "Tinker OS Debian 10 is too old - install Armbian (Debian 12) and start again."
  exit 1
fi

echo "== 2/6  Google login file"
if [ ! -s GoogleFindMyTools/Auth/secrets.json ]; then
  echo "secrets.json is missing. Copy it from the PC to:"
  echo "  $DIR/GoogleFindMyTools/Auth/secrets.json"
  echo "then run this script again."
  exit 1
fi
echo "found."

echo "== 3/6  TagTrail + GoogleFindMyTools (10-40 min on a small board)"
bash install.sh
.venv/bin/python collector.py --list

echo "== 4/6  Start TagTrail on boot"
read -r -p "Password for the TagTrail web page (leave empty for none): " PASS
sudo tee /etc/systemd/system/tagtrail-collector.service >/dev/null <<UNIT
[Unit]
Description=TagTrail collector
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python collector.py
Restart=always
RestartSec=60

[Install]
WantedBy=multi-user.target
UNIT
sudo tee /etc/systemd/system/tagtrail-web.service >/dev/null <<UNIT
[Unit]
Description=TagTrail web server
After=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
Environment=TAGTRAIL_PORT=8080
Environment="TAGTRAIL_PASSWORD=$PASS"
ExecStart=$DIR/.venv/bin/python server.py
Restart=always

[Install]
WantedBy=multi-user.target
UNIT

echo "== 5/6  Auto-update from GitHub (every 2 minutes)"
if git rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then
  sudo tee /etc/systemd/system/tagtrail-update.service >/dev/null <<UNIT
[Unit]
Description=TagTrail auto-update from GitHub
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/bin/bash $DIR/deploy/auto-update.sh
UNIT
  sudo tee /etc/systemd/system/tagtrail-update.timer >/dev/null <<UNIT
[Unit]
Description=Check GitHub for TagTrail updates every 2 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
UNIT
  UPDATE_UNITS="tagtrail-update.timer"
  echo "auto-update on."
else
  UPDATE_UNITS=""
  echo "This folder is not a git clone - auto-update skipped."
fi

sudo systemctl daemon-reload
sudo systemctl enable --now tagtrail-collector tagtrail-web $UPDATE_UNITS

echo "== 6/6  Tailscale (view the map from anywhere, no real IP needed)"
read -r -p "Install Tailscale now? [y/N] " TS
if [ "$TS" = "y" ] || [ "$TS" = "Y" ]; then
  curl -fsSL https://tailscale.com/install.sh | sh
  sudo tailscale up
fi

echo
echo "Done. TagTrail now runs 24/7 on this board."
echo "  Map (home network): http://$(hostname -I | awk '{print $1}'):8080"
command -v tailscale >/dev/null && echo "  Map (anywhere):     http://$(tailscale ip -4 2>/dev/null | head -1):8080"
echo "  Collector log:      journalctl -u tagtrail-collector -f"
echo "  Update log:         journalctl -u tagtrail-update -f"
