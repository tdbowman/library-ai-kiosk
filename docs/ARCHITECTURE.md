# Architecture

How the kiosk answers a question, and how its knowledge is built and kept current.
For developers changing the code; to set it up, start with [SETUP.md](SETUP.md).

![How the kiosk works](../diagrams/how-the-kiosk-works.png)

*Source: `diagrams/how-the-kiosk-works.svg`. Edit it, then re-render the PNG with the command in the file's header comment.*

## Components

```
                       ┌──────────────── front ends ────────────────┐
                       │ app.py           web kiosk (Streamlit)     │
                       │ desktop/main.py  desktop kiosk (PyQt6)     │
                       └─────────────────────┬──────────────────────┘
                                             │ stream_query() / process_query()
                       ┌─────────────────────▼──────────────────────┐
 institution.json ───► │ llamaindex_rag.py  LlamaIndexRAGAdapter    │ ───► db_utils.py ──► PostgreSQL
 .env ───────────────► │   retrieve() · answer() · translate        │      (every question)  │
                       └──────┬──────────────┬──────────────┬───────┘                        │
                              │              │              │                admin_dashboard/ ◄┘
                      Ollama (local)   reranker (GPU)   LanceDB index
                      answer model     sentence-        lancedb_v2/<name>/
                      embedding model  transformers          ▲
                                                             │ build_index.py
 library website ──► map_library_site.py ──► crawl_to_cache.py ──► site_cache/pages.jsonl
                     (site_map/*.csv)        (politeness.py)        + library_docs/*.md
                                             nightly_refresh.py: the same, for what changed
```

Every front end goes through `LlamaIndexRAGAdapter`, so both kiosks give the same
answers and log to the same database.

## Answering a question

`LlamaIndexRAGAdapter.answer()` in `llamaindex_rag.py`. All numbers are `.env` settings.

1. **Translate (Spanish only).** With `lang="es"`, the answer model translates the question
   to English (`translate_to_english`, about 0.5 s). Everything up to step 6 then works in
   English, the language of the content, so the English-only parts (the reranker, keyword
   search, the hours and database rules) keep working.
2. **Rephrase.** The answer model writes `NUM_QUERY_VARIATIONS - 1` extra phrasings of the
   question. Searching with all of them measurably finds more right pages.
3. **Hybrid search.** Each phrasing searches two ways: by meaning (EmbeddingGemma vectors in
   LanceDB) and by keywords (BM25, built in memory from the index at start-up). The
   result lists are merged by reciprocal rank into `TOP_K_RETRIEVAL` (15) candidates.
   Duplicates are removed.
4. **Rerank and cut off.** A cross-encoder (`mixedbread-ai/mxbai-rerank-base-v1`) scores each
   candidate against the question. The best `RERANK_TOP_N` (3) that score at least
   `RERANK_MIN_SCORE` (0.3) are kept. A database the question names is always kept.
   **If none pass, the reply is `no_info_answer` from `institution.json`, without calling
   the answer model.** This is how off-topic questions are refused.
5. **Route.** With `HOURS_ROUTING`, hours questions always get the hours page, and "which
   databases do you have" questions get the A-Z overview (regular expressions
   `HOURS_INTENT` and `DB_LIST_INTENT`).
6. **Answer.** Gemma 4 E4B (via Ollama, "thinking" off) writes a short answer from only
   those passages, following `QA_PROMPT`: today's date and time, cite one source line,
   2-4 sentences, never outside knowledge. `QA_PROMPT_ES` adds one rule: answer in Spanish
   (using "tú"), keep names and URLs as written, and use a small glossary of library terms.
   The answer streams to the page as it is written.
7. **Log.** `db_utils.DatabaseManager.log_query` stores the question, answer, sources and
   timing (`StreamingAnswer` does this when the stream ends).

`retrieve()` (steps 2-5) is separate from `answer()`, so `eval/eval_rag.py` can measure
search without writing answers.

### Why these choices

Each was measured on the test set (`eval/eval_rag.py`) against alternatives:

| Choice | Instead of | Effect |
|---|---|---|
| Structure-aware chunks (~280 tokens, "Page > Section" heading) | Fixed 512-token chunks | Biggest single gain in finding the right page |
| EmbeddingGemma with its task labels | nomic-embed-text | Better retrieval at similar speed |
| Reranker + score cutoff | Passing all candidates | Off-topic refused 0/6 → 6/6; less text for the model, so faster answers |
| Hours / database-list routing | Search alone | Hours questions always right |
| Gemma 4 E4B, thinking off | Llama 3.2 3B | Better answers; thinking off saves several seconds |
| Translate the question, search in English | Multilingual reranker | Keeps the tuned English pipeline: Spanish 92% vs English 94% |

Overall (Nov 2026, 68 questions): right page in top 3 went from 71% to 92-94%, real kiosk
questions from 10/16 to 16/16, and first words from 6.8 s to about 4 s.

## Building the knowledge

Three steps, each re-runnable and each saving its output before the next:

| Step | Script | Reads | Writes |
|---|---|---|---|
| Map | `map_library_site.py` | Sitemaps, home page, All Guides list | `site_map/library_site_map.csv`: one row per page |
| Fetch | `crawl_to_cache.py` | Each page, in a headless browser (Playwright) | `site_cache/pages.jsonl`: one record per page, split into the page's own sections |
| Build | `build_index.py` | The cache + `library_docs/*.md` | A new index folder with `BUILD_INFO.json` |

**Fetching** uses a different reader for each kind of page (`kind_of` in
`crawl_to_cache.py`): LibGuides pages box by box (including hidden tabs), LibAnswers as
question and answer, the LibCal hours table row by row, the A-Z list as one entry per
database, and anything else as the text of `<main>`. `politeness.py` follows robots.txt
and waits the site's crawl delay (10 s on Springshare) between requests to a host.

**Chunking** (`page_docs` in `build_index.py`): each guide box becomes a chunk starting with
"Page title > Box heading"; small neighbouring boxes are merged and long ones split at
about 300 tokens. An FAQ is one chunk, the week's hours one chunk, each database one chunk.
`library_docs/*.md` files are split at `##` headings. `databases_supplement.md` adds detail
to matching A-Z entries and adds databases missing from the list.

**Index:** LanceDB in `lancedb_v2/<name>/`, table `library_resources`. Each row has the
chunk text, its vector, and metadata (`url`, `title`, `section`, `content_type`,
`last_updated`, ...). Only `title` and `url` are shown to the answer model.
`BUILD_INFO.json` records the embedding model and document label, so rebuilds always
match the live index.

**Nightly refresh** (`nightly_refresh.py`) re-fetches only what changed (see
[OPERATIONS.md](OPERATIONS.md#the-nightly-refresh)), appends the new records to the cache,
rebuilds into `<live>_next`, tests both, and swaps folders by renaming. The kiosk must restart
to load a new index, because the keyword index and routing pages are built at start-up.

## Testing

`eval/eval_rag.py` loads the adapter with any settings (`KEY=VALUE` arguments override
`.env` before import), runs every question in the test file through `retrieve()` (and
`stream_query()` with `--answers`), and scores where the first correct page ranks.
Analytics logging is switched off while it runs. `eval/show.py` compares saved runs. The
nightly refresh uses the same script as its gate.

## Configuration

| Where | What | Read by |
|---|---|---|
| `.env` | Models, search settings, index path, database, passwords, alerts | Everything, via `python-dotenv` (shell scripts read single values with `grep`) |
| `institution.json` | Library name, website, contacts, logo, `library_docs` folder | `institution.py` → `INSTITUTION`, used by every script |

`llamaindex_rag.py` reads its settings once, at import. Restart the kiosk after changing them.

## Files

| File | Role |
|---|---|
| `app.py` | Streamlit kiosk page: form, streaming answer, sources, transcript email, 2-minute clear, English/Español switch (`UI_TEXT`) |
| `llamaindex_rag.py` | Answering engine (`LlamaIndexRAGAdapter`, `StreamingAnswer`, prompts) |
| `institution.py`, `institution.json` | Library-specific settings |
| `db_utils.py` | Writes questions, errors and daily totals to PostgreSQL (psycopg 3) |
| `map_library_site.py`, `crawl_to_cache.py`, `build_index.py` | The three build steps |
| `politeness.py` | robots.txt and crawl delay |
| `nightly_refresh.py` | Nightly incremental refresh, test, switch and rollback |
| `send_sms_alert.py` | Text-message alerts via email-to-SMS |
| `health-check.sh` | 5-minute health check and alerts |
| `start-app.sh`, `run-daemon.sh`, `run-admin.sh`, `setup-daemon.sh`, `refresh-hours.sh` | Starting and scheduling |
| `admin_dashboard/` | Flask dashboard reading the analytics tables (psycopg2) |
| `desktop/` | PyQt6 desktop kiosk using the same engine (`main.py`), its theme and texts, and `ux_audit.py` (usability checks) |
| `eval/` | Test runner, comparison and test-question generator |
| `deploy/` | nginx, launchd and systemd examples |

## Database tables

Created automatically by `db_utils.py` on first run.

| Table | One row per | Columns |
|---|---|---|
| `queries` | Question | `timestamp`, `query_text`, `response_time`, `success`, `error_message`, `query_variations`, `sources`, `answer_text`, `source_tags` (JSON), `language` (`en`/`es`, the kiosk language chosen) |
| `usage_stats` | Day | `date`, `total_queries`, `successful_queries`, `failed_queries`, `avg_response_time` |
| `error_logs` | Error | `timestamp`, `query_text`, `error_type`, `error_message`, `stack_trace` |
