# Setup

This guide takes a fresh computer to a working kiosk answering questions about
your library. Plan on about half a day of hands-on work, plus 3 to 4 hours
of unattended time while the computer reads your library website.

The commands are for **macOS on Apple Silicon** (the reference installation). Linux
differences are noted in the steps where they apply. Commands go in the Terminal app.

**Before you start**, note that the repository is configured for Dominican University
as an example. Step 5 points it at your library. Please do this before running
anything that reads a website, so the crawler reads your site and identifies itself
as your library.

---

## 1. Install the system software

Install [Homebrew](https://brew.sh) if you don't have it, then:

```bash
brew install python@3.13 ollama postgresql@15 nginx git
brew services start ollama
brew services start postgresql@15
```

<details>
<summary>Linux (Ubuntu/Debian)</summary>

```bash
sudo apt install python3.13 python3.13-venv postgresql nginx git
curl -fsSL https://ollama.com/install.sh | sh      # installs and starts Ollama
sudo systemctl enable --now postgresql
```

You also need the NVIDIA driver and CUDA for your GPU; Ollama's installer says if it
cannot find them.
</details>

## 2. Download the code and install the Python packages

```bash
git clone https://github.com/<owner>/<repository>.git library-kiosk
cd library-kiosk
python3.13 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

`playwright install chromium` downloads the browser used to read your library
website (some library pages only show their content after scripts run).

> Every later command assumes you are in the `library-kiosk` folder with the virtual
> environment active. If you open a new Terminal window, run
> `cd library-kiosk && source venv/bin/activate` first.

## 3. Download the AI models

```bash
ollama pull gemma4:e4b-it-q4_K_M     # writes the answers (about 7 GB)
ollama pull embeddinggemma           # turns text into search vectors (about 0.6 GB)
```

The third model, the reranker (`mixedbread-ai/mxbai-rerank-base-v1`, about 0.7 GB),
downloads automatically the first time the kiosk starts.

Check that Ollama works:

```bash
ollama run gemma4:e4b-it-q4_K_M "Say hello in one word"
```

## 4. Create the settings file and the analytics database

```bash
cp .env.example .env
```

Open `.env` in a text editor. For now, change only the passwords:

- `DB_PASSWORD`: make one up; you'll use it in the next command.
- `ADMIN_PASSWORD` and `ADMIN_SECRET_KEY`: for the staff dashboard. Generate the
  secret key with `python -c "import secrets; print(secrets.token_hex(32))"`.

Then create the database, using your `DB_PASSWORD` in place of `YOUR-DB-PASSWORD`:

```bash
createdb library_stats
psql library_stats -c "CREATE USER library_user WITH PASSWORD 'YOUR-DB-PASSWORD';"
psql library_stats -c "GRANT ALL PRIVILEGES ON DATABASE library_stats TO library_user;"
psql library_stats -c "GRANT ALL ON SCHEMA public TO library_user;"
```

(On Linux, run these as the postgres user: `sudo -u postgres createdb library_stats`, and so on.)
The kiosk creates its tables itself the first time it runs.

`.env` contains passwords. It is listed in `.gitignore`, so Git never uploads it.
Keep it that way.

## 5. Describe your library

Edit **`institution.json`**: your library's name, website addresses, contact
details and logo. [ADAPTING.md](ADAPTING.md#institutionjson) explains each field.
Then replace the files in `library_docs/` with your own, or delete them.
Dominican's are examples (see [ADAPTING.md](ADAPTING.md#your-own-guides-library_docs)).

To try things quickly, the first time you can fill in just the names and the `website`
section, and come back to the rest.

## 6. Build the knowledge base

This reads your library website and builds the search index, in three steps.
Each step can be re-run, and each one saves its results before the next step starts.

```bash
python map_library_site.py         # 1. list every page          (~30 min)
python crawl_to_cache.py           # 2. read every page           (~2.5 h for 800 pages)
python build_index.py --out lancedb_v2/egemma --embed embeddinggemma \
    --doc-prefix "title: none | text:"                    # 3. build the index (~5 min)
```

- Step 1 writes `site_map/library_site_map.csv`. Open it in a spreadsheet to check
  that it found your guides, FAQs and hours page before starting the long step 2.
- Step 2 is slow on purpose. It follows your website's `robots.txt`, which for
  Springshare sites asks for 10 seconds between pages. If it is interrupted, run it
  again and it continues where it stopped. To try things out quickly first, use
  `python crawl_to_cache.py --limit 20`.
- Step 3 writes the index to `lancedb_v2/egemma/`, which is where
  `LANCEDB_STORAGE_PATH` in `.env` already points.

## 7. Start the kiosk

```bash
./start-app.sh
```

Open **http://localhost:8501**. The first question takes 20 to 30 seconds while the
models load; after that, answers start in a few seconds. Try:

- a question about your hours ("Is the library open on Saturday?")
- a database by name ("Do we have JSTOR?")
- something off-topic ("What's the weather today?"), which should get your
  librarians' contact details.

If an answer is wrong or missing, see [OPERATIONS.md](OPERATIONS.md#troubleshooting).

## 8. Write a few test questions

Make a file of questions that real people ask, each with the page that answers it.
The nightly refresh uses these questions to decide whether a rebuilt index is safe to
switch to. See [ADAPTING.md](ADAPTING.md#test-questions). Twenty is enough to start.

## 9. Next steps

- **Serve it over HTTPS on your network, start it automatically, set up the kiosk
  screen:** [DEPLOYMENT.md](DEPLOYMENT.md)
- **The nightly refresh, alerts and the staff dashboard:** [OPERATIONS.md](OPERATIONS.md)

### Optional: the email transcript

To let people email themselves their conversation, fill in the `SMTP_*` settings in
`.env`. With Gmail, create an account for the kiosk, turn on 2-step verification, and
use an [app password](https://myaccount.google.com/apppasswords) as `SMTP_PASSWORD`.
Your campus email service may also offer SMTP sending.
