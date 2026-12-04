#!/usr/bin/env python3
"""
Library AI Kiosk - Desktop Application
======================================
Native Python/PyQt6 desktop version of the library kiosk, for a dedicated
computer that should show the kiosk as an app window instead of a web page.

Replicates all Streamlit kiosk functionality:
  - Chat interface with styled message bubbles
  - Hybrid RAG queries via LlamaIndex (shared with web kiosk)
  - Collapsible source panels with AI-tagged keywords/topics
  - Email transcript via Gmail SMTP
  - 2-minute inactivity auto-clear

The app imports llamaindex_rag.py and db_utils.py from the folder above this
one (the repository root), so it uses the same search index, settings (.env),
library details (institution.json) and analytics database as the web kiosk.

Run it from the repository root's virtual environment:
    pip install -r desktop/requirements.txt
    python desktop/main.py

@author:  Tim Bowman / Claude
@date:    Feb 2026
@purpose: Standalone desktop kiosk for a library
"""

import sys
import os
import asyncio
import smtplib
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from pathlib import Path
import re
from html import escape

# ── Resolve the main app folder ───────────────────────────────────────────────
# The repository root (the folder above desktop/). We change the working
# directory to it so that relative paths in llamaindex_rag.py (the index, .env,
# institution.json) resolve exactly as they do for the web kiosk.
PARENT_DIR = Path(__file__).resolve().parent.parent
if not (PARENT_DIR / "llamaindex_rag.py").exists():
    print(f"ERROR: Could not find llamaindex_rag.py in {PARENT_DIR}")
    sys.exit(1)

sys.path.insert(0, str(PARENT_DIR))
os.chdir(PARENT_DIR)

# Load .env before importing llamaindex_rag (so its own load_dotenv() is a no-op)
from dotenv import load_dotenv
load_dotenv(PARENT_DIR / ".env")

# Qt must be imported after dotenv so env vars are set
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLineEdit, QPushButton, QScrollArea, QLabel, QFrame, QDialog,
    QDialogButtonBox, QFormLayout, QMessageBox, QSizePolicy,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt6.QtGui import QPixmap, QFont, QIcon

# Now import the shared RAG adapter
from llamaindex_rag import LlamaIndexRAGAdapter  # noqa: E402  (after sys.path manipulation)
from institution import INSTITUTION              # noqa: E402  library name, logo, ...

# ── Configuration ─────────────────────────────────────────────────────────────
SMTP_SERVER        = os.getenv("SMTP_SERVER",  "smtp.gmail.com")
SMTP_PORT          = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME      = os.getenv("SMTP_USERNAME")
SMTP_PASSWORD      = os.getenv("SMTP_PASSWORD")
SENDER_EMAIL       = os.getenv("SENDER_EMAIL")

LOGO_SMALL         = INSTITUTION.logo_path    # "" if no logo is configured
FAVICON            = str(PARENT_DIR / "favicon.ico")
INACTIVITY_SECONDS = 120   # auto-clear after 2 minutes of inactivity


# ── Background Workers ────────────────────────────────────────────────────────

class InitWorker(QThread):
    """Initialise the RAG system without blocking the UI thread."""
    done  = pyqtSignal(object, int)   # (rag_instance, doc_count)
    error = pyqtSignal(str)

    def run(self):
        """Construct the RAG adapter and emit the instance and document count when ready."""
        try:
            rag   = LlamaIndexRAGAdapter()
            count = rag.get_document_count()
            self.done.emit(rag, count)
        except Exception as exc:
            self.error.emit(str(exc))


class RAGWorker(QThread):
    """Execute a RAG query in a background thread."""
    result_ready   = pyqtSignal(object)   # FinalResult
    error_occurred = pyqtSignal(str)

    def __init__(self, rag: LlamaIndexRAGAdapter, query: str):
        """
        Store the query to run; call start() to run it in the background.

        Args:
            rag: Initialised RAG adapter to execute the query against.
            query: The student's question string.
        """
        super().__init__()
        self.rag   = rag
        self.query = query

    def run(self):
        """Execute the RAG query and emit the FinalResult or an error string."""
        try:
            # process_query is async but internally uses sync query_engine.query()
            result = asyncio.run(self.rag.process_query(self.query))
            self.result_ready.emit(result)
        except Exception as exc:
            self.error_occurred.emit(str(exc))


# ── UI Components ─────────────────────────────────────────────────────────────

class SourcesPanel(QWidget):
    """Collapsible panel listing source documents for an assistant response."""

    def __init__(self, source_details: list, sources: list, parent=None):
        """
        Build the panel: a "View Sources" toggle button above a hidden list of sources.

        Args:
            source_details: Rich dicts with title/url/keywords/topics/services (preferred).
            sources: Fallback plain-text source strings used when source_details is empty.
            parent: Parent Qt widget.
        """
        super().__init__(parent)
        self._expanded = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        # Toggle button
        self.toggle_btn = QPushButton("▶  View Sources")
        self.toggle_btn.setFlat(True)
        self.toggle_btn.setStyleSheet(
            "color: #0d6efd; font-size: 13px; text-align: left; padding: 0;"
        )
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(self._toggle)
        layout.addWidget(self.toggle_btn)

        # Sources body (hidden by default)
        self.body = QWidget()
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(14, 4, 0, 4)
        body_layout.setSpacing(6)

        if source_details:
            for d in source_details:
                title    = d.get("title",    "Unknown")
                url      = d.get("url",      "")
                keywords = d.get("keywords", "")
                topics   = d.get("topics",   "")
                services = d.get("services", "")

                # Clickable title link or bold plain text
                # Titles come from web pages: escape them, as this label renders HTML
                title_lbl = QLabel(
                    f'<a href="{escape(url, quote=True)}" style="font-size:14px;">{escape(title)}</a>'
                    if url else f"<b style='font-size:14px;'>{escape(title)}</b>"
                )
                title_lbl.setTextFormat(Qt.TextFormat.RichText)
                title_lbl.setOpenExternalLinks(True)
                title_lbl.setWordWrap(True)
                body_layout.addWidget(title_lbl)

                for prefix, value in [
                    ("Keywords", keywords),
                    ("Topics",   topics),
                    ("Services", services),
                ]:
                    if value:
                        meta = QLabel(
                            f"<span style='color:#777; font-size:13px;'>{prefix}: {escape(str(value))}</span>"
                        )
                        meta.setTextFormat(Qt.TextFormat.RichText)
                        meta.setWordWrap(True)
                        body_layout.addWidget(meta)

                sep = QFrame()
                sep.setFrameShape(QFrame.Shape.HLine)
                sep.setStyleSheet("color: #ddd; margin: 2px 0;")
                body_layout.addWidget(sep)

        elif sources:
            for src in sources:
                lbl = QLabel(f"• {src}")
                lbl.setWordWrap(True)
                body_layout.addWidget(lbl)

        self.body.setVisible(False)
        layout.addWidget(self.body)

    def _toggle(self):
        """Toggle the visibility of the sources body and update the button label."""
        self._expanded = not self._expanded
        self.body.setVisible(self._expanded)
        self.toggle_btn.setText(
            "▼  Hide Sources" if self._expanded else "▶  View Sources"
        )
        # Qt's layout engine automatically recalculates sizes when visibility
        # changes inside a QVBoxLayout — no manual adjustSize() calls needed.


class MessageBubble(QFrame):
    """Styled bubble for a single chat message (user or assistant)."""

    def __init__(self, text: str, role: str,
                 source_details: list = None, sources: list = None,
                 parent=None):
        """
        Build the bubble: role label, message text, and (for answers) a sources panel.

        Args:
            text: Message text to display.
            role: ``'user'`` or ``'assistant'`` — controls bubble colour and alignment.
            source_details: Rich source dicts passed to SourcesPanel (assistant only).
            sources: Fallback plain source strings (assistant only).
            parent: Parent Qt widget.
        """
        super().__init__(parent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        # Role label ("You:" / "Assistant:")
        role_lbl = QLabel("You:" if role == "user" else "Assistant:")
        f = QFont()
        f.setBold(True)
        f.setPointSize(11)
        role_lbl.setFont(f)
        layout.addWidget(role_lbl)

        # Message text
        msg_lbl = QLabel(text)
        msg_lbl.setWordWrap(True)
        msg_lbl.setTextFormat(Qt.TextFormat.PlainText)
        msg_lbl.setFont(QFont("Arial", 15))
        msg_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        layout.addWidget(msg_lbl)

        # Sources (assistant only)
        if role == "assistant" and (source_details or sources):
            layout.addWidget(
                SourcesPanel(source_details or [], sources or [])
            )

        # Bubble colours
        if role == "user":
            self.setStyleSheet(
                "QFrame { background:#DCF8C6; border-radius:10px;"
                " border:none; }"
            )
        else:
            self.setStyleSheet(
                "QFrame { background:#F1F0F0; border-radius:10px;"
                " border:none; }"
            )

        # Expanding so the bubble fills available width; Minimum so height
        # is only as tall as the content needs.
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)


class EmailDialog(QDialog):
    """Minimal dialog to collect a recipient email address."""

    def __init__(self, parent=None):
        """
        Build the dialog layout with a single email input field and OK/Cancel buttons.

        Args:
            parent: Window the dialog belongs to (centred over it), or None.
        """
        super().__init__(parent)
        self.setWindowTitle("Email Transcript")
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        form   = QFormLayout()
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("your@email.com")
        form.addRow("Email address:", self.email_edit)
        layout.addLayout(form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    @property
    def email(self) -> str:
        """The address typed into the dialog, without surrounding spaces."""
        return self.email_edit.text().strip()


# ── Main Window ───────────────────────────────────────────────────────────────

class LibraryDesktopApp(QMainWindow):
    """Main application window for the desktop library kiosk."""

    def __init__(self):
        """Create the main window, build the UI, start the inactivity timer, and kick off RAG initialisation."""
        super().__init__()
        self.setWindowTitle(INSTITUTION.kiosk_title)
        self.setMinimumSize(900, 680)
        self.resize(1100, 820)

        self.rag: LlamaIndexRAGAdapter | None = None
        self.messages: list[dict]             = []
        self.last_activity                    = datetime.now()
        self._init_worker: InitWorker | None  = None
        self._rag_worker:  RAGWorker  | None  = None

        self._build_ui()
        self._setup_inactivity_timer()
        self._start_rag_init()

    # ── UI construction ──────────────────────────────────────────────────────

    def _build_ui(self):
        """Assemble the full window layout: header → input bar → status bar → scrollable chat area."""
        root = QWidget()
        self.setCentralWidget(root)
        vbox = QVBoxLayout(root)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)

        vbox.addWidget(self._make_header())
        vbox.addWidget(self._make_input_bar())   # query bar always visible at top
        vbox.addWidget(self._make_status_bar())  # amber loading strip (hidden when idle)
        vbox.addWidget(self._make_chat_area(), stretch=1)  # history grows below

    def _make_header(self) -> QWidget:
        """
        Build the dark-blue header bar with logo, title, and document count label.

        The logo is shown only if one is configured; the count label is kept as
        self.doc_count_lbl and reads "Loading…" until the RAG system is ready.

        Returns:
            The header widget.
        """
        w = QWidget()
        w.setStyleSheet("background-color: #1a1a2e;")
        hbox = QHBoxLayout(w)
        hbox.setContentsMargins(16, 10, 16, 10)

        if LOGO_SMALL:
            logo_lbl = QLabel()
            px = QPixmap(LOGO_SMALL).scaled(
                50, 50,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            logo_lbl.setPixmap(px)
            hbox.addWidget(logo_lbl)

        title = QLabel(INSTITUTION.kiosk_title)
        f = QFont()
        f.setPointSize(18)
        f.setBold(True)
        title.setFont(f)
        title.setStyleSheet("color: white; margin-left: 10px;")
        hbox.addWidget(title)
        hbox.addStretch()

        self.doc_count_lbl = QLabel("Loading…")
        self.doc_count_lbl.setStyleSheet("color: #aaa; font-size: 11px;")
        hbox.addWidget(self.doc_count_lbl)
        return w

    def _make_chat_area(self) -> QScrollArea:
        """
        Build the scrollable chat history area where message bubbles are appended.

        Sets self.scroll, self.chat_widget and self.chat_layout; the layout ends
        with a stretch so bubbles stack from the top.

        Returns:
            The scroll area (also kept as self.scroll).
        """
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: none; background: white; }")

        self.chat_widget = QWidget()
        self.chat_widget.setStyleSheet("background: white;")
        self.chat_layout = QVBoxLayout(self.chat_widget)
        self.chat_layout.setContentsMargins(24, 20, 24, 20)
        self.chat_layout.setSpacing(14)
        self.chat_layout.addStretch()   # stretch at end keeps bubbles at top

        self.scroll.setWidget(self.chat_widget)
        return self.scroll

    def _make_status_bar(self) -> QLabel:
        """
        Build the amber status strip shown during loading/searching (hidden when idle).

        Returns:
            The status label (also kept as self.status_lbl), initially hidden.
        """
        self.status_lbl = QLabel("")
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_lbl.setStyleSheet(
            "color:#555; font-size:11px; padding:4px;"
            " background:#fffde7; border-bottom:1px solid #ffc107;"
        )
        self.status_lbl.setVisible(False)
        return self.status_lbl

    def _make_input_bar(self) -> QWidget:
        """
        Build the input bar with the query field and Send / Clear / Email Transcript buttons.

        Pressing Enter in the field also sends. The field and Send button are
        kept as self.input_field and self.send_btn so they can be disabled while
        a query runs.

        Returns:
            The input bar widget.
        """
        bar = QWidget()
        bar.setStyleSheet("background:#f8f9fa; border-bottom:1px solid #ddd;")
        hbox = QHBoxLayout(bar)
        hbox.setContentsMargins(16, 10, 16, 10)
        hbox.setSpacing(8)

        self.input_field = QLineEdit()
        self.input_field.setPlaceholderText("Ask a question about the library…")
        self.input_field.setMinimumHeight(42)
        self.input_field.setStyleSheet("""
            QLineEdit {
                border: 1px solid #ccc; border-radius: 21px;
                padding: 6px 18px; font-size: 13px; background: white;
            }
            QLineEdit:focus { border-color: #0d6efd; }
        """)
        self.input_field.returnPressed.connect(self._send_message)
        hbox.addWidget(self.input_field, stretch=1)

        button_specs = [
            ("Send",             "#0d6efd", "#0a58ca", self._send_message),
            ("Clear",            "#6c757d", "#5a6268", self._clear_chat),
            ("Email Transcript", "#198754", "#146c43", self._email_transcript),
        ]
        for label, bg, hover, slot in button_specs:
            btn = QPushButton(label)
            btn.setMinimumHeight(42)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background:{bg}; color:white; border:none;
                    border-radius:21px; font-size:13px; padding:6px 18px;
                }}
                QPushButton:hover {{ background:{hover}; }}
                QPushButton:disabled {{ background:#b0bec5; }}
            """)
            btn.clicked.connect(slot)
            hbox.addWidget(btn)
            if label == "Send":
                self.send_btn = btn

        return bar

    # ── Inactivity timer ─────────────────────────────────────────────────────

    def _setup_inactivity_timer(self):
        """Start a 30-second polling timer that clears the chat after INACTIVITY_SECONDS of silence."""
        self._timer = QTimer()
        self._timer.setInterval(30_000)          # check every 30 s
        self._timer.timeout.connect(self._check_inactivity)
        self._timer.start()

    def _check_inactivity(self):
        """
        Clear the chat if last activity exceeds INACTIVITY_SECONDS.

        Connected to the inactivity QTimer's timeout signal (every 30 s). The
        chat is cleared 2 seconds after a "Clearing chat" notice is shown.
        """
        if self.messages:
            elapsed = (datetime.now() - self.last_activity).total_seconds()
            if elapsed >= INACTIVITY_SECONDS:
                self._show_status("Clearing chat due to inactivity…")
                QTimer.singleShot(2_000, self._clear_chat)

    # ── RAG initialisation ───────────────────────────────────────────────────

    def _start_rag_init(self):
        """Disable the UI and start InitWorker to load the RAG system in the background."""
        self._show_status(
            "Initialising AI system — this may take 20-30 seconds on first launch…"
        )
        self.send_btn.setEnabled(False)
        self.input_field.setEnabled(False)

        self._init_worker = InitWorker()
        self._init_worker.done.connect(self._on_rag_ready)
        self._init_worker.error.connect(self._on_rag_error)
        self._init_worker.start()

    def _on_rag_ready(self, rag: LlamaIndexRAGAdapter, count: int):
        """
        Store the RAG adapter and re-enable the UI once loading succeeds.

        Connected to InitWorker.done.

        Args:
            rag: The ready-to-use RAG adapter.
            count: Number of documents in the index, shown in the header.
        """
        self.rag = rag
        self.doc_count_lbl.setText(f"📚 {count:,} documents")
        self._hide_status()
        self.send_btn.setEnabled(True)
        self.input_field.setEnabled(True)
        self.input_field.setFocus()

    def _on_rag_error(self, msg: str):
        """
        Show a critical error dialog when the RAG system fails to load.

        Connected to InitWorker.error. The input stays disabled.

        Args:
            msg: The error message from the failed initialisation.
        """
        self.doc_count_lbl.setText("⚠ Error")
        self._show_status(f"Initialisation error — see console for details")
        QMessageBox.critical(
            self, "Initialisation Error",
            f"Failed to start the AI system:\n\n{msg}\n\n"
            "Make sure Ollama is running and the LanceDB storage exists."
        )

    # ── Messaging ────────────────────────────────────────────────────────────

    def _send_message(self):
        """
        Read the input field, add a user bubble, and launch a RAGWorker query.

        Connected to the Send button's clicked signal and the input field's
        returnPressed. Does nothing if the field is empty or the RAG system
        isn't ready yet.
        """
        query = self.input_field.text().strip()
        if not query or not self.rag:
            return

        self.input_field.clear()
        self.last_activity = datetime.now()

        self.messages.append({"role": "user", "content": query})
        self._add_bubble(query, "user")

        self.send_btn.setEnabled(False)
        self.input_field.setEnabled(False)
        self._show_status("Searching knowledge base…")

        self._rag_worker = RAGWorker(self.rag, query)
        self._rag_worker.result_ready.connect(self._on_result)
        self._rag_worker.error_occurred.connect(self._on_query_error)
        self._rag_worker.start()

    def _on_result(self, result):
        """
        Clean the answer, add an assistant bubble, and re-enable the input.

        Connected to RAGWorker.result_ready. Text before "Answer:" and any
        "[Source: ...]" tags are removed, as in the Streamlit kiosk.

        Args:
            result: The FinalResult from the RAG adapter (answer, sources,
                source_details).
        """
        # Mirror Streamlit's answer-cleaning logic
        answer = result.answer
        if "Answer:" in answer:
            answer = answer.split("Answer:", 1)[1].strip()
        answer = re.sub(r"\[Source:.*?\]", "", answer).strip()

        self.messages.append({
            "role":           "assistant",
            "content":        answer,
            "sources":        result.sources,
            "source_details": result.source_details,
        })
        self._add_bubble(
            answer, "assistant",
            source_details=result.source_details,
            sources=result.sources,
        )
        self._restore_input()
        self.last_activity = datetime.now()

    def _on_query_error(self, msg: str):
        """Called when RAGWorker fails; add an error bubble and restore the input."""
        self._add_bubble(f"Sorry, an error occurred: {msg}", "assistant")
        self._restore_input()

    def _restore_input(self):
        """Hide the status bar and re-enable the input field and Send button."""
        self._hide_status()
        self.send_btn.setEnabled(True)
        self.input_field.setEnabled(True)
        self.input_field.setFocus()

    def _add_bubble(self, text: str, role: str,
                    source_details: list = None, sources: list = None):
        """
        Create a MessageBubble and insert it into the chat layout.

        The bubble is indented 80px on the opposite side (user bubbles sit
        right, assistant bubbles left), and the chat scrolls to the bottom.

        Args:
            text: Message text to display.
            role: "user" or "assistant".
            source_details: Rich source dicts for the sources panel (assistant only).
            sources: Plain source strings, used if source_details is empty.
        """
        bubble = MessageBubble(
            text, role,
            source_details=source_details,
            sources=sources,
        )
        row = QWidget()
        hbox = QHBoxLayout(row)
        hbox.setContentsMargins(0, 0, 0, 0)

        # 80px indent on the opposite side keeps alignment clear without
        # stealing width via an expanding stretch.
        if role == "user":
            hbox.addSpacing(80)
            hbox.addWidget(bubble, stretch=1)
        else:
            hbox.addWidget(bubble, stretch=1)
            hbox.addSpacing(80)

        # Insert before the trailing stretch spacer
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, row)
        QTimer.singleShot(60, self._scroll_bottom)

    def _scroll_bottom(self):
        """Scroll the chat area to the bottom so the newest message is visible."""
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    # ── Chat management ──────────────────────────────────────────────────────

    def _clear_chat(self):
        """
        Remove all message bubbles from the chat layout and reset the message list.

        Connected to the Clear button's clicked signal; also called by the
        inactivity timer (_check_inactivity).
        """
        self.messages.clear()
        # Remove all row widgets (everything except the trailing stretch)
        while self.chat_layout.count() > 1:
            item = self.chat_layout.takeAt(0)
            if (w := item.widget()):
                w.deleteLater()
        self._hide_status()
        self.last_activity = datetime.now()

    # ── Email ────────────────────────────────────────────────────────────────

    def _email_transcript(self):
        """
        Open the email dialog and send the current chat transcript if confirmed.

        Connected to the Email Transcript button's clicked signal. Shows a
        message box saying whether the email was sent.
        """
        if not self.messages:
            QMessageBox.information(
                self, "No Transcript",
                "There is no chat history to send."
            )
            return

        dlg = EmailDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.email:
            return

        transcript = self._build_transcript()
        if self._send_email(dlg.email, transcript):
            QMessageBox.information(
                self, "Sent", f"Transcript sent to {dlg.email}"
            )
        else:
            QMessageBox.critical(
                self, "Send Failed",
                "Could not send the email. Check SMTP settings in .env"
            )

    def _build_transcript(self) -> str:
        """
        Format the message list as a plain-text Q&A transcript with source citations.

        Returns:
            The transcript: a title and date line, then numbered "Q1:" / "A1:"
            lines, each answer followed by its sources as "   - " lines.
        """
        lines = [
            f"{INSTITUTION.library_name} Chat Transcript",
            f"Date: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
            "",
        ]
        q = 0
        for m in self.messages:
            if m["role"] == "user":
                q += 1
                lines.append(f"Q{q}: {m['content']}")
            else:
                lines.append(f"A{q}: {m['content']}")
                for src in m.get("sources", []):
                    lines.append(f"   - {src}")
                lines.append("")
        return "\n".join(lines)

    def _send_email(self, recipient: str, body: str) -> bool:
        """
        Send body as a plain-text email to recipient via Gmail SMTP.

        Uses the SMTP_* and SENDER_EMAIL settings from .env.

        Args:
            recipient: Email address typed into the dialog.
            body: The transcript text.

        Returns:
            True if the email was sent successfully, False on any error.
        """
        try:
            msg = MIMEMultipart()
            msg["From"]    = SENDER_EMAIL
            msg["To"]      = recipient
            msg["Subject"] = (
                f"Your Library Chat Transcript — "
                f"{datetime.now().strftime('%Y-%m-%d %H:%M')}"
            )
            msg.attach(MIMEText(body, "plain"))
            with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as srv:
                srv.starttls()
                srv.login(SMTP_USERNAME, SMTP_PASSWORD)
                srv.send_message(msg)
            return True
        except Exception as exc:
            print(f"Email error: {exc}")
            return False

    # ── Status helpers ───────────────────────────────────────────────────────

    def _show_status(self, text: str):
        """Display text in the amber status bar and make it visible."""
        self.status_lbl.setText(text)
        self.status_lbl.setVisible(True)

    def _hide_status(self):
        """Hide the amber status bar."""
        self.status_lbl.setVisible(False)


# ── Entry Point ───────────────────────────────────────────────────────────────

def main():
    """Create the QApplication and launch the main window."""
    app = QApplication(sys.argv)
    app.setApplicationName(INSTITUTION.kiosk_title)

    if Path(FAVICON).exists():
        app.setWindowIcon(QIcon(FAVICON))

    window = LibraryDesktopApp()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
