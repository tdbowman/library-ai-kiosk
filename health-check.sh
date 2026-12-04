#!/bin/bash
# Health check for the Streamlit kiosk app. Run every 5 minutes by launchd
# (/Library/LaunchDaemons/com.streamlit.healthcheck.plist, made by setup-daemon.sh)
# or systemd (deploy/systemd/library-kiosk-health.*).
# Checks that the web page loads AND that Ollama can actually answer, since a
# page that loads but can't answer questions is still an outage.
# Sends ntfy.sh push notification when app goes down or recovers

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # the folder this script is in
LOG="$APP_DIR/logs/health.log"
DOWN_FLAG="$APP_DIR/logs/.was-down"
# Settings from .env: ntfy topic for push alerts (empty = no push alerts) and the
# address named in alert messages
env_value() { grep -E "^$1=" "$APP_DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2-; }
NTFY_TOPIC="$(env_value NTFY_TOPIC)"
KIOSK_PUBLIC_URL="$(env_value KIOSK_PUBLIC_URL)"
KIOSK_PUBLIC_URL="${KIOSK_PUBLIC_URL:-the kiosk}"
APP_URL="https://localhost:8501"
OLLAMA_URL="http://localhost:11434"
LLM_MODEL="$(env_value LLAMAINDEX_LLM)"
EMBED_MODEL="$(env_value EMBEDDING_MODEL)"
# Must match .env (LLAMAINDEX_LLM, OLLAMA_KEEP_ALIVE, LLM_CONTEXT_WINDOW). Otherwise
# this check reloads the model with Ollama's defaults (4096 ctx, 5-min unload).
# The chat check below sends "think":false, matching LLM_THINKING=false.
KEEP_ALIVE=-1
NUM_CTX=8192

mkdir -p "$APP_DIR/logs"
TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')

notify() {
    local title="$1"
    local msg="$2"
    local priority="${3:-default}"
    local tags="${4:-white_check_mark}"
    [ -n "$NTFY_TOPIC" ] && curl -s --max-time 10 \
        -H "Title: $title" \
        -H "Priority: $priority" \
        -H "Tags: $tags" \
        -d "$msg" \
        "https://ntfy.sh/$NTFY_TOPIC" > /dev/null 2>&1
    # Also as a text message (Gmail -> carrier email-to-SMS; ALERT_SMS_EMAIL in .env)
    "$APP_DIR/venv/bin/python" "$APP_DIR/send_sms_alert.py" "$title" "$msg" >> "$LOG" 2>&1
}

# Manual test of the alert paths:  bash health-check.sh --test-alert
# Sends one ntfy notification and one text message (same channels as a real
# alert) and exits without running the checks or touching the down/recovered state.
if [ "$1" = "--test-alert" ]; then
    if curl -s --max-time 10 -o /dev/null -w "%{http_code}" \
            -H "Title: Kiosk alert test" -H "Priority: default" -H "Tags: test_tube" \
            -d "Test from health-check.sh on the library kiosk computer ($TIMESTAMP). If you can read this, kiosk alerts reach your phone." \
            "https://ntfy.sh/$NTFY_TOPIC" | grep -q "^200$"; then
        echo "[$TIMESTAMP] Test alert sent to ntfy topic $NTFY_TOPIC" | tee -a "$LOG"
    else
        echo "[$TIMESTAMP] Test alert FAILED to reach ntfy.sh" | tee -a "$LOG"
    fi
    "$APP_DIR/venv/bin/python" "$APP_DIR/send_sms_alert.py" "Kiosk alert test" \
        "Test text from health-check.sh on the library kiosk computer ($TIMESTAMP)." 2>&1 | tee -a "$LOG"
    exit 0
fi

PROBLEMS=()

# 1. Web page loads - both the app itself and the public front door (nginx on 443),
#    since visitors use the front door: on 2026-11-05 the app was fine but the 443
#    forwarding was lost, and only checking the app missed the outage.
if ! curl -sk --max-time 10 "$APP_URL/_stcore/health" -o /dev/null --fail 2>&1; then
    PROBLEMS+=("web page not responding")
fi
# (skipped if nothing listens on 443, i.e. no nginx front door is set up)
if nc -z localhost 443 2>/dev/null && \
   ! curl -sk --max-time 10 "https://localhost/_stcore/health" -o /dev/null --fail 2>&1; then
    PROBLEMS+=("kiosk address (port 443 / nginx) not responding")
fi

# 2. Embedding model loads (used to search the library data)
if ! curl -s --max-time 60 --fail "$OLLAMA_URL/api/embed" \
        -d "{\"model\":\"$EMBED_MODEL\",\"input\":\"health check\",\"keep_alive\":$KEEP_ALIVE}" -o /dev/null 2>&1; then
    PROBLEMS+=("Ollama embedding model ($EMBED_MODEL) not responding")
fi

# 3. Chat model produces an answer (60s allows for a cold model load)
if ! curl -s --max-time 60 --fail "$OLLAMA_URL/api/generate" \
        -d "{\"model\":\"$LLM_MODEL\",\"prompt\":\"Reply with OK\",\"stream\":false,\"think\":false,\"keep_alive\":$KEEP_ALIVE,\"options\":{\"num_predict\":3,\"num_ctx\":$NUM_CTX}}" \
        2>/dev/null | grep -q '"response"'; then
    PROBLEMS+=("Ollama chat model ($LLM_MODEL) not answering")
fi

if [ ${#PROBLEMS[@]} -eq 0 ]; then
    echo "[$TIMESTAMP] OK" >> "$LOG"
    # If it was previously down, send recovery notice
    if [ -f "$DOWN_FLAG" ]; then
        rm "$DOWN_FLAG"
        notify "Kiosk App Recovered" \
            "The library kiosk app at $KIOSK_PUBLIC_URL is back online and answering questions." \
            "default" "white_check_mark"
        echo "[$TIMESTAMP] Sent recovery notification" >> "$LOG"
    fi
else
    DETAIL=$(IFS='; '; echo "${PROBLEMS[*]}")
    echo "[$TIMESTAMP] DOWN: $DETAIL" >> "$LOG"
    # Only notify once per outage (not every check)
    if [ ! -f "$DOWN_FLAG" ]; then
        touch "$DOWN_FLAG"
        notify "Kiosk App is DOWN" \
            "The library kiosk app at $KIOSK_PUBLIC_URL is not working: $DETAIL. Check the kiosk computer." \
            "high" "warning"
        echo "[$TIMESTAMP] Sent down notification" >> "$LOG"
    fi
fi
