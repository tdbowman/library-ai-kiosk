#!/usr/bin/env python3
"""
Library AI Kiosk — Streamlit Web Interface
==========================================
Browser-based, student-facing kiosk for a library. The library's name, logo and
introduction come from institution.json (Dominican University's Rebecca Crown
Library is the example).

Features:
  - Chat interface with styled user/assistant message bubbles
  - Hybrid RAG queries (semantic + BM25) powered by LlamaIndex + LanceDB
  - Answers stream onto the screen as they are generated
  - Collapsible "View Sources" panel showing AI-tagged keywords, topics, and services
  - Email transcript via Gmail SMTP
  - Auto-clear after 2 minutes of inactivity (kiosk hygiene)
  - English/Español switch: the page's text changes, and questions are
    answered in the chosen language (shown only when institution.json has a
    Spanish no_info_answer). ?lang=es in the address starts in Spanish.

Architecture:
  This module is a thin Streamlit front-end.  All AI logic lives in
  ``llamaindex_rag.py`` (shared with the desktop kiosk).  PostgreSQL logging
  is handled by ``db_utils.py``.

@author:     Tim Bowman / Claude
@date:       Feb 2026
@purpose:    Web kiosk interface for a library
"""
from llamaindex_rag import LlamaIndexRAGAdapter as ManagerAgent
from institution import INSTITUTION
import logging
import streamlit as st
import asyncio
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import os
from datetime import datetime, timedelta
import re

logging.basicConfig(level=logging.DEBUG)

# Email configuration
SMTP_SERVER = os.getenv('SMTP_SERVER', 'smtp.gmail.com')
SMTP_PORT = int(os.getenv('SMTP_PORT', '587'))
SMTP_USERNAME = os.getenv('SMTP_USERNAME')
SMTP_PASSWORD = os.getenv('SMTP_PASSWORD')
SENDER_EMAIL = os.getenv('SENDER_EMAIL')

# Auto-clear configuration
INACTIVITY_TIMEOUT = timedelta(minutes=2)

# Kiosk text in each language. The title and introduction come from
# institution.json (kiosk_title, kiosk_intro and kiosk_translations).
LANGUAGE_NAMES = {"en": "English", "es": "Español"}
UI_TEXT = {
    "en": {
        "language": "Language",
        "options": "Options & Info",
        "doc_count": "Documents in database: {n}",
        "email_heading": "Email Transcript",
        "email_label": "Enter your email address:",
        "email_button": "Send Chat Transcript",
        "email_missing": "Please enter an email address",
        "no_history": "No chat history to send",
        "email_sent": "Chat transcript sent successfully!",
        "email_failed": "Failed to send chat transcript",
        "email_error": "Error sending email: {e}",
        "cleared": "Chat history cleared due to inactivity",
        "question": "Your question:",
        "send": "Send",
        "clear": "Clear Chat History",
        "sources": "View Sources",
        "unknown": "Unknown",
        "keywords": "Keywords",
        "topics": "Topics",
        "services": "Services",
        "searching": "Searching knowledge base...",
        "init_error": "Error initializing RAG system: {e}",
        "subject": "Your Library Chat Transcript - {date}",
        "transcript": "{library} Chat Transcript",
        "date": "Date",
        "variations": "Query Variations Explored:",
        "consulted": "Sources Consulted:",
    },
    "es": {
        "language": "Idioma",
        "options": "Opciones e información",
        "doc_count": "Documentos en la base de datos: {n}",
        "email_heading": "Enviar la conversación por correo",
        "email_label": "Escribe tu correo electrónico:",
        "email_button": "Enviar la conversación",
        "email_missing": "Escribe un correo electrónico",
        "no_history": "No hay conversación para enviar",
        "email_sent": "¡Conversación enviada!",
        "email_failed": "No se pudo enviar la conversación",
        "email_error": "Error al enviar el correo: {e}",
        "cleared": "La conversación se borró por inactividad",
        "question": "Tu pregunta:",
        "send": "Enviar",
        "clear": "Borrar la conversación",
        "sources": "Ver fuentes",
        "unknown": "Desconocido",
        "keywords": "Palabras clave",
        "topics": "Temas",
        "services": "Servicios",
        "searching": "Buscando en la base de conocimientos...",
        "init_error": "Error al iniciar el sistema: {e}",
        "subject": "Tu conversación con la biblioteca - {date}",
        "transcript": "Conversación con la {library}",
        "date": "Fecha",
        "variations": "Variaciones de la pregunta:",
        "consulted": "Fuentes consultadas:",
    },
}


def default_language() -> str:
    """The language a new visitor starts in: ?lang=es in the address, else English.

    Returns:
        A code from INSTITUTION.languages that has kiosk text in UI_TEXT.
    """
    lang = st.query_params.get("lang", "en")
    return lang if lang in INSTITUTION.languages and lang in UI_TEXT else "en"


def current_language() -> str:
    """The language chosen on the switch (or the default before it is drawn)."""
    return st.session_state.get("lang", default_language())


def t(key: str, **values) -> str:
    """Kiosk text in the current language.

    Args:
        key: A key of UI_TEXT, e.g. "send".
        **values: Values for the text's {placeholders}.

    Returns:
        The text, falling back to English if the language lacks that key.
    """
    text = UI_TEXT.get(current_language(), {}).get(key, UI_TEXT["en"][key])
    return text.format(**values) if values else text

def check_inactivity():
    """Check whether the chat has been idle longer than INACTIVITY_TIMEOUT.

    On the first call in a session there is no timestamp yet, so one is set to
    now and the chat counts as active.

    Returns:
        True if more than INACTIVITY_TIMEOUT (2 minutes) has passed since the
        last recorded activity; False otherwise.
    """
    if 'last_activity' not in st.session_state:
        st.session_state.last_activity = datetime.now()
        return False
    
    time_since_last_activity = datetime.now() - st.session_state.last_activity
    return time_since_last_activity > INACTIVITY_TIMEOUT

def update_activity():
    """Update the last activity timestamp"""
    st.session_state.last_activity = datetime.now()

def clear_chat_history():
    """Clear all chat history and related session state.

    Resets the messages, query variations and sources, restarts the inactivity
    clock, asks for the language switch to go back to the default language (the
    next person may not want the last person's choice), then calls
    ``st.rerun()`` so the page redraws empty (code after the call does not run).
    """
    st.session_state.reset_language = True
    st.session_state.messages = []
    st.session_state.variations = []
    st.session_state.sources = []
    st.session_state.last_activity = datetime.now()
    st.rerun()

def send_email(recipient_email: str, chat_transcript: str) -> bool:
    """Send the chat transcript to the student via Gmail SMTP.

    Args:
        recipient_email: Destination email address entered by the student.
        chat_transcript: Plain-text transcript string (from format_chat_transcript).

    Returns:
        True if the message was delivered; False on any SMTP error.
    """
    try:
        # Create message
        msg = MIMEMultipart()
        msg['From'] = SENDER_EMAIL
        msg['To'] = recipient_email
        msg['Subject'] = t("subject", date=datetime.now().strftime('%Y-%m-%d %H:%M'))
        
        # Add body
        msg.attach(MIMEText(chat_transcript, 'plain'))
        
        # Send email
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
            server.starttls()
            server.login(SMTP_USERNAME, SMTP_PASSWORD)
            server.send_message(msg)
        
        return True
    except Exception as e:
        st.error(t("email_error", e=str(e)))
        return False

def format_chat_transcript(messages: list, variations: list, sources: list) -> str:
    """Format the session's chat history into a plain-text email transcript.

    Args:
        messages:   List of ``{"role": ..., "content": ...}`` dicts from session state.
        variations: Parallel list of query-variation lists (one per exchange).
        sources:    Parallel list of source-string lists (one per exchange).

    Returns:
        A human-readable multi-line string suitable for the email body.
    """
    transcript = t("transcript", library=INSTITUTION.library_name) + "\n"
    transcript += f"{t('date')}: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n"
    
    for i, (msg, vars, src) in enumerate(zip(messages, variations, sources), 1):
        transcript += f"Q{i}: {msg['content']}\n"
        
        if vars:
            transcript += f"\n{t('variations')}\n"
            for j, var in enumerate(vars, 1):
                transcript += f"{j}. {var}\n"
        
        if src:
            transcript += f"\n{t('consulted')}\n"
            for source in src:
                transcript += f"- {source}\n"
        
        transcript += "\n"
    
    return transcript

# Set Streamlit page config
st.set_page_config(
    page_title=INSTITUTION.kiosk_title,
    # Browser-tab icon: the library's favicon.ico if present (not in the repository), else a book
    page_icon="./favicon.ico" if os.path.exists("favicon.ico") else "📚",
    layout="wide"
)

# Hide Streamlit default formatting
hide_default_format = """
   <style>
   #MainMenu {display: none;}
   footer {display: none;}
   .stAppToolbar {display: none;}
   .stAppHeader {display: none;}
   .stMainBlockContainer {padding-top: 0rem;}
   .st-bx {background-color: lightgoldenrodyellow;}
   div[data-testid="stHorizontalBlock"] > div:nth-child(1) {
       display: flex;
       flex-direction: column;
       justify-content: center;
       align-items: center;
       align-self: center;
   }
   </style>
   """
st.markdown(hide_default_format, unsafe_allow_html=True)

# Configure logging
logger = logging.getLogger('StreamlitApp')

# Initialize RAG system
@st.cache_resource
def init_rag():
    """Initialize RAG system as a cached resource.

    ``@st.cache_resource`` means the adapter (and its index) is built once per
    server process and shared by every browser session.

    Returns:
        A ``(rag, points_count)`` tuple: the LlamaIndexRAGAdapter and the number
        of documents in the index. On failure an error is shown on the page and
        ``(None, 0)`` is returned.
    """
    try:
        rag = ManagerAgent()

        # Get collection info for status
        points_count = rag.get_document_count()
        return rag, points_count

    except Exception as e:
        st.error(t("init_error", e=str(e)))
        return None, 0

async def main():
    """Main Streamlit application loop.

    Renders the full kiosk UI — header, query form, chat history, and source
    panels — and handles form submission by calling the RAG query engine.
    Streamlit re-runs this function on every user interaction.
    """
 
    # Library logo from institution.json ("" = none configured or file missing)
    LOGO_URL_SMALL = INSTITUTION.logo_path
 
    # Initialize system
    rag, points_count = init_rag()
    if not rag:
        st.stop()

    # Language: start in the default, and go back to it when the chat is
    # cleared (the switch's state must be set before the switch is drawn)
    if st.session_state.pop("reset_language", False) or "lang" not in st.session_state:
        st.session_state.lang = default_language()

    # Top row with system info and actions
    with st.expander(t("options"), expanded=False):
        col1, col2, col3 = st.columns([1, 2, 1])
        with col1:
            st.info(t("doc_count", n=points_count))
            # (Clear Chat History moved next to the Send button, Nov 2026)
        
        with col2:
            st.write(t("email_heading"))
            email = st.text_input(t("email_label"), key="email_input_top")
            if st.button(t("email_button")):
                if not email:
                    st.error(t("email_missing"))
                elif not st.session_state.messages:
                    st.error(t("no_history"))
                else:
                    transcript = format_chat_transcript(
                        st.session_state.messages,
                        st.session_state.variations,
                        st.session_state.sources
                    )
                    if send_email(email, transcript):
                        st.success(t("email_sent"))
                    else:
                        st.error(t("email_failed"))
        
        with col3:
            if LOGO_URL_SMALL:
                st.image(LOGO_URL_SMALL, width=100)

    # Initialize session state first
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "variations" not in st.session_state:
        st.session_state.variations = []
    if "sources" not in st.session_state:
        st.session_state.sources = []
    if "last_activity" not in st.session_state:
        st.session_state.last_activity = datetime.now()

    # Check for inactivity and clear if needed
    if check_inactivity() and st.session_state.messages:
        st.info(t("cleared"))
        clear_chat_history()

    # Main content area: logo, title, and the language switch on the right
    languages = [l for l in INSTITUTION.languages if l in UI_TEXT]
    widths = ([1] if LOGO_URL_SMALL else []) + [5] + ([1.4] if len(languages) > 1 else [])
    cols = st.columns(widths, vertical_alignment="center")
    if LOGO_URL_SMALL:
        with cols[0]:
            st.image(LOGO_URL_SMALL, width="stretch")
    if len(languages) > 1:
        with cols[-1]:
            st.segmented_control(
                t("language"), languages, key="lang",
                format_func=lambda code: LANGUAGE_NAMES.get(code, code),
                label_visibility="collapsed",
            )
            if st.session_state.lang is None:   # tapping the chosen language again un-selects it
                st.session_state.reset_language = True
                st.rerun()
    lang = current_language()
    with cols[1 if LOGO_URL_SMALL else 0]:
        st.title(INSTITUTION.kiosk_text("kiosk_title", lang))

    st.markdown(INSTITUTION.kiosk_text("kiosk_intro", lang))

    # Use a form for the chat input at the top. Clear Chat History sits next to
    # Send so the next person at the kiosk can start fresh with one tap (inside a
    # form only form_submit_button controls work, hence two submit buttons).
    with st.form(key='chat_form', clear_on_submit=True):
        prompt = st.text_input(t("question"), key="input_text")
        send_col, clear_col, _ = st.columns([1, 2, 7], gap="small")
        with send_col:
            submit_button = st.form_submit_button(label=t("send"), width="stretch")
        with clear_col:
            clear_button = st.form_submit_button(label=t("clear"), width="stretch")

    if clear_button:
        clear_chat_history()   # resets the conversation and reruns the page

    # Display chat history
    for msg_data in st.session_state.messages:
        with st.chat_message(msg_data["role"]):
            st.markdown(msg_data["content"])
            if msg_data["role"] == "assistant" and msg_data.get("sources"):
                with st.expander(t("sources")):
                    details = msg_data.get("source_details") or []
                    if details:
                        for d in details:
                            title = d.get("title", t("unknown"))
                            url = d.get("url", "")
                            keywords = d.get("keywords", "")
                            topics = d.get("topics", "")
                            services = d.get("services", "")
                            if url:
                                st.markdown(f"**[{title}]({url})**")
                            else:
                                st.markdown(f"**{title}**")
                            if keywords:
                                st.caption(f"{t('keywords')}: {keywords}")
                            if topics:
                                st.caption(f"{t('topics')}: {topics}")
                            if services:
                                st.caption(f"{t('services')}: {services}")
                            st.divider()
                    else:
                        # Fallback for messages without detail data
                        for source in msg_data["sources"]:
                            st.markdown(f"- {source}")

    # Handle form submission
    if submit_button and prompt:
        # Update activity timestamp
        update_activity()
        
        # Add user message to chat history and show it right away
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        # Get AI response, showing the answer as it is written
        with st.chat_message("assistant"):
            logging.debug("About to generate answer")
            answer = rag.stream_query(prompt, lang=lang)
            # Spinner covers retrieval and the model reading the context,
            # i.e. until the first words of the answer are ready
            with st.spinner(t("searching")):
                answer.start()
            streamed_text = st.write_stream(answer)
            logging.debug("Answer generation completed")

        result = answer.result

        # Clean and prepare AI response
        clean_answer = streamed_text if isinstance(streamed_text, str) else result.answer
        if "Answer:" in clean_answer:
            clean_answer = clean_answer.split("Answer:", 1)[1].strip()

        if "not provided" in clean_answer.lower() or "not found" in clean_answer.lower():
            clean_answer = re.sub(r'\[Source:.*?\]', '', clean_answer).strip()

        # Add AI response to chat history
        st.session_state.messages.append({
            "role": "assistant",
            "content": clean_answer,
            "sources": result.sources,
            "source_details": result.source_details,
        })

        # Rerun so the finished answer is redrawn with its "View Sources" panel
        st.rerun()

if __name__ == "__main__":
    asyncio.run(main())