#!/usr/bin/env bash
# TagTrail - auto-update from GitHub.
# Runs as root every 2 minutes (tagtrail-update.timer, created by setup-board.sh).
# If GitHub has new commits: pull them, update packages if needed, restart TagTrail.
# Your login (secrets.json), history (tagtrail.db) and .venv are in .gitignore,
# so an update never touches them.
set -e
cd "$(dirname "$0")/.."
OWNER=$(stat -c %U .)
as_owner() { runuser -u "$OWNER" -- "$@"; }

as_owner git fetch -q origin
LOCAL=$(as_owner git rev-parse HEAD)
REMOTE=$(as_owner git rev-parse '@{u}')
# The version TagTrail was last restarted on. A "git pull" by hand brings the code but restarts
# nothing; without this the running app would stay old until the next GitHub change.
STAMP=.deployed-commit
RUNNING=$(cat "$STAMP" 2>/dev/null || echo "unknown")   # first run: restart once to be sure
if [ "$LOCAL" = "$REMOTE" ] && [ "$RUNNING" = "$LOCAL" ]; then
  exit 0
fi

echo "TagTrail update: ${RUNNING:0:7} -> ${REMOTE:0:7}"
if [ "$RUNNING" = "unknown" ]; then
  CHANGED=$(as_owner git diff --name-only "$LOCAL" "$REMOTE")
else
  CHANGED=$( (as_owner git diff --name-only "$RUNNING" "$REMOTE" 2>/dev/null) || echo "requirements.txt")
fi
as_owner git reset -q --hard "$REMOTE"      # the board never edits code, GitHub always wins

if echo "$CHANGED" | grep -qE 'requirements\.txt|launcher\.py'; then
  echo "Dependencies may have changed, running setup..."
  as_owner .venv/bin/python launcher.py --setup
fi

systemctl restart tagtrail-collector tagtrail-web
if echo "$CHANGED" | grep -q 'deploy/gt06-tee\.py' && systemctl is-enabled -q gt06-tee 2>/dev/null; then
  systemctl restart gt06-tee
fi
echo "$REMOTE" > "$STAMP"
echo "TagTrail restarted with the new code."
