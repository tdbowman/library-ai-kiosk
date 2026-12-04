#!/bin/bash
# Refresh just the opening hours. nightly_refresh.py already re-fetches the hours page
# every night; use this by hand after an unexpected closure, or schedule it on its own
# for a website the nightly refresh doesn't support (see docs/ADAPTING.md).
#
# The kiosk answers hours questions from a snapshot of the hours page (hours_url in institution.json).
# This re-fetches that one page, replaces its chunk in the live index, and restarts
# the kiosk so its in-memory keyword index and hours routing pick it up.

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # the folder this script is in
LOG="$APP_DIR/logs/hours-refresh.log"
# The hours page named in institution.json
HOURS_URL="$("$APP_DIR/venv/bin/python" -c 'import json,sys; print(json.load(open(sys.argv[1]))["website"]["hours_url"])' "$APP_DIR/institution.json")"
cd "$APP_DIR" || exit 1
exec >> "$LOG" 2>&1
echo "[$(date '+%Y-%m-%d %H:%M:%S')] Refreshing hours"

INDEX=$(grep -E '^LANCEDB_STORAGE_PATH=' .env | cut -d= -f2-)
if [ -z "$INDEX" ] || [ ! -f "$INDEX/BUILD_INFO.json" ]; then
    echo "  Live index ($INDEX) was not built by build_index.py; skipping"
    exit 0
fi

"$APP_DIR/venv/bin/python" crawl_to_cache.py --url "$HOURS_URL" || { echo "  fetch failed"; exit 1; }
"$APP_DIR/venv/bin/python" build_index.py --out "$INDEX" --update-url "$HOURS_URL" || { echo "  index update failed"; exit 1; }

# The kiosk runs under launchd with KeepAlive, so stopping it restarts it with fresh data
pkill -f "streamlit run app.py"
echo "[$(date '+%Y-%m-%d %H:%M:%S')] Done; kiosk restarting"
