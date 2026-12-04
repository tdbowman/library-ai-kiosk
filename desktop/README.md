# Desktop kiosk (optional)

A native app window (PyQt6) instead of a web page. It uses the same answering
engine, index, settings and analytics database as the web kiosk (`app.py`), so
answers and statistics are the same. It draws its own interface, designed for a
walk-up kiosk: see [DESIGN.md](DESIGN.md).

Most libraries only need the web kiosk, because any browser can show it, on the
kiosk itself or on people's own devices. Use the desktop app on a computer
dedicated to being a kiosk: in kiosk mode it fills the screen, can't be closed,
and never opens a web browser. Links appear as QR codes for visitors' phones.

## Run it

From the repository root, with the virtual environment active and the main
setup done (see `docs/SETUP.md`):

```bash
pip install -r desktop/requirements.txt
python desktop/main.py                # in a window (links open in your browser)
python desktop/main.py --kiosk        # full screen, for the kiosk computer
python desktop/main.py --lang es      # each visitor starts in Spanish
```

The models take a few seconds to load (longer after a restart). Visitors can
type a question meanwhile; it is answered as soon as they are ready.

**Quitting kiosk mode:** Ctrl+Alt+Shift+Q (Cmd+Option+Shift+Q on a Mac).

To start it automatically on a Mac, add it to the kiosk account's Login Items,
or use a LaunchAgent like those in `deploy/launchd/` with
`ProgramArguments` = `venv/bin/python desktop/main.py --kiosk`.

## What it has

- **Answers as they are written**, with progress shown until the first words arrive
- **Suggested questions** on the first screen (`suggested_questions` in `institution.json`)
- **English/Español** for the whole screen and the answers
- **Sources** as cards; in kiosk mode, tapping one shows a QR code to open it on a phone
- **Larger text** (A+, up to 150%) and full keyboard use
- **Email this conversation** (uses the `SMTP_*` settings in `.env`)
- **Privacy:** after 100 seconds without use, "Are you still there?" with a
  20-second countdown. Then it clears, and the language and text size reset.

## Settings in institution.json (all optional)

| Field | What it is |
|---|---|
| `suggested_questions` | `{"en": [...], "es": [...]}`, up to 6 each. Pick questions the kiosk answers well. |
| `help_line` | One sentence on how to reach a person, shown at the bottom (Spanish in `kiosk_translations.es.help_line`) |
| `brand_color` | Main color as `"#RRGGBB"`; must be dark enough for white text (the audit checks) |

## Checking the design

```bash
python desktop/ux_audit.py --screenshots /tmp/kiosk
```

Runs 40 usability and accessibility checks (contrast, target sizes, text sizes,
keyboard, screen-reader names, both languages, the privacy timeout) with a
stand-in engine, and saves a screenshot of each screen. See [DESIGN.md](DESIGN.md).

| File | What it is |
|---|---|
| `main.py` | The app |
| `theme.py` | Colors, sizes and the style sheet |
| `strings.py` | All text, in English and Spanish |
| `ux_audit.py` | Automated usability and accessibility checks |
| `DESIGN.md` | Design principles, and how to test with people |
