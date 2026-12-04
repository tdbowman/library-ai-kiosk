# Adapting it for your library

The code has no library-specific details in it. Four things make it yours:

1. **`institution.json`**: your library's name, website, contact details and logo
2. **Your website**: what the crawler reads (simplest on Springshare sites)
3. **`library_docs/`**: guides you write yourself for things the website doesn't cover
4. **Test questions**: how you (and the nightly refresh) know answers are right

---

## institution.json

| Field | What it is | Dominican's value |
|---|---|---|
| `library_name` | Your library's name, as the AI should use it | `Rebecca Crown Library` |
| `institution_name` | Your university or organisation | `Dominican University` |
| `kiosk_title` | Heading at the top of the kiosk | `DU Rebecca Crown Library Kiosk` |
| `kiosk_intro` | One or two sentences under the heading | |
| `logo` | Image file, relative to the app folder. Leave empty for no logo. | `crownLogos/small_logo.jpeg` (not included in the repository) |
| `website.home_url` | Library website home page; the site map starts here | `https://research.dom.edu/home` |
| `website.guides_host` | Host name of your research guides (LibGuides) | `research.dom.edu` |
| `website.faq_host` | Host name of your FAQ site (LibAnswers), or `""` | `dom.libanswers.com` |
| `website.calendar_host` | Host name of your calendar (LibCal), or `""` | `dom.libcal.com` |
| `website.hours_url` | The page with your opening hours | `https://dom.libcal.com/hours` |
| `website.databases_url` | Your A-Z list of databases | `https://research.dom.edu/az/databases` |
| `website.database_count` | How many databases the AI should say you have | `200+` |
| `website.example_source_url` | Any real page on your site; the AI copies its form when citing | an FAQ address |
| `crawler_user_agent` | How the crawler identifies itself to your website. Include a contact URL. | `DU-RebeccaCrownLibrary-Kiosk-SiteMapper/1.0 (+https://research.dom.edu)` |
| `no_info_answer.en` | The reply when nothing relevant is found: how to reach a librarian, with a link | |
| `no_info_answer.es` | The same reply in Spanish. Having it turns on the kiosk's English/Español switch. | |
| `kiosk_translations.es` | `kiosk_title`, `kiosk_intro` and `help_line` in Spanish (without them, the English ones are shown) | |
| `help_line` | Desktop app: one sentence on how to reach a person | |
| `suggested_questions` | Desktop app: up to 6 questions per language to tap on the first screen. Test that each gets a good answer. | |
| `brand_color` | Desktop app: main color, `"#RRGGBB"`, dark enough for white text; `""` for the default navy | `""` |
| `library_docs_dir` | Folder of your own guides | `library_docs` |

`no_info_answer` is the reply people get for every question the kiosk can't answer,
so make it helpful: chat, phone, text, email, and a link to your "ask a librarian"
page. If you don't have a Spanish-speaking reviewer, keep the Spanish version short.

For the browser-tab icon, put your `favicon.ico` in the app folder (without one, the
tab shows 📚). The logo is shown at a small size beside the title; a square image of at least
200 × 200 pixels works best. Logos usually belong to the university, so keep yours
out of a public repository: it isn't in the `.gitignore` allowlist.

To keep settings for more than one library (for example, for a consortium), save
each as its own file and set `INSTITUTION_CONFIG=other-library.json` in `.env`.

## Your website

### On Springshare (LibGuides, LibAnswers, LibCal)

Fill in the `website` section of `institution.json`. Nothing else changes. The
crawler already knows how these sites are built:

- **LibGuides:** every guide listed in the sitemap and on the All Guides page, read box by box
- **LibAnswers:** every FAQ in the FAQ sitemap, as question and answer
- **LibCal:** the hours page as a table, and pages your home page links to
- **A-Z list:** each database as its own entry (name, description, link)

Then follow [SETUP.md step 6](SETUP.md#6-build-the-knowledge-base). Read
`site_map/library_site_map.csv` before the long crawl. Each row is a page with its
title and a `content_focus` guess. Delete rows you don't want in the kiosk (staff-only
guides, one-time events), or mark them as one-time events in the `note` column.

### On another website

The page reader has a general mode for any web page: it takes the text inside the
page's `<main>` element (or the whole page). What you lose is the Springshare-specific
handling: guides split into their boxes, FAQs read as question and answer, and the
nightly refresh's use of LibGuides sitemap dates.

1. **Make the page list yourself** instead of running `map_library_site.py`. Create
   `site_map/library_site_map.csv` with this header and one row per page:

   ```
   url,title,tags,content_focus,source,guide,last_updated,status,also_known_as,note
   https://library.example.edu/hours,Library Hours,,Hours,Website,,,new,,
   https://library.example.edu/printing,Printing,,Technology,Website,,,new,,
   ```

   Only `url` and `title` need values. Your site's `sitemap.xml` is a good starting list.
2. **Check what gets read** with `python crawl_to_cache.py --limit 5`, then look at
   the newest lines of `site_cache/pages.jsonl`. If menus or footers come through with
   the content, change the selector in `GENERIC_JS` in `crawl_to_cache.py`. It
   tries `#s-lc-public-main`, then `main`, then the whole page; add your content area's
   selector first.
3. **Set `hours_url`** so hours questions always get the hours page. Your hours page
   should show the hours as text, not only as an image or a widget that loads later.
4. **Refreshing:** the nightly refresh relies on LibGuides and LibAnswers sitemaps.
   On another site, refresh weekly instead by re-running the three steps:
   `crawl_to_cache.py --refresh`, then `build_index.py` into a new folder, test it,
   and point `LANCEDB_STORAGE_PATH` at it. The hours page can still be refreshed
   nightly with `refresh-hours.sh`.

Whichever kind of site you have, respect it: the crawler follows `robots.txt` and its
crawl delay. Tell your web team before the first full crawl, and run it outside busy hours.

## Your own guides (library_docs/)

Some answers aren't on your website, or are scattered across many pages: which
databases cover a subject, how to get to the building, what to do when a password
doesn't work. Write them as Markdown files in `library_docs/`:

```markdown
# Printing and Scanning

## Printing from your own laptop

Send your document to the "Library-BW" printer from ... Pages cost ...

## Scanning to email

The scanner beside the reference desk ...
```

Each `##` section becomes one searchable passage, so start each section with a heading
someone might search for, and make the section make sense on its own. After adding or
changing a file, rebuild the index (`build_index.py`, [SETUP.md step 6](SETUP.md#6-build-the-knowledge-base))
or wait for the nightly refresh.

**`library_docs/databases_supplement.md`** is a special file. Its sections
(`## Database Name`, a description, then `**Access:** URL`) add detail to the
database entries read from your A-Z list, matched by access URL. They also add
databases that aren't on the list. Dominican's version is included as an example of the format.

These files are not refreshed from the website. Review them when things change, and
put a "last reviewed" date in each.

## Test questions

`eval/eval_set.jsonl` is one question per line, with the page or pages that answer it:

```json
{"q": "How do I renew a book?", "gold": ["https://library.example.edu/faq/123"], "kind": "real"}
{"q": "What are the library hours?", "gold": ["https://library.example.edu/hours"], "kind": "hours"}
{"q": "What is the weather in Chicago today?", "gold": [], "kind": "no-answer"}
```

- **`gold`**: every page that would be a correct source. Use an empty list for questions the
  kiosk should refuse (off-topic or not about the library).
- **`kind`**: a label for grouping results: `real` for questions people actually asked,
  `hours`, `no-answer`, or anything else you like.
- Include **at least 5 off-topic questions**. The nightly refresh checks that a rebuilt
  index still refuses them.
- `eval/make_eval_set.py` can draft questions from your FAQs and guides with the AI;
  review them by hand before using them.
- Once the kiosk is in use, add real questions from the admin dashboard, especially
  ones it got wrong.

`eval/eval_set.example.jsonl` shows the format. For Spanish, make a second file whose questions
are in Spanish (same `gold` pages) and test with `--lang es`; see
[OPERATIONS.md](OPERATIONS.md#testing-changes).

## Other languages

Spanish is built in: the question is translated to English for searching, and the
answer is written in Spanish. On the kiosk screen, an English/Español switch sits beside
the title. It appears when `no_info_answer` has an `es` entry. The page goes back to
English whenever the conversation is cleared (by the button or after 2 minutes), and
a link ending in `?lang=es` opens it in Spanish (for a Spanish sign or QR code).

Adding another language means adding to `llamaindex_rag.py`: a code in `LANGUAGES`, a
line in its answer instructions (copy `QA_PROMPT_ES`); to `app.py`: the page's text in
`UI_TEXT` and the language's name in `LANGUAGE_NAMES`; and to `institution.json`: an
entry in `no_info_answer` and in `kiosk_translations`. Test it with a translated question set
before offering it. The answer model is small, so have a fluent speaker check the answers.

If your website itself is in another language, choose models that handle it (both
Gemma models are multilingual) and a multilingual reranker such as `BAAI/bge-reranker-v2-m3`
(`RERANKER_MODEL` in `.env`), and test.
