#!/usr/bin/env python3
"""
Automated usability and accessibility checks for the desktop kiosk.

Runs the real window with a stand-in answering engine (no models, nothing
written to the analytics database), walks through the main screens, and
measures what can be measured:

  contrast      every text/background color pair (WCAG 2.2 1.4.3, 1.4.11)
  targets       every button and field is at least 48 px tall (WCAG 2.5.8 asks 24)
  text size     no visible text below 15 px; body text 18 px
  line length   at most about 90 characters per line in answers
  names         every control has a name a screen reader can read (WCAG 4.1.2)
  keyboard      Tab reaches every control (WCAG 2.1.1)
  languages     every text exists in English and Spanish
  feedback      a question shows a reply card at once (Nielsen: 0.1 s)
  privacy       "Are you still there?" after 100 s idle; cleared after 120 s;
                language and text size reset for the next person

    python desktop/ux_audit.py                       # checks, in the background
    python desktop/ux_audit.py --screenshots DIR     # and save screenshots to DIR

Exit status 0 if every check passes. Run it after changing theme.py,
strings.py or the layout. See desktop/DESIGN.md for what each check stands for.
"""

import argparse
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

DESKTOP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(DESKTOP_DIR))
if "--show" not in sys.argv:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QFontMetrics  # noqa: E402
from PyQt6.QtWidgets import QAbstractButton, QApplication, QLabel, QLineEdit, QWidget  # noqa: E402

import main as kiosk  # noqa: E402  (sets up paths, .env)
import theme  # noqa: E402
from strings import TEXT  # noqa: E402

SAMPLE = {
    "en": ("How do I renew a book?",
           "You can renew most books online through **My Library Account**, or ask at the "
           "circulation desk. Items can be renewed up to two times unless someone has requested "
           "them.\n\nSource: https://dom.libanswers.com/faq/404066"),
    "es": ("¿Cómo renuevo un libro?",
           "Puedes renovar la mayoría de los libros en línea desde **My Library Account** o en el "
           "mostrador de préstamo. Se pueden renovar hasta dos veces, salvo que otra persona los "
           "haya pedido.\n\nFuente: https://dom.libanswers.com/faq/404066"),
}


class FakeAnswer:
    """Stands in for llamaindex_rag.StreamingAnswer: yields a canned answer in pieces."""

    def __init__(self, lang):
        """Prepare the canned answer in lang ("en" or "es")."""
        self.lang = lang
        self.result = None

    def start(self):
        """Pretend to search (a short pause, like the real engine)."""
        time.sleep(0.2)

    def __iter__(self):
        """Yield the answer in small pieces, then set .result with two sources."""
        text = SAMPLE[self.lang][1]
        for i in range(0, len(text), 24):
            time.sleep(0.01)
            yield text[i:i + 24]
        self.result = SimpleNamespace(answer=text, source_details=[
            {"title": "How do I renew a book?", "url": "https://dom.libanswers.com/faq/404066"},
            {"title": "Borrowing, Renewing and Returning", "url": "https://research.dom.edu/borrowing"},
        ])


class FakeRag:
    """Stands in for LlamaIndexRAGAdapter."""

    def stream_query(self, question, lang="en"):
        """Return a FakeAnswer (the question itself is ignored)."""
        return FakeAnswer(lang)


def pump(app, seconds=0.0, until=None):
    """Process Qt events for a while, or until until() is true (at most 10 s)."""
    end = time.time() + (seconds or 10)
    while time.time() < end:
        app.processEvents()
        if until and until():
            return True
        time.sleep(0.01)
    return until is None


class Audit:
    """Collects results; prints a table at the end."""

    def __init__(self):
        """Start with no results."""
        self.rows = []

    def check(self, area, ok, detail):
        """Record one result: what was checked, whether it passed, and the measurement."""
        self.rows.append((area, bool(ok), detail))

    def report(self):
        """Print every result and a total; return True if all passed."""
        width = max(len(a) for a, _, _ in self.rows)
        for area, ok, detail in self.rows:
            print(f"{'PASS' if ok else 'FAIL'}  {area:<{width}}  {detail}")
        failed = sum(not ok for _, ok, _ in self.rows)
        print(f"\n{len(self.rows) - failed}/{len(self.rows)} checks passed")
        return failed == 0


def visible(widget_type, root):
    """Visible widgets of a type under root (including root's dialogs)."""
    return [w for w in root.findChildren(widget_type) if w.isVisibleTo(root.window()) and w.isVisible()]


def check_controls(audit, app, root, where):
    """Target size, names and text size of everything visible in root."""
    controls = visible(QAbstractButton, root) + visible(QLineEdit, root)
    small = [f"{c.accessibleName() or c.text()!r} {c.width()}x{c.height()}"
             for c in controls if c.height() < theme.MIN_TARGET or c.width() < theme.MIN_TARGET]
    audit.check(f"targets ({where})", not small,
                f"{len(controls)} controls >= {theme.MIN_TARGET}px" if not small else "too small: " + "; ".join(small))
    unnamed = [type(c).__name__ for c in controls if not (c.accessibleName() or c.text()).strip()]
    audit.check(f"names ({where})", not unnamed,
                f"all {len(controls)} controls named" if not unnamed else f"unnamed: {unnamed}")
    sizes = []
    for lbl in visible(QLabel, root):
        if lbl.text().strip():
            px = lbl.font().pixelSize() if lbl.font().pixelSize() > 0 else lbl.font().pointSizeF() * 96 / 72
            sizes.append((px, lbl.text()[:30]))
    tiny = [f"{t!r} {p:.0f}px" for p, t in sizes if p < 15]
    audit.check(f"text size ({where})", not tiny,
                f"smallest text {min(p for p, _ in sizes):.0f}px" if not tiny else "below 15px: " + "; ".join(tiny))


def main():
    """Run every check (see the module docstring), print the results, exit 0 if all pass."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--screenshots", metavar="DIR", help="save PNG screenshots of each screen here")
    parser.add_argument("--show", action="store_true", help="use the real screen instead of offscreen")
    args = parser.parse_args()
    shots = Path(args.screenshots) if args.screenshots else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv)
    audit = Audit()

    def snap(win, name):
        """Save a screenshot of win as name.png, if --screenshots was given."""
        if shots:
            pump(app, 0.3)
            win.grab().save(str(shots / f"{name}.png"))

    # 1. Colors
    for fg, bg, minimum, what in theme.CONTRAST_PAIRS:
        ratio = theme.contrast_ratio(theme.COLORS[fg], theme.COLORS[bg])
        audit.check("contrast", ratio >= minimum, f"{ratio:5.2f}:1 (needs {minimum}) {what}")

    # 2. Languages
    keys = {code: set(t) for code, t in TEXT.items()}
    missing = {c: sorted(keys["en"] - k) for c, k in keys.items() if keys["en"] - k}
    empty = [f"{c}.{k}" for c, t in TEXT.items() for k, v in t.items() if not str(v).strip()]
    audit.check("languages", not missing and not empty,
                f"{len(keys['en'])} texts in {', '.join(TEXT)}" if not (missing or empty) else f"missing {missing} empty {empty}")

    # 3. Welcome screen
    win = kiosk.KioskWindow(rag_factory=FakeRag, kiosk=True)
    app.installEventFilter(kiosk.ActivityWatcher(win.note_activity))
    win.resize(1280, 900)
    win.show()
    pump(app, until=lambda: win.rag is not None)
    pump(app, 0.3)
    snap(win, "1-welcome-en")
    check_controls(audit, app, win, "welcome")
    n_chips = sum(isinstance(w, kiosk.WrapButton) for w in visible(QAbstractButton, win))
    audit.check("choices (Hick's law)", 3 <= n_chips <= 6, f"{n_chips} suggested questions (3-6)")

    # 4. Keyboard: Tab from the question box must reach every control
    controls = {c for c in visible(QAbstractButton, win) + visible(QLineEdit, win) if c.isEnabled()}
    win.input.setFocus()
    pump(app, 0.05)
    reached = set()
    for _ in range(len(controls) * 3):
        reached.add(app.focusWidget())
        win.focusNextChild()
        app.processEvents()
    unreachable = [c.accessibleName() or c.text() for c in controls - reached]
    audit.check("keyboard", not unreachable,
                f"Tab reaches all {len(controls)} enabled controls" if not unreachable else f"not reachable: {unreachable}")

    # 5. Asking: immediate feedback, then the streamed answer and sources
    win.set_language("es")
    t0 = time.perf_counter()
    win.ask(SAMPLE["es"][0])
    app.processEvents()
    cards = [w for w in win.findChildren(kiosk.AnswerCard)]
    shown = bool(cards) and cards[-1].status.isVisible()
    audit.check("feedback", shown and time.perf_counter() - t0 < 0.1,
                f"progress shown {1000 * (time.perf_counter() - t0):.0f} ms after asking (needs < 100 ms)")
    pump(app, until=lambda: win.worker is None)
    pump(app, 0.3)
    card = win.findChildren(kiosk.AnswerCard)[-1]
    sources = [w for w in card.findChildren(kiosk.WrapButton)]
    audit.check("answer", "Fuente" in card.text and len(sources) == 2,
                f"Spanish answer streamed; {len(sources)} source cards")
    snap(win, "2-answer-es")
    cut = [b.accessibleName()[:30] for b in visible(kiosk.WrapButton, win) if b.needed_height() > b.height()]
    audit.check("wrapping", not cut, "every source card shows all its text" if not cut else f"clipped: {cut}")
    check_controls(audit, app, win, "conversation")
    fm = QFontMetrics(card.body.font())
    cpl = card.body.width() / fm.averageCharWidth()
    audit.check("line length", cpl <= 95, f"about {cpl:.0f} characters per line (50-95 is comfortable)")

    # 6. Largest text size still fits
    for _ in theme.TEXT_SCALES:
        win.change_scale(+1)
    pump(app, 0.3)
    snap(win, "3-answer-largest-text")
    clipped = [b.accessibleName()[:30] for b in visible(kiosk.WrapButton, win) if b.needed_height() > b.height()]
    audit.check("largest text", not clipped and win.findChildren(kiosk.WrapButton),
                f"text at {theme.TEXT_SCALES[-1]:.0%}: nothing clipped" if not clipped else f"clipped: {clipped}")
    win.change_scale(-10)

    # 7. A source as a QR code (kiosk mode)
    sources[0].click()
    pump(app, 0.3)
    qr = [d for d in win.dialogs if isinstance(d, kiosk.QrDialog)]
    audit.check("links", bool(qr), "kiosk mode shows a QR code instead of opening a browser")
    if qr:
        if shots:
            pump(app, 0.2)
            qr[0].grab().save(str(shots / "4-qr-code.png"))
        check_controls(audit, app, qr[0], "QR dialog")
        qr[0].accept()

    # 8. Email dialog: a wrong address is caught before sending
    win.open_email()
    pump(app, 0.2)
    em = [d for d in win.dialogs if isinstance(d, kiosk.EmailDialog)][0]
    em.field.setText("not an address")
    em._send()
    audit.check("errors", em.message.objectName() == "ErrorText" and em.worker is None,
                "an invalid email address is explained, and nothing is sent")
    if shots:
        em.grab().save(str(shots / "5-email-error.png"))
    check_controls(audit, app, em, "email dialog")
    em.reject()

    # 9. Inactivity: warning, countdown, clear and reset for the next person
    win.change_scale(+1)
    win.idle_s = kiosk.IDLE_WARNING_S - 1
    win._idle_tick()
    pump(app, 0.2)
    trapped = not win.composer_bar.isEnabled() and not win.header_bar.isEnabled()
    audit.check("privacy warning", win.overlay.isVisible() and app.focusWidget() is win.keep_btn and trapped,
                f"'Are you still there?' after {kiosk.IDLE_WARNING_S} s; focus on 'Keep' and kept inside the notice")
    snap(win, "6-still-there")
    check_controls(audit, app, win.overlay, "still-there notice")
    win.idle_s = kiosk.IDLE_WARNING_S + kiosk.IDLE_COUNTDOWN_S - 1
    win._idle_tick()
    pump(app, 0.2)
    reset = (not win.messages and win.welcome.isVisible() and win.lang == "en" and win.scale_step == 0
             and not win.overlay.isVisible())
    audit.check("privacy clear", reset,
                f"cleared after {kiosk.IDLE_WARNING_S + kiosk.IDLE_COUNTDOWN_S} s; back to English, normal text")

    ok = audit.report()
    if shots:
        print(f"Screenshots: {shots}")
    win.staff_quit()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
