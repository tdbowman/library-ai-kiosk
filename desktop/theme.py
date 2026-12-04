"""
Colors, sizes and the Qt style sheet for the desktop kiosk.

Every color pair used for text or controls is listed in CONTRAST_PAIRS, and
ux_audit.py checks each against WCAG 2.2 AA (4.5:1 for text, 3:1 for large
text, icons and focus indicators). Change a color here, then run the audit.

Sizes are in pixels at text-size step 1.0; build_stylesheet(scale) multiplies
them for the larger text sizes (the A+ button).
"""

import re

from institution import INSTITUTION

DEFAULT_ACCENT = "#1D4E89"   # navy: 8.6:1 with white text


def _valid_hex(value: str) -> bool:
    """True for a "#RRGGBB" color."""
    return bool(re.fullmatch(r"#[0-9A-Fa-f]{6}", value or ""))


ACCENT = INSTITUTION.brand_color if _valid_hex(INSTITUTION.brand_color) else DEFAULT_ACCENT

COLORS = {
    "page":         "#F3F5F8",   # window background
    "surface":      "#FFFFFF",   # cards, answer area, input
    "text":         "#16202B",   # main text
    "muted":        "#4A5566",   # secondary text (labels, hints, footer)
    "border":       "#CBD3DD",   # card and input outlines (decorative)
    "control_edge": "#6B7685",   # outlines of inputs and buttons (must reach 3:1)
    "accent":       ACCENT,      # primary buttons, user messages, header
    "on_accent":    "#FFFFFF",   # text on accent
    "accent_soft":  "#E7EEF7",   # suggestion chips, source cards
    "link":         "#1A55A6",   # links in answers
    "focus":        "#B4530A",   # keyboard focus ring
    "error":        "#B42318",
    "success":      "#11703F",
    "overlay":      "rgba(10, 16, 24, 0.55)",
}

# (foreground, background, minimum ratio, what it is). Checked by ux_audit.py.
CONTRAST_PAIRS = [
    ("text", "surface", 4.5, "answer text"),
    ("text", "page", 4.5, "text on the window background"),
    ("muted", "surface", 4.5, "hints and labels on cards"),
    ("muted", "page", 4.5, "footer text"),
    ("on_accent", "accent", 4.5, "your question; primary buttons; header"),
    ("accent", "accent_soft", 4.5, "suggestion chips and source cards"),
    ("link", "surface", 4.5, "links in answers"),
    ("error", "surface", 4.5, "error messages"),
    ("success", "surface", 4.5, "confirmation messages"),
    ("surface", "text", 4.5, "pop-up notices (toasts)"),
    ("control_edge", "surface", 3.0, "input and button outlines"),
    ("focus", "surface", 3.0, "keyboard focus ring on cards"),
    ("focus", "page", 3.0, "keyboard focus ring on the window background"),
]

# Base sizes (px) at scale 1.0. Kiosk text is read standing up, from about
# 60 cm: body text is 18 px, never below 15 px.
SIZES = {
    "title": 24, "welcome": 34, "intro": 19, "body": 18, "small": 15,
    "button": 17, "chip": 17, "input": 19,
}
TEXT_SCALES = (1.0, 1.15, 1.3, 1.5)   # the A- / A+ steps
MIN_TARGET = 48                      # px; touch targets (WCAG 2.5.8 asks 24, Apple 44, Material 48)


def relative_luminance(hex_color: str) -> float:
    """WCAG 2.x relative luminance of a "#RRGGBB" color (0 = black, 1 = white)."""
    rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast_ratio(fg: str, bg: str) -> float:
    """WCAG contrast ratio between two "#RRGGBB" colors (1 to 21)."""
    a, b = sorted((relative_luminance(fg), relative_luminance(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def darker(hex_color: str, factor: float = 0.82) -> str:
    """The color multiplied by factor, for hover and pressed states."""
    rgb = [int(int(hex_color[i:i + 2], 16) * factor) for i in (1, 3, 5)]
    return "#" + "".join(f"{c:02X}" for c in rgb)


def build_stylesheet(scale: float = 1.0) -> str:
    """
    The application style sheet at a text size.

    Widgets are styled by objectName (setObjectName), so the sheet can be
    swapped at any time (A- / A+) and every widget updates at once.

    Args:
        scale: One of TEXT_SCALES.

    Returns:
        The Qt style sheet text.
    """
    c = COLORS
    s = {k: round(v * scale) for k, v in SIZES.items()}
    hover = darker(c["accent"])
    pressed = darker(c["accent"], 0.7)
    t = MIN_TARGET
    return f"""
    QWidget {{ color: {c['text']}; font-size: {s['body']}px; }}
    QMainWindow, #Page {{ background: {c['page']}; }}
    QScrollArea, #Column {{ background: {c['page']}; border: none; }}
    QToolTip {{ color: {c['text']}; background: {c['surface']}; border: 1px solid {c['border']};
               padding: 6px; font-size: {s['small']}px; }}

    /* Header */
    #Header {{ background: {c['accent']}; }}
    #Header QLabel {{ color: {c['on_accent']}; }}
    #Title {{ font-size: {s['title']}px; font-weight: 700; }}
    #HeaderButton, #LangButton {{
        color: {c['on_accent']}; background: transparent; border: 2px solid rgba(255,255,255,0.75);
        border-radius: 10px; padding: 0 16px; min-height: {t}px; min-width: {t}px;
        font-size: {s['button']}px; font-weight: 600;
    }}
    #HeaderButton:hover, #LangButton:hover {{ background: {hover}; }}
    #HeaderButton:pressed, #LangButton:pressed {{ background: {pressed}; }}
    #HeaderButton:focus, #LangButton:focus {{ border: 3px solid #FFFFFF; }}
    #HeaderButton:disabled {{ color: rgba(255,255,255,0.55); border-color: rgba(255,255,255,0.35); }}
    #LangButton:checked {{ background: {c['on_accent']}; color: {c['accent']}; border-color: {c['on_accent']}; }}

    /* Welcome screen */
    #Welcome {{ font-size: {s['welcome']}px; font-weight: 700; }}
    #Intro {{ font-size: {s['intro']}px; color: {c['muted']}; }}
    #SectionLabel {{ font-size: {s['small']}px; font-weight: 700; color: {c['muted']};
                     letter-spacing: 0.5px; }}
    #Chip {{
        background: {c['accent_soft']}; color: {c['accent']}; border: 2px solid transparent;
        border-radius: 14px; padding: 0; min-height: {t}px;
        font-size: {s['chip']}px; font-weight: 600; text-align: left;
    }}
    #Chip:hover {{ border-color: {c['accent']}; }}
    #Chip:focus {{ border: 3px solid {c['focus']}; }}
    #Chip:pressed {{ background: {c['border']}; }}
    #Chip QLabel {{ color: {c['accent']}; background: transparent; font-size: {s['chip']}px; font-weight: 600; }}
    #SourceCard QLabel {{ color: {c['accent']}; background: transparent; font-size: {s['small']}px; }}
    #SourceCard #SourceTitle {{ font-weight: 700; }}

    /* Conversation */
    #UserBubble {{ background: {c['accent']}; border-radius: 18px; }}
    #UserText {{ color: {c['on_accent']}; font-size: {s['body']}px; }}
    #AnswerCard {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 18px; }}
    #Speaker {{ font-size: {s['small']}px; font-weight: 700; color: {c['muted']}; }}
    #AnswerText {{ font-size: {s['body']}px; color: {c['text']}; }}
    #Thinking {{ font-size: {s['body']}px; color: {c['muted']}; font-style: italic; }}
    #SourceCard {{
        background: {c['accent_soft']}; color: {c['accent']}; border: 2px solid transparent;
        border-radius: 12px; padding: 0; min-height: {t}px; text-align: left;
        font-size: {s['small']}px; font-weight: 600;
    }}
    #SourceCard:hover {{ border-color: {c['accent']}; }}
    #SourceCard:focus {{ border: 3px solid {c['focus']}; }}

    /* Composer */
    #Composer {{ background: {c['surface']}; border-top: 1px solid {c['border']}; }}
    #Input {{
        background: {c['surface']}; color: {c['text']}; border: 2px solid {c['control_edge']};
        border-radius: 14px; padding: 0 18px; min-height: {t + 8}px; font-size: {s['input']}px;
        selection-background-color: {c['accent']}; selection-color: {c['on_accent']};
    }}
    #Input:focus {{ border: 3px solid {c['focus']}; }}
    #Input:disabled {{ background: {c['page']}; }}
    #PrimaryButton {{
        background: {c['accent']}; color: {c['on_accent']}; border: 3px solid {c['accent']};
        border-radius: 14px; padding: 0 26px; min-height: {t + 8}px; min-width: {t * 2}px;
        font-size: {s['button']}px; font-weight: 700;
    }}
    #PrimaryButton:hover {{ background: {hover}; border-color: {hover}; }}
    #PrimaryButton:pressed {{ background: {pressed}; }}
    #PrimaryButton:focus {{ border: 3px solid {c['focus']}; }}
    #PrimaryButton:disabled {{ background: {c['border']}; border-color: {c['border']}; color: {c['muted']}; }}
    #SecondaryButton {{
        background: {c['surface']}; color: {c['accent']}; border: 2px solid {c['control_edge']};
        border-radius: 14px; padding: 0 22px; min-height: {t}px; font-size: {s['button']}px; font-weight: 600;
    }}
    #SecondaryButton:hover {{ border-color: {c['accent']}; background: {c['accent_soft']}; }}
    #SecondaryButton:focus {{ border: 3px solid {c['focus']}; }}
    #Hint, #Footer {{ font-size: {s['small']}px; color: {c['muted']}; }}

    /* Dialogs and the inactivity notice */
    #Overlay {{ background: {c['overlay']}; }}
    #DialogCard, QDialog {{ background: {c['surface']}; border-radius: 18px; }}
    #DialogTitle {{ font-size: {round(26 * scale)}px; font-weight: 700; }}
    #DialogText {{ font-size: {s['body']}px; color: {c['text']}; }}
    #Countdown {{ font-size: {round(44 * scale)}px; font-weight: 700; color: {c['accent']}; }}
    #ErrorText {{ font-size: {s['small']}px; color: {c['error']}; font-weight: 600; }}
    #SuccessText {{ font-size: {s['small']}px; color: {c['success']}; font-weight: 600; }}
    #Url {{ font-size: {s['small']}px; color: {c['muted']}; }}
    #Toast {{ background: {c['text']}; color: {c['surface']}; border-radius: 12px; padding: 12px 20px;
              font-size: {s['body']}px; }}
    QScrollBar:vertical {{ width: 14px; background: transparent; }}
    QScrollBar::handle:vertical {{ background: {c['border']}; border-radius: 7px; min-height: 40px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
    """
