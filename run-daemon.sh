#!/bin/bash
# Daemon-safe Streamlit launcher, used by launchd (com.streamlit.app, made by
# setup-daemon.sh), not interactively. No set -e, no prompts, full paths throughout.
# Homebrew paths below are for Apple Silicon Macs (/usr/local on Intel Macs).

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # the folder this script is in
BREW="/opt/homebrew/bin/brew"
PSQL="/opt/homebrew/bin/psql"
LOG="$APP_DIR/logs/daemon.log"

mkdir -p "$APP_DIR/logs"
exec >> "$LOG" 2>&1

echo "[$(date)] Starting run-daemon.sh"

cd "$APP_DIR"
source "$APP_DIR/venv/bin/activate"

# Ensure Ollama is running
if ! curl -s --max-time 5 http://localhost:11434/api/tags > /dev/null 2>&1; then
    echo "[$(date)] Starting Ollama..."
    "$BREW" services start ollama
    sleep 5
fi

# Ensure PostgreSQL is running
if ! "$PSQL" -U library_user -d library_stats -c "SELECT 1" > /dev/null 2>&1; then
    echo "[$(date)] Starting PostgreSQL..."
    "$BREW" services start postgresql@15
    sleep 3
fi

CERT_FILE="$APP_DIR/certs/localhost.pem"
KEY_FILE="$APP_DIR/certs/localhost-key.pem"

echo "[$(date)] Launching Streamlit..."

if [ -f "$CERT_FILE" ] && [ -f "$KEY_FILE" ]; then
    exec "$APP_DIR/venv/bin/streamlit" run app.py \
        --server.port 8501 \
        --server.headless true \
        --server.sslCertFile "$CERT_FILE" \
        --server.sslKeyFile "$KEY_FILE"
else
    exec "$APP_DIR/venv/bin/streamlit" run app.py \
        --server.port 8501 \
        --server.headless true
fi
