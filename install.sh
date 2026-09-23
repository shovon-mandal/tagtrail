#!/usr/bin/env bash
# TagTrail setup for Linux / macOS / Raspberry Pi.  Run once:  ./install.sh
set -e
cd "$(dirname "$0")"
PY=${PYTHON:-python3}
$PY -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' || { echo "Python 3.10+ is needed."; exit 1; }
[ -x .venv/bin/python ] || $PY -m venv .venv
.venv/bin/python -m pip install --upgrade pip -q
.venv/bin/python launcher.py --setup
cat > tagtrail <<'EOS'
#!/usr/bin/env bash
cd "$(dirname "$0")" && exec .venv/bin/python launcher.py "$@"
EOS
chmod +x tagtrail
echo
echo "Setup finished. Start TagTrail with:   ./tagtrail"
echo "Demo (no Google login):                 ./tagtrail --demo"
