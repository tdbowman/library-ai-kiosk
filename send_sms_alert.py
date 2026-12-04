#!/usr/bin/env python3
"""
Send a Kiosk Alert as a Text Message
------------------------------------
Emails a short message to the carrier's email-to-SMS gateway
(ALERT_SMS_EMAIL in .env, e.g. 5555550123@tmomail.net for a T-Mobile number) through
the kiosk's email account (SMTP_SERVER / SMTP_PORT / SMTP_USERNAME / SMTP_PASSWORD /
SENDER_EMAIL in .env, the same account used to email chat transcripts).

Used alongside the ntfy push notifications by health-check.sh and
nightly_refresh.py. Carriers deliver these on a best-effort basis (delays of a
few minutes are normal), so ntfy remains the primary channel.

Usage:
    venv/bin/python send_sms_alert.py "Kiosk App is DOWN" "The kiosk is not responding."
    venv/bin/python send_sms_alert.py --test

Exit code 0 = handed to Gmail successfully, 1 = failed (reason printed).
Several addresses can be given in ALERT_SMS_EMAIL, separated by commas.
"""

import os
import smtplib
import sys
from email.mime.text import MIMEText
from pathlib import Path

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent
# Texts are split or truncated by carriers beyond ~160 characters
MAX_CHARS = 300


def send_sms(title: str, message: str) -> None:
    """
    Send one alert to every address in ALERT_SMS_EMAIL.

    Args:
        title: Short heading (becomes the email subject; shown first in the text).
        message: Body text; trimmed to MAX_CHARS.

    Raises:
        RuntimeError: if the settings are missing.
        smtplib.SMTPException / OSError: if Gmail rejects or can't be reached.
    """
    load_dotenv(APP_DIR / ".env")
    to = [a.strip() for a in os.getenv("ALERT_SMS_EMAIL", "").split(",") if a.strip()]
    user, password = os.getenv("SMTP_USERNAME"), os.getenv("SMTP_PASSWORD")
    if not to or not user or not password:
        raise RuntimeError("ALERT_SMS_EMAIL, SMTP_USERNAME and SMTP_PASSWORD must be set in .env")

    msg = MIMEText(message[:MAX_CHARS], "plain", "utf-8")
    msg["Subject"] = title
    msg["From"] = os.getenv("SENDER_EMAIL") or user
    msg["To"] = ", ".join(to)

    with smtplib.SMTP(os.getenv("SMTP_SERVER", "smtp.gmail.com"), int(os.getenv("SMTP_PORT", "587")),
                      timeout=20) as server:
        server.starttls()
        server.login(user, password)
        server.send_message(msg)


def main() -> int:
    """
    Command-line entry point: send_sms_alert.py TITLE MESSAGE, or --test.

    --test sends a fixed test message. Wrong arguments print the usage text.

    Returns:
        Process exit code: 0 if the message was handed to the mail server,
        1 if the arguments were wrong or sending failed (reason printed).
    """
    args = sys.argv[1:]
    if args == ["--test"]:
        args = ["Kiosk alert test",
                "Test text from the library kiosk Mac Mini. If you got this, kiosk alerts reach your phone by text."]
    if len(args) != 2:
        print(__doc__)
        return 1
    try:
        send_sms(*args)
    except Exception as e:
        print(f"Text alert FAILED: {e}")
        return 1
    print(f"Text alert sent to {os.getenv('ALERT_SMS_EMAIL')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
