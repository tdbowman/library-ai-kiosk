#!/usr/bin/env python3
"""
Library-specific settings, read from institution.json.

Everything that names one particular library (its name, website addresses,
contact details, logo) is kept in institution.json so the code itself works
for any library. The kiosk, the answering engine, the website crawler, the
index builder and the admin dashboard all read it through this module:

    from institution import INSTITUTION
    INSTITUTION.library_name          # "Rebecca Crown Library"
    INSTITUTION.hours_url             # "https://dom.libcal.com/hours"
    INSTITUTION.no_info_answer["es"]  # Spanish "ask a librarian" reply

Set INSTITUTION_CONFIG (in .env or the environment) to use a file other than
institution.json next to this module. See docs/ADAPTING.md for each field.
"""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent
load_dotenv(APP_DIR / ".env")


@dataclass(frozen=True)
class Institution:
    """
    One library's settings (the fields of institution.json, with "website" flattened).

    Attributes:
        library_name: The library, e.g. "Rebecca Crown Library".
        institution_name: The university or organisation, e.g. "Dominican University".
        kiosk_title: Heading shown at the top of the kiosk.
        kiosk_intro: One or two sentences shown under the heading.
        logo: Image path relative to the app folder; skipped if the file is missing.
        home_url: Library website home page (where the site map starts).
        guides_host: Host of the research guides (Springshare LibGuides), e.g. "research.dom.edu".
        faq_host: Host of the FAQ site (LibAnswers); "" if the library has none.
        calendar_host: Host of the hours/events calendar (LibCal); "" if none.
        hours_url: Page with the opening hours, fetched every night.
        databases_url: A-Z list of research databases.
        database_count: How many databases to mention, e.g. "200+".
        example_source_url: A real page address the AI copies as its citation format.
        crawler_user_agent: How the crawler identifies itself to the library website.
        no_info_answer: Language code -> reply used when nothing relevant is found.
            Its language codes are the languages the kiosk offers.
        library_docs_dir: Folder of hand-written Markdown guides added to the index.
        kiosk_translations: Language code -> {"kiosk_title": ..., "kiosk_intro": ...,
            "help_line": ...}, the kiosk text in languages other than English.
        help_line: One short line on how to reach a person (desktop app footer).
        suggested_questions: Language code -> up to 6 example questions shown
            before the first question (desktop app). Pick ones the kiosk answers well.
        brand_color: Main color of the desktop app, as "#RRGGBB" (dark enough for
            white text on it); "" uses the default navy.
    """
    library_name: str
    institution_name: str
    kiosk_title: str
    kiosk_intro: str
    logo: str
    home_url: str
    guides_host: str
    faq_host: str
    calendar_host: str
    hours_url: str
    databases_url: str
    database_count: str
    example_source_url: str
    crawler_user_agent: str
    no_info_answer: Dict[str, str] = field(default_factory=dict)
    library_docs_dir: str = "library_docs"
    kiosk_translations: Dict[str, Dict[str, str]] = field(default_factory=dict)
    help_line: str = ""
    suggested_questions: Dict[str, list] = field(default_factory=dict)
    brand_color: str = ""

    @property
    def full_name(self) -> str:
        """"Rebecca Crown Library, Dominican University" (used in the AI's instructions)."""
        return f"{self.library_name}, {self.institution_name}"

    @property
    def languages(self) -> tuple:
        """Language codes the kiosk offers: "en", then the others in no_info_answer."""
        return ("en",) + tuple(k for k in self.no_info_answer if k != "en")

    def kiosk_text(self, name: str, lang: str = "en") -> str:
        """
        The kiosk title or introduction in a language.

        Args:
            name: "kiosk_title", "kiosk_intro" or "help_line".
            lang: Language code, e.g. "es".

        Returns:
            The translation from kiosk_translations, or the English text if
            there is none for that language.
        """
        return self.kiosk_translations.get(lang, {}).get(name) or getattr(self, name)

    @property
    def logo_path(self) -> str:
        """Absolute logo path, or "" when no logo is configured or the file is missing."""
        p = APP_DIR / self.logo if self.logo else None
        return str(p) if p and p.is_file() else ""


def load_institution(path: str = "") -> Institution:
    """
    Read and check an institution file.

    Args:
        path: File to read; default INSTITUTION_CONFIG from the environment, else
            institution.json in the app folder. Relative paths are taken from the app folder.

    Returns:
        The settings as an Institution.

    Raises:
        FileNotFoundError: The file does not exist.
        ValueError: A required field is missing, or an "en" no-information reply is missing.
    """
    p = Path(path or os.getenv("INSTITUTION_CONFIG", "") or "institution.json")
    if not p.is_absolute():
        p = APP_DIR / p
    raw = json.loads(p.read_text(encoding="utf-8"))
    flat = {k: v for k, v in raw.items() if not k.startswith("_") and k != "website"}
    flat.update(raw.get("website", {}))
    try:
        inst = Institution(**flat)
    except TypeError as e:   # missing or unknown field: name it plainly
        raise ValueError(f"{p.name}: {e}. See docs/ADAPTING.md for the fields.") from None
    if "en" not in inst.no_info_answer:
        raise ValueError(f'{p.name}: no_info_answer needs at least an "en" entry.')
    return inst


INSTITUTION = load_institution()
