#!/usr/bin/env bash
# TagTrail - collector + web server together.
#   ./run.sh          -> real tag (needs GoogleFindMyTools, see README)
#   ./run.sh demo     -> sample data only, no Google login
set -e
cd "$(dirname "$0")"
PY=${PYTHON:-python3}

if [ "$1" = "demo" ]; then
  $PY demo_data.py
  exec $PY server.py
fi

if [ ! -d GoogleFindMyTools ]; then
  echo "GoogleFindMyTools folder not found. Run:"
  echo "  git clone https://github.com/leonboe1/GoogleFindMyTools"
  echo "  pip install -r GoogleFindMyTools/requirements.txt"
  exit 1
fi

$PY collector.py &
COLLECTOR=$!
trap 'kill $COLLECTOR 2>/dev/null' EXIT INT TERM
$PY server.py
