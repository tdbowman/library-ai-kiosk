#!/usr/bin/env python3
"""
Crawl the Library Website into a Local Cache
--------------------------------------------
Fetches every page in site_map/library_site_map.csv (plus the A-Z database
list) and saves its content, split into the page's own sections, to
site_cache/pages.jsonl. Building the search index from this cache
(build_index.py) then takes minutes and can be repeated with different
chunking or embedding settings without touching the website again.

What is saved per page:
Built for Springshare-hosted library sites (hosts from institution.json);
any other page is read with the generic extractor (GENERIC_JS).

  - LibGuides pages: one section per content box (box title + box text),
    including the text of tabbed panes that are hidden on screen.
  - LibAnswers FAQs: question, answer and topics.
  - LibCal hours: the hours table, one line per service.
  - A-Z databases: one entry per database (name, description, link).
  - Anything else: the main content text as a single section.

Honours robots.txt (Springshare asks for Crawl-delay: 10), one page at a time,
so ~800 pages take about 2.5 hours. Re-running resumes: pages already in the cache are skipped
unless --refresh is given.

Usage:
    source venv/bin/activate
    python crawl_to_cache.py              # crawl everything not yet cached
    python crawl_to_cache.py --limit 5    # trial
    python crawl_to_cache.py --refresh    # re-fetch everything
"""

import argparse
import asyncio
import csv
import json
import logging
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import async_playwright

from institution import INSTITUTION
from map_library_site import canon
from politeness import Politeness

APP_DIR = Path(__file__).resolve().parent
SITE_MAP = APP_DIR / "site_map" / "library_site_map.csv"
CACHE_DIR = APP_DIR / "site_cache"
CACHE = CACHE_DIR / "pages.jsonl"
AZ_URL = INSTITUTION.databases_url
USER_AGENT_BROWSER = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger("CrawlToCache")

# ---------------------------------------------------------------- page extractors (run in the browser)
# Each is a JavaScript function evaluated in the loaded page. They return plain
# data, so the cache never holds HTML and build_index.py needs no HTML parsing.

# LibGuides page -> one {heading, text} per content box ("s-lib-box"). Boxes are the
# authors' own sections, so they make natural chunks. Whitespace is normalised.
LIBGUIDE_JS = r"""() => {
  const clean = t => (t || '').replace(/[ \t ]+/g, ' ').replace(/ *\n */g, '\n')
                               .replace(/\n{3,}/g, '\n\n').trim();
  const sections = [];
  document.querySelectorAll('#s-lg-guide-main .s-lib-box').forEach(box => {
    const h = box.querySelector('.s-lib-box-title');
    const heading = h ? clean(h.innerText || h.textContent) : '';
    let parts = [];
    const panes = box.querySelectorAll('.tab-pane');
    if (panes.length) {
      // tabbed box: hidden panes have no innerText, so fall back to textContent
      box.querySelectorAll('.nav-tabs a, .nav-tabs button').forEach((tab, i) => {
        const pane = panes[i];
        if (!pane) return;
        const body = clean(pane.innerText || pane.textContent);
        if (body) parts.push((clean(tab.innerText) ? clean(tab.innerText) + ':\n' : '') + body);
      });
    } else {
      const content = box.querySelector('.s-lib-box-content') || box;
      parts.push(clean(content.innerText));
    }
    const text = parts.filter(Boolean).join('\n\n');
    if (text) sections.push({heading, text});
  });
  const desc = document.querySelector('#s-lg-guide-desc-container');
  return {sections, description: desc ? clean(desc.innerText) : ''};
}"""

# LibAnswers FAQ -> question, answer body and this FAQ's own topics (not the
# sidebar's site-wide topic list)
FAQ_JS = r"""() => {
  const t = s => { const e = document.querySelector(s); return e ? (e.innerText || e.textContent).trim() : ''; };
  return {
    question: t('.s-la-faq-question') || t('#s-la-page-maincontent h2') || document.title,
    answer: t('.s-la-faq-answer-body') || t('.s-la-faq-answer'),
    topics: [...document.querySelectorAll('.s-la-faq-topics a')].map(a => a.textContent.trim())
              .filter(Boolean).join('; '),
  };
}"""

# LibCal weekly hours -> table rows: first row is the days ("Nov 02 Monday", ...),
# then one row per service ("Study Rooms", "7:30am – 10pm", ...). Rendered by
# JavaScript, which is why fetch() waits for the network to settle.
HOURS_JS = r"""() => {
  const table = document.querySelector('#s-lc-public-main table, table');
  if (!table) return {lines: [], text: (document.querySelector('main') || document.body).innerText};
  const rows = [...table.querySelectorAll('tr')].map(tr =>
      [...tr.querySelectorAll('th,td')].map(c => c.innerText.replace(/\s+/g, ' ').trim()));
  return {lines: rows.filter(r => r.some(Boolean)), text: ''};
}"""

# A-Z database list -> one {name, href, desc} per database (href is the library's
# short link, e.g. https://research.dom.edu/jstor)
AZ_JS = r"""() => [...document.querySelectorAll('.az-item')].map(el => {
  const a = el.querySelector('a.az-title');
  const d = el.querySelector('.az-description, .az-item-description, p');
  // drop the screen-reader-only "This link opens in a new window" text
  const name = a ? a.textContent.replace(/This link opens in a new window/gi, '').trim() : '';
  return a ? {name, href: a.href || '', desc: d ? d.textContent.trim() : ''} : null;
}).filter(Boolean)"""

# Anything else -> the main content area's visible text, taken once (the old
# scraper's element walker repeated nested text many times over)
GENERIC_JS = r"""() => {
  const main = document.querySelector('#s-lc-public-main') || document.querySelector('main') || document.body;
  return (main.innerText || '').replace(/[ \t ]+/g, ' ').replace(/ *\n */g, '\n')
                               .replace(/\n{3,}/g, '\n\n').trim();
}"""


def kind_of(row):
    """
    Which extractor a page needs.

    Args:
        row: Site-map row; only "url" is used.

    Returns:
        "az" (the A-Z database list), "faq" (a LibAnswers FAQ), "hours" (the LibCal
        hours page), "guide" (any page on the LibGuides host) or "generic".
    """
    host, path = urlparse(row["url"]).netloc, urlparse(row["url"]).path
    if row["url"].rstrip("/") == AZ_URL.rstrip("/"):
        return "az"
    if INSTITUTION.faq_host and host == INSTITUTION.faq_host and "/faq/" in path:
        return "faq"
    if INSTITUTION.calendar_host and host == INSTITUTION.calendar_host and path.rstrip("/").endswith("/hours"):
        return "hours"
    if host == INSTITUTION.guides_host:
        return "guide"
    return "generic"


async def fetch(page, row):
    """
    Load one page in the headless browser and extract its content by kind.

    Args:
        page: A Playwright page (the caller handles crawl delay and closing it).
        row: Site-map row (url, title, source, guide, tags, content_focus, last_updated);
            these are copied onto the record so build_index.py can use them.

    Returns:
        The cache record: url, final_url, kind, title, map fields, fetched_at, plus
        "sections" [{heading, text}] (guides/generic), question/answer/topics (FAQ),
        "hours_rows" (hours table) or "databases" [{name, href, desc}] (A-Z list).
    """
    kind = kind_of(row)
    # Pages with embedded video never go network-idle, so don't insist on it:
    # wait for the document, then up to 15 s for scripts (LibCal renders hours with JS).
    await page.goto(row["url"], timeout=60000, wait_until="domcontentloaded")
    try:
        await page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    await page.wait_for_timeout(1500)
    title = (await page.title()).strip()
    rec = {"url": row["url"], "final_url": page.url, "kind": kind, "title": title,
           "map_title": row["title"], "source": row["source"], "guide": row.get("guide", ""),
           "tags": row.get("tags", ""), "content_focus": row.get("content_focus", ""),
           "last_updated": row.get("last_updated", ""), "fetched_at": datetime.now().isoformat()}
    if kind == "guide":
        data = await page.evaluate(LIBGUIDE_JS)
        rec["sections"], rec["description"] = data["sections"], data["description"]
        if not rec["sections"]:
            # Custom pages (e.g. the library home page) have no LibGuides boxes
            rec["sections"] = [{"heading": "", "text": await page.evaluate(GENERIC_JS)}]
    elif kind == "faq":
        rec.update(await page.evaluate(FAQ_JS))
    elif kind == "hours":
        data = await page.evaluate(HOURS_JS)
        rec["hours_rows"], text = data["lines"], data["text"]
        if text:
            rec["sections"] = [{"heading": "", "text": text}]
    elif kind == "az":
        rec["databases"] = await page.evaluate(AZ_JS)
    else:
        rec["sections"] = [{"heading": "", "text": await page.evaluate(GENERIC_JS)}]
    return rec


def load_cache():
    """canonical URL -> latest cached record. Later lines win; a {"removed": true} line
    (written by nightly_refresh.py for pages gone from the site) drops the page."""
    done = {}
    if CACHE.exists():
        for line in CACHE.open():
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("removed"):
                done.pop(canon(r["url"]), None)
            else:
                done[canon(r["url"])] = r
    return done


async def main():
    """Command-line entry point: fetch site-map pages (or just --url pages) into the cache."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--refresh", action="store_true", help="re-fetch pages already in the cache")
    ap.add_argument("--url", action="append", default=[],
                    help="re-fetch just this page (repeatable); the newer copy supersedes the cached one")
    args = ap.parse_args()

    CACHE_DIR.mkdir(exist_ok=True)
    rows = [r for r in csv.DictReader(open(SITE_MAP)) if not r.get("note", "").startswith("One-time event")]
    if args.url:
        wanted = {canon(u) for u in args.url}
        rows = [r for r in rows if canon(r["url"]) in wanted]
        cached, args.refresh = {}, False   # append fresh copies; load_cache() keeps the latest
    else:
        cached = {} if args.refresh else load_cache()
    todo = [r for r in rows if canon(r["url"]) not in cached]
    if args.limit:
        todo = todo[:args.limit]
    log.info(f"{len(rows)} pages in site map, {len(cached)} cached, {len(todo)} to fetch")
    if args.refresh and CACHE.exists():
        CACHE.rename(CACHE.with_suffix(f".{datetime.now():%Y%m%d_%H%M%S}.jsonl"))

    polite = Politeness()
    failed = 0
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(viewport={"width": 1440, "height": 1000}, user_agent=USER_AGENT_BROWSER)
        with CACHE.open("a") as out:
            for i, row in enumerate(todo, 1):
                if not await polite.wait(row["url"]):
                    log.info(f"[{i}/{len(todo)}] robots.txt disallows {row['url']}; skipped")
                    continue
                page = await ctx.new_page()
                try:
                    rec = await fetch(page, row)
                    out.write(json.dumps(rec) + "\n"); out.flush()
                    n = len(rec.get("sections") or rec.get("databases") or rec.get("hours_rows") or [rec.get("answer")])
                    log.info(f"[{i}/{len(todo)}] {rec['kind']:6} {n:3} parts  {row['url']}")
                except Exception as e:
                    failed += 1
                    log.warning(f"[{i}/{len(todo)}] failed {row['url']}: {e}")
                finally:
                    await page.close()
        await browser.close()
    log.info(f"Done. Cache now has {len(load_cache())} pages; {failed} failed this run")


if __name__ == "__main__":
    asyncio.run(main())
