#!/bin/bash
# Start the library kiosk by hand (for setup and testing).
# For an always-on kiosk, use the services in docs/DEPLOYMENT.md instead.
#
#   ./start-app.sh
#
# Checks that Ollama, PostgreSQL and the search index are ready, then starts
# Streamlit on port 8501: HTTPS if certs/localhost.pem and certs/localhost-key.pem
# exist, otherwise plain HTTP.
set -e
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"
env_value() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2-; }

echo "Starting the library kiosk..."
echo ""

if [ ! -f .env ]; then
    echo "❌ No .env file. Create it first:  cp .env.example .env  (see docs/SETUP.md)"
    exit 1
fi

if [[ -z "$VIRTUAL_ENV" ]]; then
    source venv/bin/activate
fi

# Ollama (the local AI models)
if curl -s --max-time 5 http://localhost:11434/api/tags > /dev/null 2>&1; then
    echo "✅ Ollama is running"
else
    echo "⚠️  Ollama is not running; starting it..."
    if command -v brew > /dev/null; then brew services start ollama; else sudo systemctl start ollama; fi
    sleep 3
fi

# PostgreSQL (analytics)
DB_USER="$(env_value DB_USER)"; DB_NAME="$(env_value DB_NAME)"
if PGPASSWORD="$(env_value DB_PASSWORD)" psql -h localhost -U "${DB_USER:-library_user}" -d "${DB_NAME:-library_stats}" \
        -c "SELECT 1" > /dev/null 2>&1; then
    echo "✅ PostgreSQL is running"
else
    echo "⚠️  Can't reach the analytics database. Is PostgreSQL running, and do the DB_* settings"
    echo "   in .env match the database you created? (docs/SETUP.md step 4)"
fi

# Search index
INDEX="$(env_value LANCEDB_STORAGE_PATH)"
if [ -n "$INDEX" ] && [ -d "$INDEX" ]; then
    echo "✅ Search index found: $INDEX"
else
    echo "❌ No search index at '${INDEX:-<LANCEDB_STORAGE_PATH not set>}'. Build it first (docs/SETUP.md step 6)."
    exit 1
fi

echo ""
CERT_FILE="certs/localhost.pem"
KEY_FILE="certs/localhost-key.pem"
if [ -f "$CERT_FILE" ] && [ -f "$KEY_FILE" ]; then
    echo "🌐 Kiosk at https://localhost:8501   (Ctrl+C to stop)"
    exec streamlit run app.py --server.port 8501 \
        --server.sslCertFile "$CERT_FILE" --server.sslKeyFile "$KEY_FILE"
else
    echo "🌐 Kiosk at http://localhost:8501   (Ctrl+C to stop)"
    echo "   For HTTPS on your network, see docs/DEPLOYMENT.md"
    exec streamlit run app.py --server.port 8501
fi
