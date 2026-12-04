#!/bin/bash
# One-time setup: install LaunchDaemons for Streamlit auto-start and health monitoring
# Run with: sudo bash setup-daemon.sh

if [[ $EUID -ne 0 ]]; then
    echo "This script must be run as root: sudo bash setup-daemon.sh"
    exit 1
fi

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # the folder this script is in
# The account the kiosk runs as: whoever ran sudo (override: sudo KIOSK_USER=name bash setup-daemon.sh)
USER="${KIOSK_USER:-$SUDO_USER}"
if [[ -z "$USER" || "$USER" == "root" ]]; then
    echo "Run this with sudo from the account the kiosk should run as (or set KIOSK_USER)."
    exit 1
fi

chmod +x "$APP_DIR/run-daemon.sh"
chmod +x "$APP_DIR/health-check.sh"
mkdir -p "$APP_DIR/logs"
chown "$USER" "$APP_DIR/logs"

echo "Installing Streamlit app LaunchDaemon..."
cat > /Library/LaunchDaemons/com.streamlit.app.plist << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.streamlit.app</string>
    <key>UserName</key>
    <string>$USER</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$APP_DIR/run-daemon.sh</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$APP_DIR</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ThrottleInterval</key>
    <integer>30</integer>
    <key>StandardOutPath</key>
    <string>$APP_DIR/logs/launchd-out.log</string>
    <key>StandardErrorPath</key>
    <string>$APP_DIR/logs/launchd-err.log</string>
</dict>
</plist>
EOF
echo "✅ Created com.streamlit.app.plist"

echo "Installing health check LaunchDaemon..."
cat > /Library/LaunchDaemons/com.streamlit.healthcheck.plist << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.streamlit.healthcheck</string>
    <key>UserName</key>
    <string>$USER</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$APP_DIR/health-check.sh</string>
    </array>
    <key>StartInterval</key>
    <integer>300</integer>
    <key>StandardOutPath</key>
    <string>$APP_DIR/logs/healthcheck-out.log</string>
    <key>StandardErrorPath</key>
    <string>$APP_DIR/logs/healthcheck-err.log</string>
</dict>
</plist>
EOF
echo "✅ Created com.streamlit.healthcheck.plist"

# Unload first in case they're already loaded (re-run scenario)
launchctl unload /Library/LaunchDaemons/com.streamlit.app.plist 2>/dev/null || true
launchctl unload /Library/LaunchDaemons/com.streamlit.healthcheck.plist 2>/dev/null || true

launchctl load /Library/LaunchDaemons/com.streamlit.app.plist
launchctl load /Library/LaunchDaemons/com.streamlit.healthcheck.plist

echo ""
echo "✅ Done. Streamlit will now:"
echo "   • Start automatically at boot"
echo "   • Restart automatically if it crashes (after 30s)"
echo "   • Health-check every 5 minutes"
echo ""
echo "⚠️  Set NTFY_TOPIC (and optionally ALERT_SMS_EMAIL) in .env for alerts,"
echo "   then test them with: bash health-check.sh --test-alert"
echo "   Logs are in: $APP_DIR/logs/"
