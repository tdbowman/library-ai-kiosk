#!/usr/bin/env python3
"""
Nightly Library Website Refresh
-------------------------------
Keeps the kiosk's knowledge current without re-crawling the whole site
(a full crawl takes ~2.5 h at the site's 10-second crawl delay). Each night:

  1. Research guides: re-fetch every guide whose sitemap <lastmod> is on or after
     the date it was last cached, plus new guides. A changed guide's menu is
     re-read, so pages added or removed from it are picked up too.
  2. FAQs: fetch FAQs that are new in the LibAnswers sitemap, drop removed ones,
     and re-check the FAQS_PER_NIGHT least recently checked (the FAQ sitemap has
     no dates, so this is how edits are caught; ~weekly per FAQ).
  3. Rotation: re-check the PAGES_PER_NIGHT least recently checked guide pages
     (catches anything the sitemap dates miss, e.g. guides not in the sitemap).
  4. Always: the A-Z database list and the hours page.
  5. If any content changed: rebuild the index into a new folder, test it with
     the evaluation set, and switch the kiosk to it only if it is at least as
     good as the live index. Otherwise keep the live index and send an alert.

Usage:
    python nightly_refresh.py              # what the 02:30 LaunchAgent runs
    python nightly_refresh.py --dry-run    # report what would be fetched
    python nightly_refresh.py --no-switch  # fetch + rebuild + test, but don't go live
    python nightly_refresh.py --force-rebuild  # rebuild/test/switch even with no changes

Log: logs/nightly-refresh.log. State: logs/nightly_state.json.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, date
from pathlib import Path
from urllib.parse import urlparse

import httpx
from playwright.async_api import async_playwright

from map_library_site import (canon, guide_root, parse_guide, focus_for, clean_title, CLASS_PAGE,
                              GUIDES_HOST, FAQ_HOST, USER_AGENT)
from crawl_to_cache import fetch, load_cache, CACHE, USER_AGENT_BROWSER
from politeness import Politeness
from institution import INSTITUTION

APP_DIR = Path(__file__).resolve().parent
VENV_PY = str(APP_DIR / "venv" / "bin" / "python")
STATE = APP_DIR / "logs" / "nightly_state.json"
LOG = APP_DIR / "logs" / "nightly-refresh.log"
AZ_URL = INSTITUTION.databases_url
HOURS_URL = INSTITUTION.hours_url
PAGES_PER_NIGHT = 20
FAQS_PER_NIGHT = 15
KEEP_BACKUPS = 3
# The rebuilt index must not test worse than the live one by more than this
# (the question rewrite adds ~3 points of run-to-run noise)
MAX_TOP3_DROP = 0.06
# ...and must refuse at most this many fewer off-topic test questions than the live one
MAX_OFFTOPIC_DROP = 1
# Kiosk health endpoint, tried with HTTPS (as run-daemon.sh starts it) and then plain HTTP
KIOSK_HEALTH_URLS = ("https://localhost:8501/_stcore/health", "http://localhost:8501/_stcore/health")

log = logging.getLogger("NightlyRefresh")


def setup_logging():
    """Log to logs/nightly-refresh.log and to stdout (captured by launchd's out log)."""
    LOG.parent.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    for h in (logging.FileHandler(LOG), logging.StreamHandler(sys.stdout)):
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False   # imported modules configure the root logger too


def notify(title, msg, priority="default", tags="books"):
    """
    Alert staff by ntfy push and by text message. Either channel is skipped if not set up.

    Args:
        title: Short headline.
        msg: The alert text.
        priority: ntfy priority ("default", "high", ...).
        tags: ntfy tag names (shown as emoji in the app).

    The ntfy topic is NTFY_TOPIC in .env (the same topic as health-check.sh); the text
    message goes through send_sms_alert.py (email-to-SMS, ALERT_SMS_EMAIL in .env).
    """
    topic = env_value("NTFY_TOPIC")
    if topic:
        try:
            httpx.post(f"https://ntfy.sh/{topic}", content=msg.encode(), timeout=10,
                       headers={"Title": title, "Priority": priority, "Tags": tags})
        except Exception as e:
            log.warning(f"ntfy failed: {e}")
    try:
        from send_sms_alert import send_sms
        send_sms(title, msg)
    except Exception as e:
        log.warning(f"text alert failed: {e}")


def env_value(key):
    """
    A setting's raw value from .env, read fresh each time.

    Args:
        key: Setting name, e.g. "LANCEDB_STORAGE_PATH".

    Returns:
        The value, or "" if .env or the setting is missing.
    """
    env = APP_DIR / ".env"
    m = re.search(rf"^{key}=(.*)$", env.read_text(), re.M) if env.exists() else None
    return m.group(1).strip() if m else ""


def content_hash(rec):
    """Fingerprint of a cached page's content only (not fetch time or titles), used to
    tell whether a re-fetched page actually changed."""
    keys = ("sections", "question", "answer", "topics", "hours_rows", "databases")
    return hashlib.sha1(json.dumps({k: rec.get(k) for k in keys}, sort_keys=True).encode()).hexdigest()


def fetched_day(rec):
    """The date a cached record was fetched (date.min if unknown)."""
    try:
        return date.fromisoformat(rec.get("fetched_at", "")[:10])
    except ValueError:
        return date.min


# ---------------------------------------------------------------- planning

async def plan(cache, get, guide_read):
    """
    Decide what to fetch tonight (makes only the two sitemap requests).

    Args:
        cache: canonical URL -> latest cached record (crawl_to_cache.load_cache()).
        get: async function fetching a URL with the crawl delay applied.
        guide_read: sitemap guide URL -> ISO date this job last re-read it (state file).

    Returns:
        (rows, reread, removed, guide_pages):
        rows        site-map style rows to re-fetch (FAQ diff + rotation + A-Z + hours)
        reread      guide URLs whose menus must be re-read (changed or new)
        removed     FAQ URLs no longer in the LibAnswers sitemap
        guide_pages guide name -> cached page keys (to spot pages dropped from a menu)
    """
    guide_pages, slug_day = {}, {}
    for key, rec in cache.items():
        if rec["kind"] == "guide":
            guide_pages.setdefault(rec.get("guide", ""), []).append(key)
            root = guide_root(rec["url"])
            if root:
                d = fetched_day(rec)
                slug_day[root] = min(d, slug_day.get(root, date.max))

    # 1. guides changed according to the sitemap (or new). lastmod is a date only,
    #    so ">=" re-reads a guide edited on the day it was last read; that costs at
    #    most one extra read, after which the state file date moves past lastmod.
    reread = []
    r = await get(f"https://{GUIDES_HOST}/sitemap.xml")
    for loc, lastmod in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>\s*<lastmod>\s*([^<\s]+)\s*</lastmod>", r.text):
        root = guide_root(loc)
        if not root:
            continue
        try:
            changed_on = date.fromisoformat(lastmod[:10])
        except ValueError:
            changed_on = date.max
        # When was this guide last read? Prefer the state file: guides whose pages only
        # have c.php?g= addresses can't be matched to their sitemap entry by URL.
        last = date.fromisoformat(guide_read[loc]) if loc in guide_read else slug_day.get(root)
        if last is None or changed_on >= last:
            reread.append(loc)

    # 2. FAQs: sitemap diff + rotation
    r = await get(f"https://{FAQ_HOST}/sitemap.xml")
    live_faqs = {canon(u): u for u in re.findall(r"<loc>\s*([^<\s]+/faq/\d+)\s*</loc>", r.text)}
    cached_faqs = {k: v for k, v in cache.items() if v["kind"] == "faq"}
    rows = [{"url": u, "title": "", "source": "FAQ"} for k, u in live_faqs.items() if k not in cached_faqs]
    # (an empty or failed sitemap fetch must not look like "every FAQ was deleted")
    removed = [cached_faqs[k]["url"] for k in cached_faqs if live_faqs and k not in live_faqs]
    for k in sorted((k for k in cached_faqs if k in live_faqs), key=lambda k: cached_faqs[k]["fetched_at"])[:FAQS_PER_NIGHT]:
        rows.append(_row_from_cache(cached_faqs[k]))

    # 3. rotation over guide pages not already being re-read tonight
    reread_roots = {guide_root(u) for u in reread}
    rotation = sorted((v for v in cache.values() if v["kind"] in ("guide", "generic")
                       and guide_root(v["url"]) not in reread_roots), key=lambda v: v["fetched_at"])
    rows += [_row_from_cache(v) for v in rotation[:PAGES_PER_NIGHT]]

    # 4. always
    for url in (AZ_URL, HOURS_URL):
        if canon(url) in cache:
            rows.append(_row_from_cache(cache[canon(url)]))
    return rows, reread, removed, guide_pages


def _row_from_cache(rec):
    """Rebuild the site-map row a cached record came from, for re-fetching it."""
    return {"url": rec["url"], "title": rec.get("map_title", ""), "source": rec.get("source", ""),
            "guide": rec.get("guide", ""), "tags": rec.get("tags", ""),
            "content_focus": rec.get("content_focus", ""), "last_updated": rec.get("last_updated", "")}


def guide_rows(resp):
    """
    Site-map style rows for every page of a guide, from its landing page.

    Args:
        resp: The HTTP response for the guide's landing page (status 200).

    Returns:
        (guide name, rows) - same row format and titles as map_library_site.py, so
        nightly-fetched pages look identical to fully crawled ones in the index.
    """
    g = parse_guide(resp)
    is_class = bool(CLASS_PAGE.search(g["guide"])) or "class" in g["subjects"].lower()
    tags = "; ".join(x for x in [g["subjects"].replace(", ", "; "), g["tags"].replace(", ", "; ")] if x)
    rows = []
    for href, page_title in g["pages"]:
        title = f"{g['guide']}: {page_title}" if page_title.lower() != g["guide"].lower() else g["guide"]
        rows.append({"url": href, "title": clean_title(title, href),
                     "source": "Class page" if is_class else "Research guide", "guide": g["guide"],
                     "tags": tags, "last_updated": g["updated"],
                     "content_focus": focus_for(page_title, g["guide"], g["subjects"], g["tags"], g["description"])})
    return g["guide"], rows


# ---------------------------------------------------------------- index build / test / switch

def run(cmd, timeout=3600):
    """
    Run a helper script (build_index.py / eval_rag.py) in the app directory.

    Raises with the end of its output if it fails.

    Args:
        cmd: Command as a list, starting with the venv's Python and the script
            path (e.g. [VENV_PY, "build_index.py", "--out", ...]).
        timeout: Seconds to allow before giving up (default one hour).

    Returns:
        The script's standard output.

    Raises:
        RuntimeError: The script exited non-zero; the message holds the last
            800 characters of its stderr (or stdout).
        subprocess.TimeoutExpired: The script ran longer than timeout.
    """
    log.info("  $ " + " ".join(cmd[1:3]) + " ...")
    p = subprocess.run(cmd, cwd=APP_DIR, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:3])} failed: {(p.stderr or p.stdout)[-800:]}")
    return p.stdout


def eval_index(path, name):
    """
    Run the evaluation set against an index with the live .env settings.

    Args:
        path: Index directory, relative to the app (e.g. "./lancedb_v2/egemma").
        name: Result name; saved as eval/results/<name>.json.

    Returns:
        The summary dict (hit@1/3/5, MRR, offtopic_rejected, ...).
    """
    run([VENV_PY, "eval/eval_rag.py", "--name", name, f"LANCEDB_STORAGE_PATH={path}"], timeout=1800)
    return json.loads((APP_DIR / "eval" / "results" / f"{name}.json").read_text())["summary"]


def rebuild_test_switch(live, switch):
    """
    Rebuild the index from the cache, test it, and (if switch) make it live.

    The new index is built beside the live one (<live>_next) with the live index's
    own settings (BUILD_INFO.json). It goes live only if it has at least 90% of the
    live chunk count, its top-3 hit rate is within MAX_TOP3_DROP of the live index
    (both measured tonight, with the same settings), and it refuses at most
    MAX_OFFTOPIC_DROP fewer off-topic questions than the live index. The live index is moved to backups/
    (the newest KEEP_BACKUPS are kept); if the kiosk then fails to come back, the
    previous index is restored.

    Args:
        live: Path of the live index directory.
        switch: False to stop after testing (the new index is left at <live>_next).

    Returns:
        (BUILD_INFO of the new index, its evaluation summary).

    Raises:
        RuntimeError: build failed, or the index tested worse, or the kiosk didn't
            restart; the live index is left (or put back) in place.
    """
    info = json.loads((live / "BUILD_INFO.json").read_text())
    nxt = live.with_name(live.name + "_next")
    cmd = [VENV_PY, "build_index.py", "--out", str(nxt), "--embed", info["embed_model"],
           "--doc-prefix", info.get("doc_prefix", "")]
    if info.get("tags"):
        cmd.append("--tags")
    run(cmd)
    new_info = json.loads((nxt / "BUILD_INFO.json").read_text())
    if new_info["chunks"] < 0.9 * info["chunks"]:
        raise RuntimeError(f"new index has {new_info['chunks']} chunks vs {info['chunks']} live (>10% fewer)")

    rel = lambda p: "./" + str(p.relative_to(APP_DIR))
    live_s = eval_index(rel(live), "nightly-live")
    new_s = eval_index(rel(nxt), "nightly-next")
    log.info(f"  test: live top3 {live_s['hit@3']}, new top3 {new_s['hit@3']}, "
             f"off-topic refused {new_s['offtopic_rejected']}")
    refused = int(new_s["offtopic_rejected"].split("/")[0])
    live_refused = int(live_s["offtopic_rejected"].split("/")[0])
    if new_s["hit@3"] < live_s["hit@3"] - MAX_TOP3_DROP or refused < live_refused - MAX_OFFTOPIC_DROP:
        raise RuntimeError(f"new index tested worse (top3 {new_s['hit@3']} vs {live_s['hit@3']}, "
                           f"off-topic {new_s['offtopic_rejected']}); kept the live index")
    if not switch:
        log.info(f"  --no-switch: new index left at {nxt}")
        return new_info, new_s

    # Swap by renaming (instant), then restart so the kiosk reloads BM25 and routing
    backups = APP_DIR / "backups"
    old = backups / f"lancedb_v2_{live.name}_{datetime.now():%Y%m%d_%H%M}"
    live.rename(old)
    nxt.rename(live)
    restart_kiosk()
    if not kiosk_healthy():
        shutil.rmtree(live, ignore_errors=True)
        old.rename(live)
        restart_kiosk()
        raise RuntimeError("kiosk did not come back on the new index; restored the previous one")
    for stale in sorted(backups.glob(f"lancedb_v2_{live.name}_2*"))[:-KEEP_BACKUPS]:
        shutil.rmtree(stale, ignore_errors=True)
    return new_info, new_s


def restart_kiosk():
    """Stop the kiosk; its service manager starts it again (launchd KeepAlive, or
    systemd Restart=always), now loading the new index."""
    subprocess.run(["pkill", "-f", "streamlit run app.py"])


def kiosk_healthy(wait_s=90):
    """
    Wait for the restarted kiosk to answer Streamlit's health check.

    Args:
        wait_s: Seconds to keep trying.

    Returns:
        True once a KIOSK_HEALTH_URLS address answers "ok"; False after wait_s.
    """
    time.sleep(5)   # let the old process exit, so its last "ok" isn't mistaken for the new one
    end = time.time() + wait_s
    while time.time() < end:
        time.sleep(3)
        for url in KIOSK_HEALTH_URLS:
            try:
                if httpx.get(url, verify=False, timeout=3).text == "ok":
                    return True
            except Exception:
                pass
    return False


def compact_cache():
    """
    Rewrite the cache with one line per live page. Each night appends new copies
    and "removed" markers; compacting after a successful update keeps the file
    from growing without bound.
    """
    latest = load_cache()
    tmp = CACHE.with_suffix(".tmp")
    with tmp.open("w") as f:
        for rec in latest.values():
            f.write(json.dumps(rec) + "\n")
    tmp.replace(CACHE)


# ---------------------------------------------------------------- main

async def main():
    """
    Command-line / LaunchAgent entry point (see module docstring).

    Plans tonight's checks, fetches the pages, appends new and removed records
    to the cache, and rebuilds/tests/switches the index if anything changed.
    With --dry-run it stops after logging the plan. A failed update is logged,
    recorded in logs/nightly_state.json and sent as a notification rather than
    raised (the live index stays in place; see rebuild_test_switch).

    Returns nothing; the outcome is in logs/nightly_state.json ("result").
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-switch", action="store_true")
    ap.add_argument("--force-rebuild", action="store_true",
                    help="rebuild, test and switch even if nothing changed (to test that path)")
    args = ap.parse_args()
    setup_logging()
    started = datetime.now()
    log.info("=== Nightly refresh started" + (" (dry run)" if args.dry_run else ""))

    polite = Politeness()
    http = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True)

    async def get(url):
        """One request, spaced by the site's crawl delay."""
        await polite.wait(url)
        return await asyncio.to_thread(http.get, url)

    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    guide_read = state.setdefault("guide_read", {})
    cache = load_cache()
    rows, reread, removed, guide_pages = await plan(cache, get, guide_read)
    log.info(f"Plan: {len(reread)} changed/new guides to re-read; {len(rows)} pages to re-check "
             f"(rotation, FAQs, A-Z, hours); {len(removed)} FAQs removed from the site")
    for u in reread:
        log.info(f"  changed guide: {u}")
    if args.dry_run:
        return

    new_recs, removed_urls = [], list(removed)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(viewport={"width": 1440, "height": 1000}, user_agent=USER_AGENT_BROWSER)

        # 1. changed guides: re-read the menu, then fetch every page
        for gurl in reread:
            resp = await get(gurl)
            if resp.status_code in (404, 410):
                name = next((cache[k]["guide"] for k in cache if guide_root(cache[k]["url"]) == guide_root(gurl)), "")
                gone = [cache[k]["url"] for k in guide_pages.get(name, [])]
                log.info(f"  guide gone ({resp.status_code}): {gurl}; removing {len(gone)} pages")
                removed_urls += gone
                continue
            name, grows = guide_rows(resp)
            guide_read[gurl] = date.today().isoformat()
            menu = {canon(r["url"]) for r in grows}
            gone = [cache[k]["url"] for k in guide_pages.get(name, []) if k not in menu]
            if gone:
                log.info(f"  {name}: {len(gone)} pages no longer in the menu")
                removed_urls += gone
            rows = [r for r in rows if canon(r["url"]) not in menu] + grows

        # 2. fetch everything planned (one page at a time, crawl delay per host)
        seen = set()
        for i, row in enumerate(rows, 1):
            key = canon(row["url"])
            if key in seen:
                continue
            seen.add(key)
            if not await polite.wait(row["url"]):
                continue
            page = await ctx.new_page()
            try:
                new_recs.append(await fetch(page, row))
            except Exception as e:
                log.warning(f"  fetch failed {row['url']}: {e}")
            finally:
                await page.close()
            if i % 25 == 0:
                log.info(f"  fetched {i}/{len(rows)}")
        await browser.close()

    # 3. what actually changed?
    changed, added = [], []
    for rec in new_recs:
        old = cache.get(canon(rec["url"]))
        if old is None:
            added.append(rec["url"])
        elif content_hash(old) != content_hash(rec):
            changed.append(rec["url"])
    removed_urls = sorted({u for u in removed_urls if canon(u) in cache})
    with CACHE.open("a") as f:
        for rec in new_recs:
            f.write(json.dumps(rec) + "\n")
        for u in removed_urls:
            f.write(json.dumps({"url": u, "removed": True, "fetched_at": datetime.now().isoformat()}) + "\n")
    log.info(f"Fetched {len(new_recs)} pages: {len(added)} new, {len(changed)} changed, "
             f"{len(removed_urls)} removed")
    for label, urls in (("new", added), ("changed", changed), ("removed", removed_urls)):
        for u in urls[:50]:
            log.info(f"  {label}: {u}")

    state.update({"last_run": started.isoformat(), "fetched": len(new_recs), "new": len(added),
                  "changed": len(changed), "removed": len(removed_urls)})

    if not (added or changed or removed_urls or args.force_rebuild):
        log.info("No content changes; index left as is")
        state["result"] = "no changes"
    else:
        live = APP_DIR / env_value("LANCEDB_STORAGE_PATH").lstrip("./")
        try:
            info, summary = rebuild_test_switch(live, switch=not args.no_switch)
            compact_cache()
            state.update({"result": "updated", "chunks": info["chunks"], "test": summary})
            log.info(f"Index updated: {info['chunks']} chunks; top3 {summary['hit@3']}")
        except Exception as e:
            state["result"] = f"FAILED: {e}"
            log.error(f"Update not applied: {e}")
            notify("Kiosk nightly refresh: update not applied",
                   f"{len(added)} new, {len(changed)} changed, {len(removed_urls)} removed pages were "
                   f"found, but the update was not applied: {e}", priority="default", tags="warning")
    STATE.write_text(json.dumps(state, indent=1))
    log.info(f"=== Done in {(datetime.now() - started).seconds // 60} min: {state['result']}")


if __name__ == "__main__":
    asyncio.run(main())
