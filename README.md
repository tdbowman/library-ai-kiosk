# Library AI Kiosk

An AI assistant that answers questions about **your library**: hours, databases,
borrowing, printing, study rooms, research guides. It answers only from your
library's own website and guides, cites the page each answer came from, and
refers people to a librarian when it doesn't know.

Everything runs on one computer you control. The AI models run locally, so
**no questions are sent to an outside AI service**.

It was built for the Rebecca Crown Library at Dominican University (a Hispanic
Serving Institution in River Forest, Illinois), where it runs on a Mac mini as a
walk-up kiosk. Dominican's setup is included as a worked example; everything
library-specific is in one settings file.

![How the kiosk works](diagrams/how-the-kiosk-works.png)

## What it does

- **Answers from your content only.** Each answer comes from your library website
  (research guides, FAQs, hours, database list) plus any guides you write yourself,
  and ends with a link to its source.
- **Says when it doesn't know.** Off-topic or unanswerable questions get your
  librarians' contact details instead of a guess.
- **Stays current by itself.** A nightly job re-reads pages that changed, rebuilds the
  search index, tests it, and switches over only if the new index tests as well as
  the old one.
- **English and Spanish (Spanish in testing).** An English/Español switch on the kiosk
  screen changes the page's text, and Spanish questions are searched against your English
  content and answered in Spanish. The page returns to English when the conversation clears.
- **Kiosk-friendly.** Answers appear as they are written. The conversation clears after
  2 minutes without activity, and people can email themselves a transcript.
- **Analytics for staff.** A password-protected dashboard shows what people ask,
  response times, and the questions it could not answer, so you can spot gaps in your content.
- **Monitored.** A health check every 5 minutes, with phone alerts if it stops working.

## You don't need a physical kiosk

The kiosk is a web page. You can run it in any of these ways:

| How people use it | What you set up |
|---|---|
| **On their own devices**: a link on your website, or a QR code at the desk | The server only ([docs/SETUP.md](docs/SETUP.md)) |
| **A walk-up kiosk**: a tablet, touchscreen or computer in the library showing the page full-screen | The server, plus a browser in kiosk mode ([docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)) |
| **A dedicated kiosk app**: a full-screen app instead of a browser, designed and checked for walk-up use (suggested questions, larger text, QR codes for links) | The server, plus [desktop/](desktop/) |

## What you need

- **A computer with a capable GPU** to run the AI models. The reference install is a
  Mac mini (M4, 32 GB). Any Apple Silicon Mac with 16 GB or more should work. A Linux
  machine with an NVIDIA GPU (8 GB or more) should also work, but hasn't been tested.
- **About 15 GB of disk** for the models, index and software.
- **Python 3.13, Ollama, PostgreSQL**, and nginx if you serve it over HTTPS (all free).
- **Your library website.** The website reader is built for Springshare's
  LibGuides, LibAnswers and LibCal, which many academic libraries use. For other
  websites, see [docs/ADAPTING.md](docs/ADAPTING.md).
- **Someone comfortable with the command line** for the setup (about half a day,
  plus a few hours of unattended website reading).

No paid AI services or subscriptions are needed.

## How well it works

Measured on 68 test questions at Dominican: 62 real kiosk questions and generated
ones, plus 6 off-topic ones (Nov 2026, Mac mini M4):

| | |
|---|---|
| Right page among the 3 passages the AI reads | 92% |
| Real questions asked at the kiosk answered from the right page | 16 of 16 |
| Off-topic questions correctly refused | 6 of 6 |
| Time to first words / full answer | about 4 s / 6 s |

You can run the same test on your own questions ([docs/OPERATIONS.md](docs/OPERATIONS.md#testing-changes)).

## Getting started

1. **[docs/SETUP.md](docs/SETUP.md)**: install everything and get the kiosk answering questions.
2. **[docs/ADAPTING.md](docs/ADAPTING.md)**: point it at your library (website,
   name, contacts, your own guides and test questions).
3. **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)**: HTTPS, starting automatically,
   kiosk hardware, the desktop app.
4. **[docs/OPERATIONS.md](docs/OPERATIONS.md)**: the nightly refresh, alerts, the admin
   dashboard, testing changes, privacy and troubleshooting.

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains how answering works, for developers.
[docs/IDEAS.md](docs/IDEAS.md) collects ideas for what's next: voice, live catalog and
room-booking data, a robot greeter, and other uses such as course assistants,
admissions information in English and Spanish, and student-services help desks.

## What's in this repository

```
app.py                 the kiosk web page (Streamlit)
llamaindex_rag.py      the answering engine: search, rerank, answer (shared by every front end)
institution.json       everything specific to one library (Dominican's, as the example)
institution.py         reads institution.json
db_utils.py            logs questions and answers to PostgreSQL for the dashboard

map_library_site.py    1. list every page on the library website
crawl_to_cache.py      2. read each page and save its sections
build_index.py         3. turn the saved pages (+ library_docs/) into the search index
nightly_refresh.py     keeps the index current every night, with testing and rollback
politeness.py          follows the website's robots.txt and crawl delay

library_docs/          guides you write yourself, added to the index (Dominican's as examples)
eval/                  test questions and the test runner
admin_dashboard/       staff analytics dashboard (Flask)
desktop/               optional desktop kiosk app (PyQt6), with its design notes and usability checks
deploy/                nginx, macOS (launchd) and Linux (systemd) service examples
*.sh                   start, health-check and service scripts
docs/                  the guides listed above
```

## Privacy

Questions, answers and response times are stored in your own PostgreSQL
database so staff can improve the service. The kiosk does not record who asked,
but a question is stored exactly as typed, so anything personal someone types
is stored too. Email addresses typed for transcripts are not stored. No questions are sent to
an outside AI service. See [docs/OPERATIONS.md](docs/OPERATIONS.md#privacy) for details
and for deleting old records.

## License and credit

MIT: see [LICENSE](LICENSE). Built by Tim Bowman for Dominican University's
Rebecca Crown Library, with Claude (Anthropic) as a coding assistant. If you
adapt it for your library, an issue or note saying so is welcome.

The Dominican University name, the Rebecca Crown Library name and the library's
content in `library_docs/` and `institution.json` are Dominican's. They are
included as an example; replace them with your own.
