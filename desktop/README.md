# Desktop kiosk (optional)

A native app window (PyQt6) instead of a web page, for a computer that is set
up as a dedicated kiosk. It answers questions with the same engine, index,
settings and analytics database as the web kiosk; it just draws its own window.

Most libraries only need the web kiosk (`app.py`): any browser can show it, on
the kiosk itself or on people's own devices. Use this desktop version when you
want an app that is not a browser, for example so the kiosk cannot be used to
browse other websites.

## Run it

From the repository root, with the virtual environment active and the main
setup done (see `docs/SETUP.md`):

```bash
pip install -r desktop/requirements.txt
python desktop/main.py
```

The first start takes 20 to 30 seconds while the models load.

## What it has

- The same answers and "View Sources" panels as the web kiosk
- Email transcript (uses the `SMTP_*` settings in `.env`)
- Clears the conversation after 2 minutes without activity
- Title, logo and transcript heading from `institution.json`

It answers in English only for now, and shows each answer when it is complete
rather than as it is written.
