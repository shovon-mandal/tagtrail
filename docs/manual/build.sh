#!/usr/bin/env bash
# Rebuilds both user guides from the app as it is now:   bash docs/manual/build.sh
# Needs: Python with the app's requirements (or PYTHON=/path/to/python), Node with playwright and its Chromium.
# Uses its own sample database in a temporary folder. Never touches tagtrail.db.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; cd "$here/../.."
py="${PYTHON:-python3}"; port="${PORT:-8099}"
tmp="$(mktemp -d)"; server=""
trap '[ -z "$server" ] || kill "$server" 2>/dev/null || true; rm -rf "$tmp"' EXIT
# The pictures should show an evening, whatever the time is now
off=$(( 19 - 10#$(date -u +%H) )); [ "$off" -le 12 ] || off=$((off - 24)); [ "$off" -ge -11 ] || off=$((off + 24))
if [ "$off" -gt 0 ]; then export TZ="Etc/GMT-$off"; elif [ "$off" -lt 0 ]; then export TZ="Etc/GMT+$((-off))"; else export TZ="Etc/GMT"; fi
export TAGTRAIL_DB="$tmp/demo.db" TAGTRAIL_PORT="$port"
"$py" docs/manual/demo.py
"$py" docs/manual/serve.py >"$tmp/server.log" 2>&1 & server=$!
for _ in $(seq 40); do curl -fs "http://localhost:$port/" >/dev/null && break; sleep .5; done
kill -0 "$server" 2>/dev/null || { cat "$tmp/server.log"; exit 1; }
node docs/manual/shots.js "http://localhost:$port" "$tmp/shots"
node docs/manual/build.js "$tmp/shots" "${OUT:-docs}"
