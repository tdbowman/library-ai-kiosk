#!/bin/bash
# Admin dashboard launcher, used by a LaunchAgent with KeepAlive
# (deploy/launchd/edu.example.kiosk.admin.plist).
# Serves admin_dashboard/app.py with gunicorn over HTTPS on port 5000, using the same
# certificate as the kiosk (certs/localhost.pem and certs/localhost-key.pem).
# Open: https://<kiosk address>:5000  (log in with ADMIN_USERNAME / ADMIN_PASSWORD from .env)

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # the folder this script is in
cd "$APP_DIR/admin_dashboard" || exit 1

# macOS kills gunicorn's forked workers ("objc ... fork() was called ... Crashing
# instead") unless the Objective-C runtime's fork-safety check is turned off
export OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES

exec "$APP_DIR/venv/bin/gunicorn" \
    --bind 0.0.0.0:5000 \
    --workers 2 \
    --timeout 60 \
    --certfile "$APP_DIR/certs/localhost.pem" \
    --keyfile "$APP_DIR/certs/localhost-key.pem" \
    --access-logfile "$APP_DIR/logs/admin-access.log" \
    --error-logfile "$APP_DIR/logs/admin-error.log" \
    app:app
