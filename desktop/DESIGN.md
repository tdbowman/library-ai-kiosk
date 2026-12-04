# Desktop kiosk: design

This page covers how the desktop app is designed, the principle behind each
choice, and how each is checked. It is for anyone changing the app's look or
behaviour. The code is in `main.py`, the colors and sizes in `theme.py`, and
the text in `strings.py`. `ux_audit.py` measures what can be measured.

## Who it is for

Someone standing at a library kiosk, often in a hurry. They may be a first-year
student, a visitor, someone more at home in Spanish than English, someone with
low vision, or someone using a keyboard only. Each person uses the kiosk once
or twice, so the app has to be clear at first sight. Afterwards the screen must
forget them.

## Principles and what follows from them

| Principle | In the app | Checked by |
|---|---|---|
| **Visibility of system status** (Nielsen 1) | A question shows a reply card at once, with "Searching the library website…" and then "Writing an answer…". The answer appears word by word as it is written, so nobody waits at a blank screen. While the models load at start-up, a question can already be typed; it is answered as soon as they are ready. | `feedback`: reply card within 100 ms (Nielsen's limit for feeling instant) |
| **Recognition rather than recall** (Nielsen 6) | The first screen offers six questions to tap, chosen from ones the kiosk answers well (each was tested). People who don't know what to ask can start with one tap. | `choices` |
| **Hick's law** (fewer choices, faster decisions) | At most 6 suggestions. The header has only language and text size. Email and New conversation appear once there is a conversation to email or clear (progressive disclosure). | `choices` |
| **Fitts's law and touch** | Every button and field is at least 48 px tall (Material Design; Apple asks 44, WCAG 2.5.8 asks 24). The Ask button sits beside the question box, and the conversation buttons sit just below it. | `targets` on every screen and dialog |
| **Readable text** | Body text is 18 px; nothing is below 15 px. Answers are at most about 90 characters per line (a 900 px column), the upper end of the comfortable range. **A+** enlarges all text up to 150%, and the layout reflows. | `text size`, `line length`, `largest text`, `wrapping` |
| **Contrast** (WCAG 2.2 1.4.3, 1.4.11) | All text is at least 4.5:1 against its background, and most is above 6:1. Outlines and the focus ring are at least 3:1. Disabled buttons are also marked by shape and position, not by color alone. | `contrast`: every pair in `theme.CONTRAST_PAIRS` |
| **Keyboard and screen readers** (WCAG 2.1.1, 2.4.7, 4.1.2) | Tab reaches every control, in reading order. A thick orange focus ring shows where you are. Every control has a name a screen reader reads (VoiceOver works with Qt). While the "Are you still there?" notice is open, the keyboard stays inside it. Shortcuts: Enter to ask, Esc, Ctrl+N, Ctrl+= and Ctrl+−. | `keyboard`, `names` |
| **Match between system and the real world** (Nielsen 2) | Plain words: "Ask", "New conversation", "Sources". Nothing technical like "query", "RAG" or "documents in database". | Review |
| **Error prevention and recovery** (Nielsen 5 and 9) | Ask is disabled until something is typed and while an answer is being written. The email address is checked before sending, with a specific message. A failed answer says so plainly and points to a librarian, instead of showing an error code. | `errors` |
| **Language** | English/Español in the header switches the whole screen and the answers. Each answer keeps the language it was asked in. Spanish uses "tú", like the answers. | `languages`: every text exists in both |
| **Privacy for the next person** | After 100 s without a touch or key, a notice asks "Are you still there?" and counts down 20 s. Then the conversation clears, and the language and text size return to the defaults. It never clears while an answer is being written. Email addresses are never stored. | `privacy warning`, `privacy clear` |
| **No browsing on the kiosk** | In kiosk mode, links and source cards show a QR code to open the page on the visitor's own phone. Nobody can wander off into the web or leave pages logged in. | `links` |
| **Trust and honesty** | Every answer names its source pages. The footer says answers are AI-written and can contain mistakes, and how to reach a person. | Review |
| **Aesthetic and minimalist design** (Nielsen 8) | One accent color (the library's, via `brand_color`), white cards on a light gray page, and one reading column. The question box is always in the same place. Source cards drop the web kiosk's keyword and topic lists, which visitors don't need. | Screenshots (`--screenshots`) |

## Running the audit

```bash
python desktop/ux_audit.py                              # 40 checks, about 10 seconds
python desktop/ux_audit.py --screenshots /tmp/kiosk     # also saves a picture of each screen
```

The audit uses a stand-in answering engine, so it needs no models and writes
nothing to the analytics. Run it after changing `theme.py`, `strings.py` or the
layout. It exits with an error if any check fails.

## What the audit can't measure: testing with people

Automated checks find barriers; they don't show whether the kiosk is easy to
use. Before launch, and after big changes, watch 5 to 8 people use it. Five
users find most problems (Nielsen and Landauer). Include Spanish speakers, and
someone who uses a screen reader or large text if you can.

**Tasks** (ask people to think aloud; don't help):

1. Find out when the library closes today.
2. Find out how to renew a book, and send the answer to your email.
3. Switch to Spanish and ask how to print. (For Spanish speakers: ask in Spanish from the start.)
4. Open one of the sources on your phone.
5. Make the text larger, then start a new conversation.

**Measures, and targets for a walk-up kiosk:**

| Measure | How | Target |
|---|---|---|
| Task success | Task done without help | ≥ 90% of tasks |
| Time on task | Stopwatch, from first touch | Task 1 under 30 s |
| Errors | Wrong taps, retyped questions, dead ends | ≤ 1 per task |
| Satisfaction | System Usability Scale (SUS), 10 questions, afterwards | ≥ 80 (above average is 68) |
| Understanding | "Where did that answer come from?" | Most can point to the sources |

**In use**, the admin dashboard shows the long-run measures: how many questions
get the "ask a librarian" reply (content gaps), English/Spanish use, response
times, and questions that are asked often. Review them monthly (see
docs/OPERATIONS.md).

## Changing the look

- **Colors:** `theme.COLORS`, or `brand_color` in `institution.json`. Then run the
  audit: a brand color too light for white text fails `contrast`.
- **Sizes:** `theme.SIZES` (px at normal size) and `theme.TEXT_SCALES` (the A+ steps).
- **Text:** `strings.py`. The library's own text (title, introduction, help line
  and suggested questions) is in `institution.json`.
- **Timings:** `IDLE_WARNING_S`, `IDLE_COUNTDOWN_S` and `IDLE_RESET_S` at the top of `main.py`.
