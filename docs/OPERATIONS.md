# Running it day to day

Once it's deployed ([DEPLOYMENT.md](DEPLOYMENT.md)), the kiosk mostly looks after
itself. This page covers what runs when, how you'll hear about problems, how to
check and improve answers, and what to do when something goes wrong.

| What | When | Log |
|---|---|---|
| Kiosk (Streamlit) | Always; restarted within 30 s if it stops | `logs/daemon.log` |
| Health check | Every 5 minutes | `logs/health.log` |
| Nightly refresh | 02:30 | `logs/nightly-refresh.log` |
| Admin dashboard | Always | `logs/admin-*.log` |

---

## The nightly refresh

`nightly_refresh.py` keeps answers current without re-reading the whole website
(which takes 2.5 hours). Each night it:

1. Re-reads research guides whose sitemap date changed, and new guides
2. Fetches new FAQs, drops removed ones, and re-checks 15 FAQs and 20 guide pages in rotation
3. Always re-reads the hours page and the A-Z database list
4. If anything changed, it builds a new index **beside** the live one and runs your
   test questions on both. It switches only if the new one finds the right page about
   as often (no more than 6 points lower) and refuses off-topic questions as well.
   Otherwise the live index stays, and you get an alert.
5. After switching, it checks the kiosk came back. If not, it puts the old index back.
   The previous three indexes are kept in `backups/`.

A typical night takes 15 to 30 minutes. By hand:

```bash
python nightly_refresh.py --dry-run         # what would be fetched tonight
python nightly_refresh.py --no-switch       # fetch, rebuild and test, but don't go live
python nightly_refresh.py --force-rebuild   # rebuild and test even if nothing changed
```

Every few months, or after a website redesign, do a **full refresh**: run all three
steps from [SETUP.md](SETUP.md#6-build-the-knowledge-base) with
`crawl_to_cache.py --refresh`, build into a new folder, test it (below), and point
`LANCEDB_STORAGE_PATH` at it.

**After changing `library_docs/`**, run `python nightly_refresh.py --force-rebuild`, or
wait for tonight's run.

## Alerts

You'll get an alert when the kiosk stops working, when it recovers, and when a
nightly refresh fails or is not applied. There are two channels; set up either or both in `.env`:

- **Push notifications (ntfy):** install the [ntfy](https://ntfy.sh) app on your phone,
  make up a long random topic name
  (`python -c "import secrets; print('kiosk-' + secrets.token_hex(8))"`), subscribe to it
  in the app, and put it in `NTFY_TOPIC`. Anyone who knows the topic name can read and post
  to it, so treat it like a password. ntfy can also be [self-hosted](https://docs.ntfy.sh/install/).
- **Text messages:** set `ALERT_SMS_EMAIL` to your carrier's email-to-text address
  (for example `5555550123@tmomail.net` for T-Mobile, `@vtext.com` for Verizon, `@txt.att.net`
  for AT&T). These are sent with the `SMTP_*` email account, and can take a few minutes to arrive.

Test both:

```bash
bash health-check.sh --test-alert
```

The health check looks at the kiosk page, the nginx front door (if there is one),
the embedding model and the answer model. A page that loads but can't answer
counts as down. It alerts once per outage, not every 5 minutes.

## The admin dashboard

`https://<kiosk address>:5000`, log in with `ADMIN_USERNAME` and `ADMIN_PASSWORD` from `.env`.

| Page | What it shows |
|---|---|
| **Dashboard** | Questions per day, success rate, recent errors and failed questions |
| **Queries** | Every question with its answer, newest first |
| **Response times** | How long answers take, by day and hour |
| **Research** | When people ask (hour, weekday), English/Spanish split, common topics and keywords, questions filtered by language, CSV export |

The **Clean Up Test Data** form on the dashboard deletes everything between two
dates. Use it after testing, so your statistics show real use only.

**Finding gaps:** questions answered with your "ask a librarian" reply had no matching
content. To list the most common ones:

```sql
-- psql library_stats
SELECT query_text, language, COUNT(*) AS times_asked
FROM queries
WHERE answer_text ILIKE '%don''t have that information%'
   OR answer_text ILIKE '%no tengo esa información%'
GROUP BY query_text, language ORDER BY times_asked DESC LIMIT 25;
```

Fix a gap by improving the website page, or by adding a section to `library_docs/`.
Then add the question to your test set.

## Testing changes

**Test before you change anything that affects answers**: a setting in `.env`, a model,
the instructions in `llamaindex_rag.py`, a package upgrade. `eval/eval_rag.py` runs your test
questions (`eval/eval_set.jsonl`) against any settings, without touching the live kiosk
or its statistics:

```bash
# The live settings, as a baseline
python eval/eval_rag.py --name baseline

# A change, given as KEY=VALUE (nothing in .env changes)
python eval/eval_rag.py --name fewer-variations NUM_QUERY_VARIATIONS=1

# Also write and time full answers (slower; read a few)
python eval/eval_rag.py --name with-answers --answers

# Spanish: a Spanish question file, translated for search, answered in Spanish
python eval/eval_rag.py --name spanish --set eval/eval_set_es.jsonl --lang es --answers

# Compare
python eval/show.py baseline fewer-variations
```

| Result | Meaning | Reference kiosk (Dec 2026) |
|---|---|---|
| **top3** | Questions whose correct page is among the 3 passages the AI reads. This is the main number. | 94% English, 92% Spanish |
| first / top5 / MRR | The same, measured other ways | |
| **offtopic** | Off-topic questions refused instead of answered | 6/6 |
| search | Seconds to find the passages | 1.3 s |
| answer | Seconds to first words / full answer (with `--answers`) | 4.8 s / 6.8 s Spanish |
| by kind | top3 for each `kind` in your test set | |

Results are saved in `eval/results/<name>.json`, including each question's
passages and answer. Differences of 2 or 3 points between runs are noise, because
the AI's rephrasings vary.

### Changing models

- **Answer model** (`LLAMAINDEX_LLM`): `ollama pull <model>`, test with
  `LLAMAINDEX_LLM=<model> --answers`, read the answers, then change `.env` and restart.
- **Embedding model** (`EMBEDDING_MODEL`): the index has to be rebuilt with the new model
  (`build_index.py --embed <model> --doc-prefix ...` into a new folder), and its query and
  document labels set to match (`EMBED_QUERY_PREFIX`, `EMBED_DOC_PREFIX`). Test by passing
  the new `LANCEDB_STORAGE_PATH` and settings to `eval_rag.py`.
- **Reranker** (`RERANKER_MODEL`): any sentence-transformers cross-encoder; test, and
  check `RERANK_MIN_SCORE` still refuses off-topic questions.

Restart the kiosk after changing `.env`: `pkill -f "streamlit run app.py"` (the service
manager starts it again).

## Privacy

**Stored in PostgreSQL** (`library_stats`), for the dashboard: each question as typed,
the answer, sources, response time, success or error, and the time. **Not stored:**
anything about who asked (no login, no IP address; nginx's access log is off in the
example configuration), and the email addresses typed for transcripts.

Questions are stored exactly as typed, so a question can contain a name or other personal
details. Treat the database and the logs as confidential.

- **Logs:** `logs/daemon.log` also records the start of each question. Rotate it (on macOS,
  a `newsyslog` rule; on Linux, `logrotate`) or delete old logs regularly.
- **Retention:** decide how long to keep questions, and delete older ones on a schedule, e.g.

  ```sql
  DELETE FROM queries WHERE timestamp < now() - interval '1 year';
  DELETE FROM error_logs WHERE timestamp < now() - interval '1 year';
  ```

- **Policy:** check with your institution's privacy or records office before launch, and
  say on the kiosk screen or sign that questions are recorded anonymously to improve
  the service.
- **Research use:** if you plan to publish findings from the questions, ask your IRB first.

## Backups

The index, the website cache and the models can all be rebuilt. What's worth backing up:

- `.env` and `institution.json` (your settings; keep `.env` somewhere secure)
- `library_docs/` and `eval/eval_set*.jsonl` (your own writing); better, keep them in Git
- The analytics database, if you value the history: `pg_dump library_stats > library_stats.sql`
- `certs/` (or know how to get a new certificate)

## Troubleshooting

| Symptom | Check |
|---|---|
| Browser can't connect | `curl -k https://localhost:8501/_stcore/health` should print `ok`. If not, see `logs/daemon.log` and `logs/launchd-err.log`. If it works locally but not from another computer: nginx (`nginx -t`, `brew services list`) and the firewall. |
| "Your connection is not private" | The certificate isn't trusted by that device, or people are using the IP address instead of the name ([DEPLOYMENT.md](DEPLOYMENT.md#2-give-it-a-name-and-an-https-certificate)). |
| First answer takes 30 s | Normal after a restart: the models are loading. `OLLAMA_KEEP_ALIVE=-1` keeps them loaded afterwards. |
| Every answer is slow (> 15 s) | `ollama ps` should show both models on the GPU (`100% GPU`). Something else may be using the GPU or memory. |
| Says "I don't have that information" for something on the website | Is the page in `site_cache/pages.jsonl`? If not, add it to the site map and fetch it (`crawl_to_cache.py --url <address>`). If it is, test the question: `rag.retrieve()` shows which passages were found and their scores. A lower `RERANK_MIN_SCORE` lets weaker matches through, at the risk of answering off-topic questions. |
| Wrong hours | `logs/nightly-refresh.log` for last night's hours fetch; run `bash refresh-hours.sh` to fetch now. |
| Nightly alert "kept the live index" | The rebuilt index tested worse. Compare `python eval/show.py nightly-live nightly-next` and look at which questions changed. A website change may have moved a page; update your test set if the new page is right. |
| Admin dashboard won't start | `logs/admin-error.log`. It refuses to start until `ADMIN_USERNAME`, `ADMIN_PASSWORD` and `ADMIN_SECRET_KEY` are set to real values. |
| "Can't reach the analytics database" | `brew services list` (or `systemctl status postgresql`), and the `DB_*` settings in `.env`. |
