#!/usr/bin/env python3
"""
Library Website Mapper
----------------------
Builds a map of the library website (URL, title, tags, content focus) for
review before the pages are read. It does NOT add anything to the index.

The website addresses come from institution.json ("website" section). Sources,
built for Springshare-hosted library sites:
  - guides_host (LibGuides): sitemap + home page + All Guides list. One
    request per guide; each guide's menu lists all of its pages and titles,
    and its header carries Subjects, Tags, description and Last Updated.
  - faq_host (LibAnswers): FAQ sitemap; each FAQ is fetched for its title/topics.
  - calendar_host (LibCal): pages linked from the library home page.
For a website not on Springshare, write site_map/library_site_map.csv yourself
instead (see docs/ADAPTING.md).

Each URL is compared with what the kiosk already has (the live index named by
LANCEDB_STORAGE_PATH in .env, plus urls.csv if you keep one) and marked new / updated /
unchanged; ingested URLs no longer on the site are listed as "not found on site".

This is step 1 of the full refresh (map -> crawl_to_cache.py -> build_index.py);
crawl_to_cache.py fetches every page listed in the map. Night-to-night changes
are handled by nightly_refresh.py, which does not need a new map.

Honours robots.txt (Springshare asks for Crawl-delay: 10), so a full run takes
roughly 30 minutes for ~800 pages.

Usage:
    source venv/bin/activate
    python map_library_site.py            # writes site_map/library_site_map.csv
    python map_library_site.py --from-csv # re-run only the comparison, no crawling
    python map_library_site.py --from-csv --add-guide "https://<guides_host>/c.php?g=<guide id>"

The CSV's first column is "url"; crawl_to_cache.py reads it next.
"""

import csv
import re
import sys
import time
import urllib.robotparser
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup

from institution import INSTITUTION

APP_DIR = Path(__file__).resolve().parent
OUT_DIR = APP_DIR / "site_map"


def _live_index_path() -> Path:
    """The index the kiosk is using (LANCEDB_STORAGE_PATH in .env), for the
    new/updated/already-ingested comparison."""
    env = APP_DIR / ".env"
    m = re.search(r"^LANCEDB_STORAGE_PATH=(.+)$", env.read_text(), re.M) if env.exists() else None
    return (APP_DIR / (m.group(1).strip() if m else "lancedb_v2/egemma")).resolve()


LANCEDB_PATH = _live_index_path()
# The library's website, from institution.json
HOME = INSTITUTION.home_url
GUIDES_HOST = INSTITUTION.guides_host
FAQ_HOST = INSTITUTION.faq_host
CAL_HOST = INSTITUTION.calendar_host
USER_AGENT = INSTITUTION.crawler_user_agent
# Seconds between requests to one host when robots.txt sets no Crawl-delay
DEFAULT_DELAY = 10.0

# Content-focus categories, matched against title + subjects + tags + description
FOCUS_RULES = [
    ("Hours & Locations",        r"\bhours?\b|opening|closing|location|directions|floor ?map"),
    ("Study Spaces & Rooms",     r"study (room|space)|reserve a room|book a room|quiet|group study|spaces"),
    ("Borrowing & Accounts",     r"borrow|check ?out|renew|loan|library account|fines?|star card|course reserve|reserves"),
    ("Interlibrary Loan & I-Share", r"interlibrary|\bill\b|i-share|resource ?sharing"),
    ("Databases & eResources",   r"database|eresource|e-resource|journal|article|ebook|e-book|streaming|newspaper|full.?text"),
    ("Research Help",            r"research help|ask a librarian|librarian|consult|citation|cite|apa|mla|chicago style|plagiarism|research process|writing lab|writing center|tutoring"),
    ("Careers & Life Skills",    r"career|resume|r[ée]sum[ée]|internship|job search|interview|advocating for yourself"),
    ("Events & Workshops",       r"\bevents?\b|workshop|calendar"),
    ("Technology & Printing",    r"print|scan|laptop|computer|wi-?fi|charger|technology|software|equipment"),
    ("Makerspace & Studios",     r"3d|innovation lab|makerspace|recording studio|podcast|weathertech"),
    ("Archives & Special Collections", r"archive|special collection|history of|digital collection"),
    ("Policies",                 r"polic(y|ies)|code of conduct|guidelines|rules|accessibility"),
    ("Tutorials & How-To",       r"tutorial|how to|getting started|get started|video|guide to"),
    ("Faculty Services",         r"faculty|instruction|syllabus|teaching|oer|open educational"),
    ("Alumni & Guests",          r"alumni|guest|visitor|community"),
    ("About the Library",        r"about us|staff|directory|mission|contact"),
]
CLASS_PAGE = re.compile(r"\b[A-Z]{2,4}\s?-?\d{3}\b")   # e.g. "PSYC 101", "ENGL-200"


def log(msg: str) -> None:
    """Print a timestamped progress line (the crawl is long; this shows it's alive)."""
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def canon(url: str) -> str:
    """Normalise a URL for comparison: https, no fragment/trailing slash, and lower-case
    throughout (LibGuides/LibAnswers/LibCal paths are case-insensitive)."""
    p = urlparse(url.strip())
    path = p.path.rstrip("/") or "/"
    return urlunparse(("https", p.netloc.lower(), path.lower(), "", p.query.lower(), ""))


def guide_root(url: str) -> str:
    """
    Return the root address of the LibGuides guide a friendly URL belongs to.

    Args:
        url: Any page address, e.g. https://<guides host>/AAPI/home.

    Returns:
        The canonical https://<guides host>/<slug> (e.g. .../aapi), or '' if the
        URL is not on the guides host, has no path, or is a .php address
        (c.php?g=..., which has no friendly slug).
    """
    p = urlparse(url)
    seg = p.path.strip("/").split("/")[0]
    if p.netloc.lower() != GUIDES_HOST or not seg or seg.endswith(".php"):
        return ""
    return canon(f"https://{GUIDES_HOST}/{seg}")


class PoliteClient:
    """
    HTTP client that obeys robots.txt rules and crawl delay per host.

    Springshare hosts (LibGuides, LibAnswers) ask for Crawl-delay: 10, so
    requests to the same host are spaced at least 10 s apart; different hosts
    don't wait on each other.
    """

    def __init__(self):
        """Create the HTTP client; robots.txt is fetched lazily per host."""
        self.client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True)
        self.robots = {}     # host -> parsed robots.txt
        self.last_hit = {}   # host -> time of the last request

    def _robots(self, host):
        """
        Fetch and cache robots.txt for a host (an unreadable file allows everything).

        The robots.txt request counts as the host's first hit, so the next
        request waits out the crawl delay.

        Args:
            host: Lower-case host name, e.g. the guides host.

        Returns:
            The host's parsed urllib.robotparser.RobotFileParser.
        """
        if host not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.client.get(f"https://{host}/robots.txt")
                rp.parse(r.text.splitlines())
            except Exception:
                rp.parse([])
            self.robots[host] = rp
            self.last_hit[host] = time.time()
        return self.robots[host]

    def get(self, url):
        """
        GET a URL politely: skip it if robots.txt disallows it, wait out the
        host's crawl delay, and retry up to 3 times on errors.

        Args:
            url: Full address of the page to fetch.

        Returns:
            The response for 200/403/404/410 (callers inspect status_code), or
            None if disallowed or every attempt failed.
        """
        host = urlparse(url).netloc.lower()
        rp = self._robots(host)
        if not rp.can_fetch(USER_AGENT, url):
            log(f"  robots.txt disallows {url}; skipped")
            return None
        delay = rp.crawl_delay(USER_AGENT) or DEFAULT_DELAY
        wait = self.last_hit.get(host, 0) + delay - time.time()
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            try:
                r = self.client.get(url)
                self.last_hit[host] = time.time()
                if r.status_code == 200:
                    return r
                log(f"  HTTP {r.status_code} for {url}")
                if r.status_code in (404, 410, 403):
                    return r
            except Exception as e:
                self.last_hit[host] = time.time()
                log(f"  error fetching {url}: {e}")
            time.sleep(delay)
        return None


def focus_for(*texts: str) -> str:
    """
    Assign up to three content-focus categories (FOCUS_RULES) from a page's
    title, guide name, subjects, tags, etc.

    Args:
        *texts: Any number of text fields describing the page; empty values
            are skipped. They are joined and matched case-insensitively.

    Returns:
        e.g. "Technology & Printing; Makerspace & Studios", or "General" if no rule matches.
    """
    blob = " ".join(t for t in texts if t).lower()
    hits = [name for name, pat in FOCUS_RULES if re.search(pat, blob)]
    return "; ".join(hits[:3]) if hits else "General"


def text_of(soup, sel):
    """Visible text of the first element matching a CSS selector, or ''."""
    e = soup.select_one(sel)
    return e.get_text(" ", strip=True) if e else ""


def parse_guide(resp):
    """
    Read a LibGuides page: guide-level details from its header plus every page
    listed in the guide's menu (including dropdown sub-pages).

    Args:
        resp: The HTTP response for any page of the guide (usually its landing page).

    Returns:
        dict with "guide" (name), "subjects", "tags", "updated" (the header's
        "Last Updated" text), "description" and "pages" [(url, menu title), ...].
    """
    soup = BeautifulSoup(resp.text, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    guide_name = title.split(" - ")[1] if title.count(" - ") >= 2 else title
    subjects = re.sub(r"^Subjects:\s*", "", text_of(soup, "#s-lg-guide-header-subjects"))
    tags = re.sub(r"^Tags:\s*", "", text_of(soup, "#s-lg-guide-header-tags"))
    updated = re.sub(r"^Last Updated:\s*", "", text_of(soup, "#s-lg-guide-header-updated"))
    desc = text_of(soup, "#s-lg-guide-desc-container")

    # A guide's own pages are either /<guide-slug>/... or c.php?g=<guide id>&p=...
    slug = urlparse(str(resp.url)).path.strip("/").split("/")[0].lower()
    menu = soup.select("#s-lg-guide-tabs a[href]")
    gids = Counter(m.group(1) for a in menu if (m := re.search(r"c\.php\?g=(\d+)", a["href"])))
    gid = gids.most_common(1)[0][0] if gids else None

    pages = []
    for a in menu:
        href = urljoin(str(resp.url), a["href"])
        name = a.get_text(" ", strip=True)
        if not name or href.startswith("javascript") or name == "Toggle Dropdown":
            continue
        p = urlparse(href)
        if p.netloc.lower() != GUIDES_HOST:
            continue   # external link placed in the guide menu
        own = p.path.strip("/").split("/")[0].lower() == slug or (gid and f"g={gid}" in p.query)
        if not own:
            continue   # link to a different guide; that guide is mapped on its own
        pages.append((href, name))
    if not pages:      # single-page guide or custom page with no menu
        pages.append((str(resp.url), title.split(" - ")[0] or guide_name))
    # LibGuides lists each page once; keep order, drop repeats
    seen, uniq = set(), []
    for href, name in pages:
        if canon(href) not in seen:
            seen.add(canon(href)); uniq.append((href, name))
    return {"guide": guide_name, "subjects": subjects, "tags": tags, "updated": updated,
            "description": desc, "pages": uniq}


def parse_faq(resp):
    """
    Read a LibAnswers FAQ page.

    Args:
        resp: The HTTP response for one FAQ page.

    Returns:
        (question, "topic; topic", last-updated date text or ""). The question
        is '' if the page has no <title>; topics are de-duplicated and '' if
        none are listed; the date is e.g. "May 01, 2024".
    """
    soup = BeautifulSoup(resp.text, "html.parser")
    # The page <title> is "<question> - LibAnswers"; the <h1> is just the site name
    q = soup.title.get_text(" ", strip=True).rsplit(" - LibAnswers", 1)[0] if soup.title else ""
    # FAQ-specific topic links (not the sidebar's site-wide topic list)
    topics = [a.get_text(" ", strip=True) for a in soup.select(".s-la-faq-topics a")]
    if not topics:
        m = re.search(r"Topics?:\s*([^\n<]+)", soup.get_text("\n"))
        topics = [t.strip() for t in m.group(1).split(",")] if m else []
    updated = ""
    m = re.search(r"Last Updated\s*[:\-]?\s*([A-Z][a-z]{2} \d{1,2}, \d{4})", soup.get_text(" "))
    if m:
        updated = m.group(1)
    return q, "; ".join(dict.fromkeys(t for t in topics if t)), updated


def parse_date(s):
    """
    Parse a date in one of the formats the library sites use.

    The formats are "Sep 1, 2026 10:28 AM", "May 01, 2024" and "2026-02-15".

    Args:
        s: Date text, e.g. a page's "Last Updated" value; surrounding spaces
            are ignored.

    Returns:
        A datetime, or None if the text matches none of the formats (including
        empty text).
    """
    for fmt in ("%b %d, %Y %I:%M %p", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt)
        except Exception:
            pass
    return None


def load_existing():
    """
    Collect the URLs the kiosk already has, with when each was last crawled.

    Individual database entries (one per database on the A-Z list) are returned
    separately: they are database links, not website pages, so they are not
    compared here. Reads the live index (LANCEDB_STORAGE_PATH) and, if present,
    urls.csv (an optional hand-kept list of extra URLs); if the index can't be
    read, only urls.csv is used.

    Returns:
        (have, db_entries): have maps canonical page URL -> datetime of its
        latest crawl, or None if unknown (e.g. listed only in urls.csv);
        db_entries is the set of canonical database-entry/short-link URLs.
    """
    have, db_entries = {}, set()
    try:
        import lancedb
        t = lancedb.connect(str(LANCEDB_PATH)).open_table("library_resources")
        df = t.to_pandas()
        for meta in df["metadata"]:
            if not isinstance(meta, dict) or not meta.get("url"):
                continue
            u = canon(meta["url"])
            # Database links: one entry per A-Z database, plus database short links
            # (<guides host>/<code>) that an earlier ingest stored as plain web pages.
            # Real guide pages carry "Research Guides" in their title.
            p = urlparse(u)
            short_link = (p.netloc == GUIDES_HOST and p.path.strip("/") and "/" not in p.path.strip("/")
                          and "research guides" not in str(meta.get("title", "")).lower())
            if meta.get("content_type") == "database_entry" or short_link:
                db_entries.add(u)
                continue
            ct = parse_date(str(meta.get("crawl_time", ""))[:10]) if meta.get("crawl_time") else None
            if u not in have or (ct and (have[u] is None or ct > have[u])):
                have[u] = ct
        log(f"Kiosk data has {len(have)} page URLs and {len(db_entries)} database entries")
    except Exception as e:
        log(f"Could not read LanceDB ({e}); comparing with urls.csv only")
    csv_path = APP_DIR / "urls.csv"
    if csv_path.exists():
        for row in csv.DictReader(open(csv_path)):
            if row.get("url") and canon(row["url"]) not in db_entries:
                have.setdefault(canon(row["url"]), None)
    return have, db_entries


# Columns of site_map/library_site_map.csv ("url" first, so ingest scripts can read it).
# also_known_as: the guide's bare address (/AAPI) when its first page is /AAPI/home.
COLS = ["url", "title", "tags", "content_focus", "source", "guide", "last_updated", "status",
        "also_known_as", "note"]


def crawl_guide(http, gurl, add, index="", total=""):
    """
    Fetch one guide's landing page and add a site-map row for each of its pages.

    Args:
        http: PoliteClient.
        gurl: The guide's address (friendly /slug or c.php?g=<id>).
        add: Callback add(url, **columns) that records a row (first one wins).
        index, total: Only used for the progress line.
    """
    r = http.get(gurl)
    if r is None or r.status_code != 200:
        add(gurl, title="(could not load)", source="Research guide", guide="", tags="",
            content_focus="", last_updated="", note=f"HTTP {getattr(r, 'status_code', 'error')}")
        return
    g = parse_guide(r)
    log(f"[{index}/{total}] {g['guide']}: {len(g['pages'])} pages (updated {g['updated'] or '?'})")
    is_class = bool(CLASS_PAGE.search(g["guide"])) or "class" in g["subjects"].lower()
    tags = "; ".join(x for x in [g["subjects"].replace(", ", "; "), g["tags"].replace(", ", "; ")] if x)
    for n, (href, page_title) in enumerate(g["pages"]):
        # The guide's own address (e.g. /AAPI) shows its first page (e.g. /AAPI/home)
        aka = ""
        if n == 0 and canon(str(r.url)) != canon(href):
            aka = str(r.url)
        elif n == 0 and canon(gurl) != canon(href):
            aka = gurl
        add(href, title=f"{g['guide']}: {page_title}" if page_title.lower() != g["guide"].lower() else g["guide"],
            source="Class page" if is_class else "Research guide", guide=g["guide"], tags=tags,
            content_focus=focus_for(page_title, g["guide"], g["subjects"], g["tags"], g["description"]),
            last_updated=g["updated"], also_known_as=aka)


def crawl_site(http, add, rows):
    """
    Crawl the whole site into `rows`: every research guide (from the sitemap, the
    home page and the All Guides list), the A-Z database list, every LibAnswers
    FAQ and the LibCal pages linked from the home page.

    Args:
        http: PoliteClient.
        add: Callback add(url, **columns).
        rows: The dict add() writes into (canonical URL -> row); read here to
            fill in LibCal titles at the end.
    """
    # ---- 1. Guide list: sitemap + home page + All Guides -----------------
    guide_urls = []
    r = http.get(f"https://{GUIDES_HOST}/sitemap.xml")
    if r is not None and r.status_code == 200:
        guide_urls += re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)
    for src in (HOME, f"https://{GUIDES_HOST}/AllGuides"):
        r = http.get(src)
        if r is None or r.status_code != 200:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.find_all("a", href=True):
            href = urljoin(str(r.url), a["href"])
            p = urlparse(href)
            if p.netloc.lower() == GUIDES_HOST and re.match(r"/c\.php$", p.path) and re.fullmatch(r"g=\d+", p.query):
                guide_urls.append(href)            # guide with no friendly URL, e.g. c.php?g=1375353
            elif p.netloc.lower() == GUIDES_HOST and not re.search(r"\.php|/az\b|/az/|/srch|/prf", href) \
                    and p.path.strip("/") and p.path.count("/") <= 2:
                guide_urls.append(href)
            elif p.netloc.lower() == CAL_HOST:
                add(href, title=a.get_text(" ", strip=True), source="LibCal", guide="", tags="",
                    content_focus="", last_updated="")
    # one entry per guide (first path segment, or the g= id for c.php guides)
    by_guide = {}
    for u in guide_urls:
        p = urlparse(u)
        if p.path.endswith("c.php"):
            by_guide.setdefault(p.query.lower(), f"https://{GUIDES_HOST}/c.php?{p.query}")
            continue
        seg = p.path.strip("/").split("/")[0]
        if seg and seg.lower() not in by_guide:
            by_guide[seg.lower()] = f"https://{GUIDES_HOST}/{seg}"
    log(f"Found {len(by_guide)} guides")

    # ---- 2. Each guide's menu -------------------------------------------
    for i, gurl in enumerate(by_guide.values(), 1):
        crawl_guide(http, gurl, add, i, len(by_guide))

    # ---- 3. A-Z database list (crawl_to_cache.py reads one entry per database) --
    add(f"https://{GUIDES_HOST}/az/databases", title="A-Z Databases list", source="Database list",
        guide="", tags="databases", content_focus="Databases & eResources", last_updated="",
        note="crawl_to_cache.py makes one entry per database from this page")

    # ---- 4. LibAnswers FAQs ----------------------------------------------
    r = http.get(f"https://{FAQ_HOST}/sitemap.xml")
    faq_urls = re.findall(r"<loc>\s*([^<\s]+/faq/\d+)\s*</loc>", r.text) if r is not None else []
    log(f"Found {len(faq_urls)} FAQs")
    for i, furl in enumerate(faq_urls, 1):
        r = http.get(furl)
        if r is None or r.status_code != 200:
            add(furl, title="(could not load)", source="FAQ", guide="", tags="", content_focus="",
                last_updated="", note=f"HTTP {getattr(r, 'status_code', 'error')}")
            continue
        q, topics, updated = parse_faq(r)
        if i % 10 == 0:
            log(f"  FAQ {i}/{len(faq_urls)}")
        add(furl, title=q, source="FAQ", guide="", tags=topics,
            content_focus=focus_for(q, topics), last_updated=updated)

    # ---- 5. LibCal pages: fetch titles -------------------------------------
    for key, row in rows.items():
        if row["source"] == "LibCal":
            r = http.get(row["url"])
            if r is not None and r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                t = soup.title.get_text(" ", strip=True) if soup.title else row["title"]
                row["title"] = t.split(" - ")[0] or row["title"]
            row["content_focus"] = focus_for(row["title"], row["url"])


def clean_title(title: str, url: str) -> str:
    """
    Collapse whitespace and drop the "- LibCal - <institution>" suffix LibCal adds.

    Args:
        title: Page title as found.
        url: The page's address, used to name untitled LibCal pages.

    Returns:
        A readable title ("Library Hours" for an untitled /hours page).
    """
    inst = re.escape(INSTITUTION.institution_name)
    t = re.sub(r"\s+", " ", title or "").strip()
    t = re.sub(rf"\s*-\s*LibCal\s*-\s*{inst}\s*$", "", t).strip(" -")
    if t in ("", "LibCal", f"LibCal - {INSTITUTION.institution_name}"):
        path = urlparse(url).path.strip("/")
        t = {"hours": "Library Hours", "spaces": "Study Room Booking"}.get(path, path or url)
    return t


def refine(row):
    """
    Tidy titles and give every row a specific content focus.

    Also notes that one-time LibCal event pages will go out of date.

    Args:
        row: One site-map row (dict of COLS values); changed in place.
    """
    row["title"] = clean_title(row.get("title", ""), row["url"])
    if row.get("content_focus") in ("", "General", None):
        focus = focus_for(row["title"], row.get("guide", ""), row.get("tags", ""), row["url"])
        if focus == "General" and row.get("source") in ("Research guide", "Class page") and row.get("tags"):
            focus = "Subject & Topic Guides"
        row["content_focus"] = focus
    if row.get("source") == "LibCal" and "/event/" in row["url"] and not row.get("note"):
        row["note"] = "One-time event page; content will go out of date"


def compare_and_write(rows):
    """
    Label every site row against what the kiosk already has, then write the outputs.

    status is "new" (kiosk doesn't have it), "updated since last ingest" (the
    page's Last Updated date is after the kiosk's copy) or "already ingested".
    Kiosk pages missing from the site go to site_map/not_found_on_site.csv.

    Args:
        rows: canonical URL -> site-map row, from crawl_site() or the existing CSV.
            Each row is tidied (refine()) and given its "status" in place.

    Writes site_map/library_site_map.csv and site_map/not_found_on_site.csv;
    nothing is returned.
    """
    for row in rows.values():
        refine(row)
    have, db_entries = load_existing()

    # A kiosk URL matches a site row by its own URL or by the row's alternate address
    def kiosk_match(row):
        """
        Find the kiosk's copy of this row's page.

        Args:
            row: One site-map row; its "url", "also_known_as" and (for a
                guide's /home page) the guide root address are tried.

        Returns:
            The kiosk's canonical URL for this row's page, or None if the kiosk lacks it.
        """
        candidates = [row["url"], row.get("also_known_as", "")]
        if urlparse(row["url"]).path.lower().rstrip("/").endswith("/home"):
            candidates.append(guide_root(row["url"]))     # /AAPI/home is also served at /AAPI
        for u in candidates:
            if u and canon(u) in have:
                return canon(u)
        return None

    matched = set()
    for row in rows.values():
        k = kiosk_match(row)
        if k is None:
            row["status"] = "new"
            continue
        matched.add(k)
        upd, crawled = parse_date(row.get("last_updated", "")), have[k]
        row["status"] = "updated since last ingest" if (upd and crawled and upd.date() > crawled.date()) \
            else "already ingested"

    # Kiosk pages not found on the site. A guide root (e.g. /AAPI) whose guide still
    # exists under another page address counts as found.
    live_roots = {guide_root(r["url"]) for r in rows.values()} - {""}
    missing = []
    for u in have:
        if u in matched or urlparse(u).netloc not in (GUIDES_HOST, FAQ_HOST, CAL_HOST):
            continue
        if u == guide_root(u) and u in live_roots:
            continue
        missing.append(u)

    order = {"new": 0, "updated since last ingest": 1, "already ingested": 2}
    out = OUT_DIR / "library_site_map.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        for row in sorted(rows.values(), key=lambda r: (order.get(r["status"], 3), r["source"], r["title"].lower())):
            w.writerow({c: row.get(c, "") for c in COLS})
    with open(OUT_DIR / "not_found_on_site.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["url", "note"])
        for u in sorted(missing):
            w.writerow([u, "In kiosk data but not in the current site map (removed or renamed)"])

    counts = {}
    for row in rows.values():
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    log(f"Wrote {len(rows)} URLs to {out}")
    log(f"Status: {counts}; kiosk pages not on site: {len(missing)} "
        f"(plus {len(db_entries)} database entries/links from the A-Z list)")


def main():
    """Command-line entry point: crawl (or reload) the site map, compare, write CSVs."""
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-csv", action="store_true",
                    help="reuse site_map/library_site_map.csv instead of re-crawling (re-runs the comparison)")
    ap.add_argument("--add-guide", action="append", default=[], metavar="URL",
                    help="crawl one more guide (with --from-csv: added to the existing map)")
    args = ap.parse_args()

    OUT_DIR.mkdir(exist_ok=True)
    http = PoliteClient()
    rows = {}

    def add(url, **kw):
        """Record a site-map row; the first time a page is seen wins (menus repeat links)."""
        key = canon(url)
        if key not in rows:
            rows[key] = {"url": url, **kw}

    if args.from_csv:
        for row in csv.DictReader(open(OUT_DIR / "library_site_map.csv")):
            if row.get("note", "").startswith("HTTP"):
                continue    # failed fetch from the earlier run; retried via --add-guide
            rows[canon(row["url"])] = row
        log(f"Loaded {len(rows)} URLs from the existing map")
    else:
        crawl_site(http, add, rows)
    for gurl in args.add_guide:
        crawl_guide(http, gurl, add, "+", "+")
    compare_and_write(rows)


if __name__ == "__main__":
    sys.exit(main())
