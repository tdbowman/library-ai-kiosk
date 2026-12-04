#!/usr/bin/env python3
"""
Library AI Kiosk: desktop app
=============================
A native window (PyQt6) for the library kiosk, as an alternative to the web
page (app.py). It uses the same answering engine, search index, settings and
analytics database, so answers and statistics are the same.

Designed for a walk-up kiosk; the reasoning behind each choice is in
desktop/DESIGN.md, and desktop/ux_audit.py measures the design (contrast,
target sizes, text sizes, keyboard access, accessible names).

    python desktop/main.py               # in a window
    python desktop/main.py --kiosk       # full screen, links shown as QR codes, can't be closed
    python desktop/main.py --lang es     # start in Spanish

In kiosk mode, Ctrl+Alt+Shift+Q (Cmd+Alt+Shift+Q on a Mac) quits.

@author:  Tim Bowman / Claude
@date:    Dec 2026 (replaces the Feb 2026 desktop app)
"""

import argparse
import io
import os
import re
import smtplib
import sys
from datetime import datetime
from email.mime.text import MIMEText
from html import escape
from pathlib import Path
from urllib.parse import urlparse

# ── Paths: run from the repository root, like the web kiosk ─────────────────
DESKTOP_DIR = Path(__file__).resolve().parent
APP_DIR = DESKTOP_DIR.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(DESKTOP_DIR))
os.chdir(APP_DIR)   # relative paths in .env (the index) resolve as for app.py

from dotenv import load_dotenv  # noqa: E402

load_dotenv(APP_DIR / ".env")

from PyQt6.QtCore import QEvent, QObject, Qt, QThread, QTimer, QUrl, pyqtSignal  # noqa: E402
from PyQt6.QtGui import QDesktopServices, QIcon, QKeySequence, QPixmap, QShortcut  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

import theme  # noqa: E402
from institution import INSTITUTION  # noqa: E402
from strings import DEFAULT_SUGGESTIONS, TEXT  # noqa: E402

# ── Settings ─────────────────────────────────────────────────────────────────
IDLE_WARNING_S = 100     # with a conversation on screen: ask "Are you still there?" after this
IDLE_COUNTDOWN_S = 20    # then clear after this many more seconds (2 minutes in all, like the web kiosk)
IDLE_RESET_S = 120       # without a conversation: quietly reset language and text size
MAX_QUESTION = 500       # characters
COLUMN_WIDTH = 900       # px; keeps answer lines to a readable 70-90 characters
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME = os.getenv("SMTP_USERNAME")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")
SENDER_EMAIL = os.getenv("SENDER_EMAIL")


def load_rag():
    """
    Create the answering engine (the slow part of starting: loads the models).

    Imported here, not at the top, so ux_audit.py can run the window with a
    stand-in engine and without the models.

    Returns:
        A LlamaIndexRAGAdapter.
    """
    from llamaindex_rag import LlamaIndexRAGAdapter
    return LlamaIndexRAGAdapter()


def answer_html(text: str) -> str:
    """
    Turn an answer's plain text into the small HTML subset a QLabel shows.

    Escapes the text, makes web addresses into links, turns **bold** into bold
    and "- " / "* " list lines into bullets, and keeps line breaks.

    Args:
        text: The answer as the model wrote it.

    Returns:
        HTML for a rich-text QLabel.
    """
    link = theme.COLORS["link"]
    html = escape(text.strip())
    html = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html)
    html = re.sub(
        r"(https?://[^\s<>\"')\]]+[^\s<>\"')\].,;:!?])",
        lambda m: f'<a href="{m.group(1)}" style="color:{link}; text-decoration:underline;">{m.group(1)}</a>',
        html,
    )
    lines = [re.sub(r"^\s*[-*]\s+", "•&nbsp;", line) for line in html.split("\n")]
    return "<br>".join(lines)


def trimmed_logo(path: str, height: int) -> QPixmap:
    """
    The logo scaled to a height, with any plain white border cut off first
    (many logo files have wide margins that would make the logo look tiny).
    """
    img = QPixmap(path).toImage()
    w, h = img.width(), img.height()

    def blank_row(y):
        """True if row y is (nearly) white, sampling about 200 pixels."""
        return all(img.pixelColor(x, y).lightness() > 245 for x in range(0, w, max(1, w // 200)))

    def blank_col(x):
        """True if column x is (nearly) white, sampling about 200 pixels."""
        return all(img.pixelColor(x, y).lightness() > 245 for y in range(0, h, max(1, h // 200)))

    top = next((y for y in range(h) if not blank_row(y)), 0)
    bottom = next((y for y in range(h - 1, -1, -1) if not blank_row(y)), h - 1)
    left = next((x for x in range(w) if not blank_col(x)), 0)
    right = next((x for x in range(w - 1, -1, -1) if not blank_col(x)), w - 1)
    if right > left and bottom > top:
        img = img.copy(left, top, right - left + 1, bottom - top + 1)
    return QPixmap.fromImage(img).scaledToHeight(height, Qt.TransformationMode.SmoothTransformation)


def clean_answer(text: str) -> str:
    """The answer without any "Answer:" preamble (as the web kiosk shows it)."""
    return text.split("Answer:", 1)[1].strip() if "Answer:" in text else text.strip()


# ── Background work (the window never freezes) ───────────────────────────────

class InitWorker(QThread):
    """Loads the answering engine in the background."""
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, factory):
        """
        Args:
            factory: Function returning the answering engine (load_rag, or a stand-in).
        """
        super().__init__()
        self.factory = factory

    def run(self):
        """Create the engine and emit ready(engine), or failed(message)."""
        try:
            self.ready.emit(self.factory())
        except Exception as exc:   # shown to staff in a dialog
            self.failed.emit(str(exc))


class AnswerWorker(QThread):
    """Answers one question, emitting the answer as it is written."""
    writing = pyqtSignal()        # the search is done and the first words are ready
    chunk = pyqtSignal(str)       # the next piece of the answer
    done = pyqtSignal(object)     # the FinalResult (answer, sources, timing)
    failed = pyqtSignal(str)

    def __init__(self, rag, question: str, lang: str):
        """
        Args:
            rag: The answering engine.
            question: The visitor's question.
            lang: "en" or "es": the language to answer in.
        """
        super().__init__()
        self.rag, self.question, self.lang = rag, question, lang

    def run(self):
        """Stream the answer (the engine logs the question for the analytics)."""
        try:
            answer = self.rag.stream_query(self.question, lang=self.lang)
            answer.start()
            self.writing.emit()
            for piece in answer:
                self.chunk.emit(piece)
            self.done.emit(answer.result)
        except Exception as exc:
            self.failed.emit(str(exc))


class EmailWorker(QThread):
    """Sends a transcript by email in the background (SMTP can take seconds)."""
    finished_ok = pyqtSignal(bool)

    def __init__(self, recipient: str, subject: str, body: str):
        """
        Args:
            recipient: The visitor's email address.
            subject: The email's subject line.
            body: The transcript text.
        """
        super().__init__()
        self.recipient, self.subject, self.body = recipient, subject, body

    def run(self):
        """Send with the SMTP_* settings from .env; emit True if it was sent."""
        try:
            if not (SMTP_USERNAME and SMTP_PASSWORD and SENDER_EMAIL):
                raise RuntimeError("SMTP settings are missing from .env")
            msg = MIMEText(self.body, "plain", "utf-8")
            msg["From"], msg["To"], msg["Subject"] = SENDER_EMAIL, self.recipient, self.subject
            with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=20) as server:
                server.starttls()
                server.login(SMTP_USERNAME, SMTP_PASSWORD)
                server.send_message(msg)
            self.finished_ok.emit(True)
        except Exception as exc:
            print(f"Email error: {exc}", file=sys.stderr)
            self.finished_ok.emit(False)


# ── Small building blocks ────────────────────────────────────────────────────

def make_label(text: str = "", name: str = "", wrap: bool = True, rich: bool = False) -> QLabel:
    """
    A QLabel styled by object name.

    Args:
        text: The label text.
        name: Object name for the style sheet (e.g. "Intro").
        wrap: Wrap long lines.
        rich: Show as HTML (otherwise plain text, so nothing in it is interpreted).

    Returns:
        The label.
    """
    lbl = QLabel(text)
    if name:
        lbl.setObjectName(name)
    lbl.setWordWrap(wrap)
    lbl.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
    return lbl


class WrapButton(QPushButton):
    """
    A button whose text wraps onto several lines (QPushButton's own text can't).

    Used for the suggested questions and the source cards, whose text is long,
    and grows with the text size. Still a real button for the keyboard and for
    screen readers.
    """

    def __init__(self, lines, name: str, accessible: str = ""):
        """
        Args:
            lines: (text, object name) pairs, one QLabel each, top to bottom.
            name: Object name of the button for the style sheet ("Chip" or "SourceCard").
            accessible: What a screen reader says; default all the lines.
        """
        super().__init__()
        self.setObjectName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        box = QVBoxLayout(self)
        box.setContentsMargins(18, 12, 18, 12)
        box.setSpacing(2)
        self.labels = []
        for text, lname in lines:
            lbl = make_label(text, lname)
            lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            box.addWidget(lbl)
            self.labels.append(lbl)
        self.setAccessibleName(accessible or " ".join(t for t, _ in lines))

    def needed_height(self) -> int:
        """Height that shows every line of the wrapped text at the current width."""
        inner = max(self.width() - 36, 100)
        h = 0
        for lbl in self.labels:
            lbl.ensurePolished()   # use the style sheet's font size, not the default
            h += lbl.heightForWidth(inner)
        return max(theme.MIN_TARGET, h + 24 + 2 * (len(self.labels) - 1))

    def fit_height(self):
        """Grow or shrink to fit the wrapped text."""
        self.setFixedHeight(self.needed_height())

    def resizeEvent(self, event):
        """Re-fit when the window (and so the button) changes width."""
        super().resizeEvent(event)
        self.fit_height()

    def showEvent(self, event):
        """Fit once the button is on screen and styled."""
        super().showEvent(event)
        QTimer.singleShot(0, self.fit_height)

    def event(self, ev):
        """Re-fit when the text size changes (a new style sheet)."""
        if ev.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            QTimer.singleShot(0, self.fit_height)
        return super().event(ev)


class AnswerCard(QFrame):
    """One answer: who is speaking, progress while it is being found, the text, its sources."""

    def __init__(self, window: "KioskWindow", lang: str):
        """
        Args:
            window: The main window (for opening links and the current texts).
            lang: Language of this answer (its labels stay in it).
        """
        super().__init__()
        self.setObjectName("AnswerCard")
        self.kiosk_win, self.lang, self.text = window, lang, ""
        t = TEXT[lang]
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 18, 24, 20)
        box.setSpacing(10)
        box.addWidget(make_label(t["assistant"], "Speaker"))
        self.status = make_label("", "Thinking")
        box.addWidget(self.status)
        self.body = make_label("", "AnswerText", rich=True)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.body.setOpenExternalLinks(False)
        self.body.linkActivated.connect(window.open_link)
        self.body.setAccessibleName(t["answer"])
        self.body.hide()
        box.addWidget(self.body)
        self.sources_box = QVBoxLayout()
        self.sources_box.setSpacing(8)
        box.addLayout(self.sources_box)
        self._stage, self._dots = "", 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def set_stage(self, key: str):
        """Show a progress line (e.g. "Searching the library website...") with moving dots."""
        self._stage = TEXT[self.lang][key]
        self._dots = 0
        self._tick()
        self.status.show()
        self._timer.start(450)

    def _tick(self):
        """Advance the dots: a sign the kiosk is still working (visibility of status)."""
        self._dots = self._dots % 3 + 1
        self.status.setText(self._stage + "." * self._dots + " " * (3 - self._dots))

    def append(self, piece: str):
        """Add the next words of the answer as they arrive."""
        self.text += piece
        if self.status.isVisible() and self.text.strip():
            self._timer.stop()
            self.status.hide()
            self.body.show()
        self.body.setText(answer_html(clean_answer(self.text)))

    def finish(self, result):
        """Show the final answer and a card for each source page."""
        self._timer.stop()
        self.status.hide()
        self.text = clean_answer(self.text or getattr(result, "answer", ""))
        self.body.setText(answer_html(self.text))
        self.body.setAccessibleDescription(self.text)
        self.body.show()
        details = [d for d in (getattr(result, "source_details", None) or []) if d.get("url")][:3]
        if details:
            self.sources_box.addSpacing(4)
            self.sources_box.addWidget(make_label(TEXT[self.lang]["sources"], "SectionLabel"))
            for d in details:
                self.sources_box.addWidget(self.kiosk_win.source_card(d, self.lang))

    def fail(self):
        """Show a friendly error instead of an answer (details go to the log)."""
        self._timer.stop()
        self.status.hide()
        self.text = TEXT[self.lang]["error"]
        self.body.setText(answer_html(self.text))
        self.body.show()


class Dialog(QDialog):
    """Base for the app's pop-ups: a white card, closed by Esc, cleared with the session."""

    def __init__(self, window: "KioskWindow", title: str):
        """
        Args:
            window: The main window.
            title: Heading of the dialog.
        """
        super().__init__(window)
        self.setModal(True)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(32, 28, 32, 28)
        self.box.setSpacing(14)
        self.box.addWidget(make_label(title, "DialogTitle"))
        window.dialogs.append(self)
        self.finished.connect(lambda _: window.dialogs.remove(self) if self in window.dialogs else None)


class QrDialog(Dialog):
    """Shows a web address as a QR code, so visitors open it on their own phone."""

    def __init__(self, window: "KioskWindow", url: str, title: str, lang: str):
        """
        Args:
            window: The main window.
            url: The address to encode.
            title: The page's title, shown above the code.
            lang: Language of the dialog's text.
        """
        t = TEXT[lang]
        super().__init__(window, t["qr_title"])
        self.box.addWidget(make_label(title, "DialogText"))
        import segno
        buf = io.BytesIO()
        segno.make(url, error="m").save(buf, kind="png", scale=9, border=2)
        pix = QPixmap()
        pix.loadFromData(buf.getvalue())
        code = QLabel()
        code.setPixmap(pix)
        code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        code.setAccessibleName(f"QR code for {url}")
        self.box.addWidget(code)
        self.box.addWidget(make_label(t["qr_text"], "DialogText"))
        self.box.addWidget(make_label(url, "Url"))
        row = QHBoxLayout()
        row.addStretch()
        close = QPushButton(t["close"])
        close.setObjectName("PrimaryButton")
        close.clicked.connect(self.accept)
        close.setDefault(True)
        row.addWidget(close)
        self.box.addLayout(row)


class EmailDialog(Dialog):
    """Asks for an email address, checks it, and sends the conversation."""

    def __init__(self, window: "KioskWindow", lang: str):
        """
        Args:
            window: The main window (provides the transcript).
            lang: Language of the dialog and the email.
        """
        t = TEXT[lang]
        super().__init__(window, t["email_title"])
        self.t, self.kiosk_win, self.lang, self.worker = t, window, lang, None
        label = make_label(t["email_label"], "DialogText")
        self.field = QLineEdit()
        self.field.setObjectName("Input")
        self.field.setPlaceholderText(t["email_placeholder"])
        self.field.setAccessibleName(t["email_label"])
        self.field.setInputMethodHints(Qt.InputMethodHint.ImhEmailCharactersOnly)
        label.setBuddy(self.field)
        self.message = make_label("", "Hint")
        self.box.addWidget(label)
        self.box.addWidget(self.field)
        self.box.addWidget(self.message)
        self.box.addWidget(make_label(t["email_privacy"], "Hint"))
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton(t["cancel"])
        cancel.setObjectName("SecondaryButton")
        cancel.clicked.connect(self.reject)
        self.send = QPushButton(t["email_send"])
        self.send.setObjectName("PrimaryButton")
        self.send.setDefault(True)
        self.send.clicked.connect(self._send)
        row.addWidget(cancel)
        row.addWidget(self.send)
        self.box.addLayout(row)
        self.field.returnPressed.connect(self._send)
        self.field.setFocus()

    def _show(self, key: str, name: str):
        """Show a message under the field (error in red, success in green)."""
        self.message.setObjectName(name)
        self.message.setText(self.t[key])
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)

    def _send(self):
        """Check the address (error prevention), then send in the background."""
        address = self.field.text().strip()
        if not EMAIL_RE.match(address):
            self._show("email_invalid", "ErrorText")
            self.field.setFocus()
            return
        self._show("email_sending", "Hint")
        self.send.setEnabled(False)
        self.field.setEnabled(False)
        subject = self.t["subject"].format(date=datetime.now().strftime("%Y-%m-%d %H:%M"))
        self.worker = EmailWorker(address, subject, self.kiosk_win.transcript(self.lang))
        self.worker.finished_ok.connect(self._sent)
        self.worker.start()

    def _sent(self, ok: bool):
        """Say whether it worked; close a moment after success."""
        if ok:
            self._show("email_sent", "SuccessText")
            QTimer.singleShot(1800, self.accept)
        else:
            self._show("email_failed", "ErrorText")
            self.send.setEnabled(True)
            self.field.setEnabled(True)


class ActivityWatcher(QObject):
    """Notes every key press, tap, click and scroll, for the inactivity clear."""

    EVENTS = {QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel,
              QEvent.Type.TouchBegin, QEvent.Type.MouseMove}

    def __init__(self, on_activity):
        """
        Args:
            on_activity: Called with no arguments for each user action.
        """
        super().__init__()
        self.on_activity = on_activity

    def eventFilter(self, obj, event):
        """Pass every event on unchanged, noting user actions."""
        if event.type() in self.EVENTS:
            self.on_activity()
        return False


# ── The window ───────────────────────────────────────────────────────────────

class KioskWindow(QMainWindow):
    """The kiosk: header, welcome screen or conversation, question box, footer."""

    def __init__(self, rag_factory=load_rag, kiosk: bool = False, lang: str = "en"):
        """
        Build the window and start loading the answering engine in the background.

        Args:
            rag_factory: Function returning the answering engine.
            kiosk: Full screen, links as QR codes only, and closing disabled.
            lang: The language each new visitor starts in ("en" or "es").
        """
        super().__init__()
        self.kiosk = kiosk
        self.default_lang = lang if lang in TEXT else "en"
        self.lang = self.default_lang
        self.scale_step = 0
        self.rag = None
        self.messages = []          # {"role", "content", "sources"} for the transcript
        self.dialogs = []
        self.worker = None
        self.pending = None         # (question, card) asked before the engine was ready
        self.session = 0            # bumped on every reset; late answers for old sessions are dropped
        self.idle_s = 0
        self.allow_quit = not kiosk

        self.setWindowTitle(INSTITUTION.kiosk_title)
        self.setMinimumSize(820, 640)
        self.resize(1180, 900)
        self._build()
        self.apply_scale()
        self.retranslate()

        self.idle_timer = QTimer(self)
        self.idle_timer.timeout.connect(self._idle_tick)
        self.idle_timer.start(1000)

        self.init_worker = InitWorker(rag_factory)
        self.init_worker.ready.connect(self._engine_ready)
        self.init_worker.failed.connect(self._engine_failed)
        self.init_worker.start()

    # ── Layout ───────────────────────────────────────────────────────────────

    def _build(self):
        """Create every part of the window once; texts are filled in by retranslate()."""
        page = QWidget()
        page.setObjectName("Page")
        self.setCentralWidget(page)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_header())

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        holder.setObjectName("Column")
        hold = QHBoxLayout(holder)
        hold.setContentsMargins(24, 28, 24, 28)
        hold.addStretch(1)
        self.column = QWidget()
        self.column.setObjectName("Column")
        self.column.setMaximumWidth(COLUMN_WIDTH)
        self.column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.col = QVBoxLayout(self.column)
        self.col.setContentsMargins(0, 0, 0, 0)
        self.col.setSpacing(18)
        self.welcome = self._build_welcome()
        self.col.addWidget(self.welcome)
        self.col.addStretch(1)
        hold.addWidget(self.column, 100)
        hold.addStretch(1)
        self.scroll.setWidget(holder)
        self.scroll.verticalScrollBar().rangeChanged.connect(self._follow_answer)
        outer.addWidget(self.scroll, 1)
        outer.addWidget(self._build_composer())

        self.toast = make_label("", "Toast", wrap=False)
        self.toast.setParent(page)
        self.toast.hide()
        self.overlay = self._build_overlay(page)

    def _build_header(self) -> QWidget:
        """Logo and title on the left; conversation, language and text-size controls on the right."""
        bar = self.header_bar = QWidget()
        bar.setObjectName("Header")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(bar)
        row.setContentsMargins(24, 14, 24, 14)
        row.setSpacing(10)
        if INSTITUTION.logo_path:
            badge = QLabel()
            badge.setPixmap(trimmed_logo(INSTITUTION.logo_path, 44))
            badge.setStyleSheet("background:#FFFFFF; border-radius:8px; padding:4px 8px;")
            badge.setAccessibleName(INSTITUTION.library_name)
            row.addWidget(badge)
            row.addSpacing(8)
        self.title = make_label("", "Title")
        self.title.setAccessibleName(INSTITUTION.kiosk_title)
        row.addWidget(self.title, 1)

        def header_button(handler, name="HeaderButton", checkable=False):
            """A header button styled by name, calling handler when pressed."""
            b = QPushButton()
            b.setObjectName(name)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setCheckable(checkable)
            b.clicked.connect(handler)
            return b

        # Two toggle buttons, each its own Tab stop (a radio group would let Tab
        # reach only the selected one); retranslate() keeps exactly one checked.
        self.lang_buttons = {}
        for code in TEXT:
            b = header_button(lambda _=False, c=code: self.set_language(c), "LangButton", True)
            b.setText(TEXT[code]["language_name"])
            b.setAccessibleName(TEXT[code]["language_name"])
            row.addWidget(b)
            self.lang_buttons[code] = b
        row.addSpacing(14)
        self.smaller_btn = header_button(lambda: self.change_scale(-1))
        self.larger_btn = header_button(lambda: self.change_scale(+1))
        row.addWidget(self.smaller_btn)
        row.addWidget(self.larger_btn)
        return bar

    def _build_welcome(self) -> QWidget:
        """The first screen: a greeting, what the kiosk does, and questions to try."""
        w = QWidget()
        box = QVBoxLayout(w)
        box.setContentsMargins(0, 12, 0, 0)
        box.setSpacing(12)
        self.welcome_title = make_label("", "Welcome")
        self.welcome_intro = make_label("", "Intro")
        self.try_label = make_label("", "SectionLabel")
        box.addWidget(self.welcome_title)
        box.addWidget(self.welcome_intro)
        box.addSpacing(18)
        box.addWidget(self.try_label)
        self.chips = QGridLayout()
        self.chips.setHorizontalSpacing(12)
        self.chips.setVerticalSpacing(12)
        box.addLayout(self.chips)
        return w

    def _build_composer(self) -> QWidget:
        """The question box with its button and hint, and the footer, pinned to the bottom."""
        bar = self.composer_bar = QWidget()
        bar.setObjectName("Composer")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        outer = QHBoxLayout(bar)
        outer.setContentsMargins(24, 16, 24, 14)
        outer.addStretch(1)
        inner = QVBoxLayout()
        inner.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.input = QLineEdit()
        self.input.setObjectName("Input")
        self.input.setMaxLength(MAX_QUESTION)
        self.input.setClearButtonEnabled(True)
        self.input.textChanged.connect(self._update_send)
        self.input.returnPressed.connect(self.ask_from_input)
        self.send_btn = QPushButton()
        self.send_btn.setObjectName("PrimaryButton")
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.clicked.connect(self.ask_from_input)
        row.addWidget(self.input, 1)
        row.addWidget(self.send_btn)
        inner.addLayout(row)
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        self.hint = make_label("", "Hint")
        row2.addWidget(self.hint, 1)
        self.email_btn = QPushButton()
        self.new_btn = QPushButton()
        for b, handler in ((self.email_btn, self.open_email),
                           (self.new_btn, lambda: self.reset_session(keep_preferences=True))):
            b.setObjectName("SecondaryButton")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(handler)
            row2.addWidget(b)
        inner.addLayout(row2)
        self.footer = make_label("", "Footer")
        inner.addWidget(self.footer)
        holder = QWidget()
        holder.setLayout(inner)
        holder.setMaximumWidth(COLUMN_WIDTH)
        outer.addWidget(holder, 100)
        outer.addStretch(1)
        return bar

    def _build_overlay(self, parent: QWidget) -> QWidget:
        """The "Are you still there?" notice, over a dimmed window."""
        ov = QWidget(parent)
        ov.setObjectName("Overlay")
        ov.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        lay = QVBoxLayout(ov)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card = QFrame()
        card.setObjectName("DialogCard")
        card.setFixedWidth(560)
        box = QVBoxLayout(card)
        box.setContentsMargins(36, 32, 36, 32)
        box.setSpacing(14)
        self.ov_title = make_label("", "DialogTitle")
        self.ov_text = make_label("", "DialogText")
        self.ov_count = make_label("", "Countdown")
        self.ov_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.keep_btn = QPushButton()
        self.keep_btn.setObjectName("PrimaryButton")
        self.keep_btn.clicked.connect(self.dismiss_overlay)
        self.clear_btn = QPushButton()
        self.clear_btn.setObjectName("SecondaryButton")
        self.clear_btn.clicked.connect(lambda: self.reset_session())
        for wdg in (self.ov_title, self.ov_text, self.ov_count, self.keep_btn, self.clear_btn):
            box.addWidget(wdg)
        lay.addWidget(card)
        ov.hide()
        return ov

    # ── Language and text size ───────────────────────────────────────────────

    def t(self, key: str) -> str:
        """A text in the current language."""
        return TEXT[self.lang][key]

    def retranslate(self):
        """Put every fixed text in the current language (the conversation keeps its own)."""
        lang = self.lang
        self.title.setText(INSTITUTION.kiosk_text("kiosk_title", lang))
        self.email_btn.setText(self.t("email"))
        self.email_btn.setToolTip(self.t("email_tip"))
        self.email_btn.setAccessibleName(self.t("email_tip"))
        self.new_btn.setText(self.t("new_chat"))
        self.new_btn.setToolTip(self.t("new_chat_tip"))
        self.new_btn.setAccessibleName(self.t("new_chat"))
        for code, b in self.lang_buttons.items():
            b.setChecked(code == lang)
        for b, key in ((self.smaller_btn, "smaller"), (self.larger_btn, "larger")):
            b.setText(self.t(key))
            b.setToolTip(self.t(key + "_name"))
            b.setAccessibleName(self.t(key + "_name"))
        self.welcome_title.setText(self.t("welcome"))
        self.welcome_intro.setText(INSTITUTION.kiosk_text("kiosk_intro", lang))
        self.try_label.setText(self.t("try_asking"))
        self.input.setPlaceholderText(self.t("placeholder"))
        self.input.setAccessibleName(self.t("placeholder").rstrip("…"))
        self.send_btn.setText(self.t("send"))
        self.send_btn.setAccessibleName(self.t("send_name"))
        self.hint.setText(self.t("hint"))
        help_line = INSTITUTION.kiosk_text("help_line", lang)
        self.footer.setText(self.t("disclaimer") + (("  " + help_line) if help_line else ""))
        self.ov_title.setText(self.t("still_there"))
        self.ov_text.setText(self.t("clearing_soon"))
        self.keep_btn.setText(self.t("keep"))
        self.clear_btn.setText(self.t("clear_now"))
        self._fill_suggestions()
        self._update_buttons()

    def _fill_suggestions(self):
        """Show up to 6 suggested questions, in two columns."""
        while self.chips.count():
            w = self.chips.takeAt(0).widget()
            if w:
                w.deleteLater()
        questions = (INSTITUTION.suggested_questions.get(self.lang)
                     or DEFAULT_SUGGESTIONS.get(self.lang, []))[:6]
        for i, q in enumerate(questions):
            chip = WrapButton([(q, "")], "Chip")
            chip.clicked.connect(lambda _=False, text=q: self.ask(text))
            self.chips.addWidget(chip, i // 2, i % 2)
        QTimer.singleShot(0, self._refit)

    def set_language(self, code: str):
        """Switch the language of the screen and of the next answers."""
        if code != self.lang:
            self.lang = code
            self.retranslate()

    def change_scale(self, step: int):
        """Make the text larger or smaller (one of theme.TEXT_SCALES)."""
        self.scale_step = max(0, min(len(theme.TEXT_SCALES) - 1, self.scale_step + step))
        self.apply_scale()

    def apply_scale(self):
        """Apply the style sheet for the current text size, and re-fit wrapped buttons."""
        QApplication.instance().setStyleSheet(theme.build_stylesheet(theme.TEXT_SCALES[self.scale_step]))
        self.smaller_btn.setEnabled(self.scale_step > 0)
        self.larger_btn.setEnabled(self.scale_step < len(theme.TEXT_SCALES) - 1)
        QTimer.singleShot(0, self._refit)

    def _refit(self):
        """Re-fit every wrapping button after a size or text change."""
        for b in self.findChildren(WrapButton):
            b.fit_height()

    # ── Asking ───────────────────────────────────────────────────────────────

    def _update_send(self):
        """The Ask button works only with a question typed and no answer in progress."""
        self.send_btn.setEnabled(bool(self.input.text().strip()) and self.worker is None)

    def _update_buttons(self):
        """Email and New conversation appear only once there is a conversation."""
        has = bool(self.messages)
        self.email_btn.setVisible(has)
        self.new_btn.setVisible(has)
        self.email_btn.setEnabled(self.worker is None)
        self._update_send()

    def ask_from_input(self):
        """Ask what is typed in the question box."""
        if self.send_btn.isEnabled():
            text = self.input.text().strip()
            self.input.clear()
            self.ask(text)

    def ask(self, question: str):
        """
        Show the question and an answer card, and start answering.

        If the engine is still loading, the question waits and is answered as
        soon as it is ready.
        """
        question = question.strip()[:MAX_QUESTION]
        if not question or self.worker is not None or self.pending:
            return
        self.welcome.hide()
        self._add_user_bubble(question)
        card = AnswerCard(self, self.lang)
        self.col.insertWidget(self.col.count() - 1, card)
        self.messages.append({"role": "user", "content": question})
        if self.rag is None:
            card.set_stage("starting")
            self.pending = (question, card)
        else:
            self._start_answer(question, card)
        self._update_buttons()
        self._scroll_to_bottom()

    def _start_answer(self, question: str, card: AnswerCard):
        """Run the question through the engine in the background."""
        card.set_stage("thinking")
        session = self.session
        self.worker = AnswerWorker(self.rag, question, card.lang)
        self.worker.writing.connect(lambda: session == self.session and card.set_stage("writing"))
        self.worker.chunk.connect(lambda piece: session == self.session and card.append(piece))
        self.worker.done.connect(lambda result: self._answered(session, card, result))
        self.worker.failed.connect(lambda msg: self._answer_failed(session, card, msg))
        self.worker.finished.connect(self._worker_finished)
        self._update_buttons()

        self.worker.start()

    def _answered(self, session: int, card: AnswerCard, result):
        """Show the finished answer (ignored if the conversation was cleared meanwhile)."""
        if session != self.session:
            return
        card.finish(result)
        self.messages.append({"role": "assistant", "content": card.text,
                              "sources": [d.get("url", "") for d in (result.source_details or [])][:3]})
        self.idle_s = 0
        QTimer.singleShot(0, self._refit)

    def _answer_failed(self, session: int, card: AnswerCard, msg: str):
        """Show the friendly error and log the details."""
        print(f"Answer error: {msg}", file=sys.stderr)
        if session == self.session:
            card.fail()
            self.messages.append({"role": "assistant", "content": card.text, "sources": []})

    def _worker_finished(self):
        """Allow the next question."""
        self.worker = None
        self._update_buttons()
        if not self.overlay.isVisible() and not self.dialogs:
            self.input.setFocus()

    def _add_user_bubble(self, text: str):
        """Show the visitor's question, right-aligned, in the accent color."""
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addStretch(1)
        bubble = QFrame()
        bubble.setObjectName("UserBubble")
        bl = QVBoxLayout(bubble)
        bl.setContentsMargins(20, 14, 20, 14)
        lbl = make_label(text, "UserText")
        lbl.setAccessibleName(f"{self.t('you')}: {text}")
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bl.addWidget(lbl)
        max_w = int(COLUMN_WIDTH * 0.8)
        lbl.ensurePolished()
        lbl.setMinimumWidth(min(lbl.fontMetrics().horizontalAdvance(text) + 4, max_w - 40))
        bubble.setMaximumWidth(max_w)
        lay.addWidget(bubble)
        self.col.insertWidget(self.col.count() - 1, row)

    def _scroll_to_bottom(self):
        """Show the newest message."""
        QTimer.singleShot(30, lambda: self.scroll.verticalScrollBar().setValue(
            self.scroll.verticalScrollBar().maximum()))

    def _follow_answer(self, _min: int, maximum: int):
        """Keep the growing answer in view, unless the visitor has scrolled up to read."""
        bar = self.scroll.verticalScrollBar()
        if self.worker is not None and maximum - bar.value() < 260:
            bar.setValue(maximum)

    def source_card(self, detail: dict, lang: str) -> WrapButton:
        """A card for one source page: its title, its site, and how to open it."""
        t = TEXT[lang]
        url, title = detail.get("url", ""), detail.get("title") or detail.get("url", "")
        host = urlparse(url).netloc
        action = t["scan_to_open"] if self.kiosk else t["open_in_browser"]
        card = WrapButton([(title, "SourceTitle"), (f"{host}  ·  {action}", "")], "SourceCard",
                          accessible=f"{title}. {action}")
        card.setToolTip(t["source_tip"] if self.kiosk else t["source_tip_open"])
        card.clicked.connect(lambda: self.open_link(url, title, lang))
        return card

    def open_link(self, url: str, title: str = "", lang: str = ""):
        """
        Open a link: in kiosk mode as a QR code for the visitor's phone (the kiosk
        itself never browses); otherwise in the web browser.
        """
        if not url.startswith("http"):
            return
        if self.kiosk:
            QrDialog(self, url, title or urlparse(url).netloc, lang or self.lang).open()
        else:
            QDesktopServices.openUrl(QUrl(url))

    # ── Email ────────────────────────────────────────────────────────────────

    def open_email(self):
        """Ask for an address and email the conversation."""
        if self.messages:
            EmailDialog(self, self.lang).open()

    def transcript(self, lang: str) -> str:
        """The conversation as plain text, for email."""
        t = TEXT[lang]
        lines = [t["transcript"].format(library=INSTITUTION.library_name),
                 f"{t['date']}: {datetime.now():%Y-%m-%d %H:%M}", ""]
        for m in self.messages:
            if m["role"] == "user":
                lines.append(f"{t['question']}: {m['content']}")
            else:
                lines.append(f"{t['answer']}: {m['content']}")
                if m.get("sources"):
                    lines.append(f"{t['transcript_sources']}:")
                    lines += [f"  - {u}" for u in m["sources"] if u]
                lines.append("")
        return "\n".join(lines)

    # ── Starting up ──────────────────────────────────────────────────────────

    def _engine_ready(self, rag):
        """The engine has loaded: answer any question that was waiting."""
        self.rag = rag
        if self.pending:
            question, card = self.pending
            self.pending = None
            self._start_answer(question, card)

    def _engine_failed(self, msg: str):
        """The engine couldn't load: tell staff what to check."""
        print(f"Startup error: {msg}", file=sys.stderr)
        d = Dialog(self, self.t("start_error_title"))
        d.box.addWidget(make_label(self.t("start_error"), "DialogText"))
        d.box.addWidget(make_label(msg[:400], "Url"))
        d.open()

    # ── Inactivity: privacy for the next person ──────────────────────────────

    def note_activity(self):
        """Called by ActivityWatcher on any key press, tap, click or scroll."""
        if not self.overlay.isVisible():
            self.idle_s = 0

    def _idle_tick(self):
        """
        Once a second: with a conversation on screen, warn after IDLE_WARNING_S
        and clear IDLE_COUNTDOWN_S later; with none, reset language and text size
        after IDLE_RESET_S. Never while an answer is being written.
        """
        if self.worker is not None or self.pending:
            self.idle_s = 0
            return
        self.idle_s += 1
        if self.messages:
            if self.idle_s >= IDLE_WARNING_S + IDLE_COUNTDOWN_S:
                self.reset_session()
            elif self.idle_s >= IDLE_WARNING_S:
                self._show_overlay(IDLE_WARNING_S + IDLE_COUNTDOWN_S - self.idle_s)
        elif self.idle_s >= IDLE_RESET_S and (self.lang != self.default_lang or self.scale_step):
            self.reset_session()

    def _show_overlay(self, seconds_left: int):
        """Show or update the "Are you still there?" countdown."""
        self.ov_count.setText(f"{seconds_left} {self.t('seconds')}")
        self.ov_count.setAccessibleName(f"{seconds_left} {self.t('seconds')}")
        if not self.overlay.isVisible():
            for d in list(self.dialogs):
                d.reject()
            self.overlay.setGeometry(self.centralWidget().rect())
            self._set_background_enabled(False)   # keep the keyboard inside the notice
            self.overlay.raise_()
            self.overlay.show()
            self.activateWindow()
            self.keep_btn.setFocus()
            QTimer.singleShot(0, self.keep_btn.setFocus)   # after any closing dialog returns focus

    def _set_background_enabled(self, enabled: bool):
        """Enable or disable everything behind the "Are you still there?" notice."""
        for w in (self.header_bar, self.scroll, self.composer_bar):
            w.setEnabled(enabled)

    def dismiss_overlay(self):
        """The visitor is still here: hide the notice and restart the clock."""
        self.overlay.hide()
        self._set_background_enabled(True)
        self.idle_s = 0
        self.input.setFocus()

    def reset_session(self, keep_preferences: bool = False):
        """
        Clear the conversation and return to the welcome screen.

        Args:
            keep_preferences: True when the visitor pressed New conversation
                (keep their language and text size); False when clearing for the
                next person (back to the default language and text size).
        """
        self.session += 1
        had_conversation = bool(self.messages)
        self.messages.clear()
        self.pending = None
        for d in list(self.dialogs):
            d.reject()
        while self.col.count() > 2:   # keep the welcome panel and the trailing stretch
            w = self.col.takeAt(1).widget()
            if w:
                w.deleteLater()
        self.overlay.hide()
        self._set_background_enabled(True)
        self.input.clear()
        self.idle_s = 0
        if not keep_preferences:
            self.lang = self.default_lang
            self.scale_step = 0
            self.apply_scale()
        self.retranslate()
        self.welcome.show()
        self.scroll.verticalScrollBar().setValue(0)
        if had_conversation:
            self.show_toast(self.t("cleared"))
        self.input.setFocus()

    def show_toast(self, text: str):
        """A short notice at the bottom of the window that fades after 2.5 s."""
        self.toast.setText(text)
        self.toast.adjustSize()
        page = self.centralWidget()
        self.toast.move((page.width() - self.toast.width()) // 2,
                        page.height() - self.toast.height() - 190)
        self.toast.raise_()
        self.toast.show()
        QTimer.singleShot(2500, self.toast.hide)

    # ── Window events ────────────────────────────────────────────────────────

    def resizeEvent(self, event):
        """Keep the overlay covering the window."""
        super().resizeEvent(event)
        if self.overlay.isVisible():
            self.overlay.setGeometry(self.centralWidget().rect())

    def closeEvent(self, event):
        """In kiosk mode the window can't be closed (except with the staff shortcut)."""
        if self.allow_quit:
            event.accept()
        else:
            event.ignore()

    def staff_quit(self):
        """Ctrl+Alt+Shift+Q: quit, even in kiosk mode."""
        self.allow_quit = True
        self.close()


def install_shortcuts(win: KioskWindow):
    """Keyboard shortcuts (flexibility for experienced users; all optional)."""
    def add(keys, handler):
        """Run handler when keys are pressed anywhere in the app."""
        sc = QShortcut(QKeySequence(keys), win)
        sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc.activated.connect(handler)
    add("Ctrl+N", lambda: win.messages and win.reset_session(keep_preferences=True))
    add("Ctrl+=", lambda: win.change_scale(+1))
    add("Ctrl++", lambda: win.change_scale(+1))
    add("Ctrl+-", lambda: win.change_scale(-1))
    add("Ctrl+L", win.input.setFocus)
    add("Esc", lambda: win.dismiss_overlay() if win.overlay.isVisible() else win.input.clear())
    add("Ctrl+Alt+Shift+Q", win.staff_quit)


def main():
    """Parse the options, then show the window."""
    parser = argparse.ArgumentParser(description="Library AI kiosk, desktop app")
    parser.add_argument("--kiosk", action="store_true",
                        help="full screen; links as QR codes only; can't be closed (Ctrl+Alt+Shift+Q quits)")
    parser.add_argument("--lang", default="en", choices=sorted(TEXT), help="language each visitor starts in")
    args = parser.parse_args()

    app = QApplication(sys.argv)
    app.setApplicationName(INSTITUTION.kiosk_title)
    icon = APP_DIR / "favicon.ico"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    win = KioskWindow(kiosk=args.kiosk, lang=args.lang)
    watcher = ActivityWatcher(win.note_activity)
    app.installEventFilter(watcher)
    install_shortcuts(win)
    if args.kiosk:
        win.showFullScreen()
    else:
        win.show()
    win.input.setFocus()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
