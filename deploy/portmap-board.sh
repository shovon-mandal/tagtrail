#!/usr/bin/env bash
# Connect the board to portmap.io (free TCP tunnel) so the tracker can reach gt06-tee
# from the internet without a real IP.
#
#   bash deploy/portmap-board.sh ~/yourname.ovpn     install / replace the tunnel
#   bash deploy/portmap-board.sh status              is it up?
#   bash deploy/portmap-board.sh remove              stop and remove it
#
# The .ovpn file comes from portmap.io -> Configurations (OpenVPN, TCP).
# In portmap.io -> Mapping rules, forward TCP to "port on your PC" = 5023.
set -euo pipefail
CONF=/etc/openvpn/client/portmap.conf
SVC=openvpn-client@portmap

case "${1:-}" in
  status)
    systemctl --no-pager --lines=8 status "$SVC" || true
    ip -brief addr show tun0 2>/dev/null || echo "tun0: not up"
    exit 0 ;;
  remove)
    sudo systemctl disable --now "$SVC" 2>/dev/null || true
    sudo rm -f "$CONF"
    echo "portmap tunnel removed."
    exit 0 ;;
  ""|-h|--help)
    sed -n '2,11p' "$0"; exit 1 ;;
esac

SRC="$1"
[ -f "$SRC" ] || { echo "ERROR: file not found: $SRC"; exit 1; }
grep -q '^remote ' "$SRC" || { echo "ERROR: $SRC does not look like an OpenVPN config"; exit 1; }

echo "== 1/3 openvpn"
command -v openvpn >/dev/null || { sudo apt-get update -y && sudo apt-get install -y openvpn; }

echo "== 2/3 config"
sudo mkdir -p /etc/openvpn/client
sudo cp "$SRC" "$CONF"
# Keep the board's normal internet on the home line - only the mapped port comes through the tunnel.
grep -q 'pull-filter ignore "redirect-gateway"' "$CONF" \
  || echo 'pull-filter ignore "redirect-gateway"' | sudo tee -a "$CONF" >/dev/null
sudo chmod 600 "$CONF"
if grep -qE '^auth-user-pass\s*$' "$CONF"; then
  echo "NOTE: this config asks for a username/password. Put them in /etc/openvpn/client/portmap.auth"
  echo "      (two lines: user, password), then change 'auth-user-pass' to 'auth-user-pass /etc/openvpn/client/portmap.auth'"
fi

echo "== 3/3 start"
sudo systemctl enable "$SVC" >/dev/null
sudo systemctl restart "$SVC"
for i in $(seq 1 20); do
  journalctl -u "$SVC" -n 30 --no-pager 2>/dev/null | grep -q "Initialization Sequence Completed" && break
  sleep 2
done

if journalctl -u "$SVC" -n 50 --no-pager | grep -q "Initialization Sequence Completed"; then
  echo
  echo "Tunnel UP."
  ip -brief addr show tun0 2>/dev/null || true
  systemctl is-active -q gt06-tee && echo "gt06-tee: running" || echo "gt06-tee: NOT running - run: bash deploy/tee-board.sh"
  cat <<EOF

Next:
  1. From your PC (PowerShell):  Test-NetConnection <your-address>.portmap.host -Port <port>
     -> TcpTestSucceeded : True
  2. TagTrail Settings -> GPS trackers -> Both-apps address:  <your-address>.portmap.host,<port>
  3. Tracker panel -> "Send to both apps (proxy ...)"
EOF
else
  echo
  echo "Tunnel did NOT come up. Last log lines:"
  journalctl -u "$SVC" -n 20 --no-pager
  exit 1
fi
