#!/usr/bin/env bash
# One-shot setup for the cloud VPS (Oracle Free Tier, Ubuntu):
#   Traccar (GT06 on local port 5024, web/API on 8082)
#   + gt06-tee on public port 5023 -> Traccar AND the provider server.
#
# Copy this file and gt06-tee.py to the VPS, then run:
#   bash vps-setup.sh
# Safe to run again.
set -euo pipefail

TRACCAR_VER="${TRACCAR_VER:-6.14.5}"
PROVIDER="${PROVIDER:-43.155.30.101:8305}"
HERE="$(cd "$(dirname "$0")" && pwd)"

[ -f "$HERE/gt06-tee.py" ] || { echo "ERROR: put gt06-tee.py next to this script"; exit 1; }

case "$(uname -m)" in
  aarch64) PKG="arm" ;;   # Ampere A1 (ARM) - Traccar's "arm" build is 64-bit
  x86_64)  PKG="64"  ;;   # AMD micro shape
  *) echo "ERROR: unsupported CPU $(uname -m)"; exit 1 ;;
esac

echo "== 1/4 packages"
sudo apt-get update -y
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y unzip wget python3 iptables-persistent

echo "== 2/4 firewall (VM side - the Oracle Security List must be opened too)"
for p in 5023 8082; do
  sudo iptables -C INPUT -p tcp --dport "$p" -j ACCEPT 2>/dev/null \
    || sudo iptables -I INPUT -p tcp --dport "$p" -j ACCEPT
done
sudo netfilter-persistent save

echo "== 3/4 Traccar $TRACCAR_VER"
if [ ! -d /opt/traccar ]; then
  tmp="$(mktemp -d)"
  wget -q --show-progress -O "$tmp/t.zip" \
    "https://github.com/traccar/traccar/releases/download/v${TRACCAR_VER}/traccar-linux-${PKG}-${TRACCAR_VER}.zip"
  unzip -q "$tmp/t.zip" -d "$tmp"
  (cd "$tmp" && sudo ./traccar.run)
  rm -rf "$tmp"
else
  echo "already installed - skipping"
fi
XML=/opt/traccar/conf/traccar.xml
if grep -q "gt06.port" "$XML"; then
  sudo sed -i "s#<entry key=.gt06.port.>[0-9]*</entry>#<entry key='gt06.port'>5024</entry>#" "$XML"
else
  sudo sed -i "s#</properties>#    <entry key='gt06.port'>5024</entry>\n</properties>#" "$XML"
fi
sudo systemctl enable traccar
sudo systemctl restart traccar

echo "== 4/4 gt06-tee -> Traccar + $PROVIDER"
sudo install -m 755 "$HERE/gt06-tee.py" /usr/local/bin/gt06-tee.py
sudo tee /etc/systemd/system/gt06-tee.service >/dev/null <<EOF
[Unit]
Description=GT06 tee (tracker -> Traccar + provider)
After=network-online.target traccar.service

[Service]
Environment=GT06_LISTEN_PORT=5023
Environment=GT06_TRACCAR_PORT=5024
Environment=GT06_PROVIDER=$PROVIDER
ExecStart=/usr/bin/python3 /usr/local/bin/gt06-tee.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable gt06-tee
sudo systemctl restart gt06-tee

echo "Waiting for Traccar to start (first start can take a minute)..."
for i in $(seq 1 30); do
  ss -tln | grep -q ':8082 ' && break
  sleep 3
done

echo
ss -tlnp 2>/dev/null | grep -E ':(5023|5024|8082) ' || true
IP="$(curl -s --max-time 5 https://ifconfig.me || echo '<VPS_PUBLIC_IP>')"
cat <<EOF

Done. Expected above: 5023 (python3 gt06-tee), 5024 and 8082 (java Traccar).

Next:
  1. Open http://$IP:8082 - create the admin account, add the tracker (identifier = IMEI)
  2. From TagTrail send ONE command:  SERVER,0,$IP,5023,0#
  3. Watch it:  journalctl -u gt06-tee -f
  4. TagTrail Settings -> Traccar URL: http://$IP:8082  (+ new user/password)
EOF
