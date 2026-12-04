#!/usr/bin/env python3
"""
Build a Search Index from the Site Cache
----------------------------------------
Turns site_cache/pages.jsonl (from crawl_to_cache.py) into a new LanceDB
index, using structure-aware chunks:

  - Research-guide pages: one chunk per content box ("Page > Box heading"),
    small neighbouring boxes merged, long boxes split at ~300 tokens.
  - FAQs: one chunk per question and answer.
  - Hours: the week's hours table as one chunk, one line per service.
  - Databases: one chunk per database, plus an overview of the A-Z list.
  - library_docs/*.md: the hand-written guides, split by "##" headings;
    library_docs/databases_supplement.md enriches matching database entries and
    adds databases that are missing from the website's A-Z list. (The folder is
    library_docs_dir in institution.json.)

Every chunk starts with its page title and section heading, so the chunk
makes sense on its own to the embedding model, BM25 and the LLM.

The index is written to a new directory and never touches the live one;
point the kiosk at it with LANCEDB_STORAGE_PATH (plus the matching
EMBEDDING_MODEL / EMBED_*_PREFIX settings) once it tests better.
nightly_refresh.py does this automatically after testing the new index.
Settings used are recorded in <out>/BUILD_INFO.json (read by --update-url and
by the nightly refresh, so rebuilds always match the live index).

Usage:
    # the live configuration (Nov 2026):
    python build_index.py --out lancedb_v2/egemma --embed embeddinggemma \
        --doc-prefix "title: none | text:"
    python build_index.py --out lancedb_v2/nomic --embed nomic-embed-text \
        --doc-prefix "search_document:"
    python build_index.py ... --tags          # add AI keyword lines (cached per page)
    python build_index.py ... --dry-run       # chunk statistics only
    python build_index.py --out lancedb_v2/egemma --update-url <hours_url from institution.json>
                                              # replace one page's chunks in place
"""

import argparse
import json
import logging
import re
import shutil
from datetime import datetime
from pathlib import Path

from institution import INSTITUTION

APP_DIR = Path(__file__).resolve().parent
CACHE = APP_DIR / "site_cache" / "pages.jsonl"
TAG_CACHE = APP_DIR / "site_cache" / "tags.json"
TABLE = "library_resources"
# Chunk size: ~300 tokens suits short, fact-like library content (hours, policies,
# FAQ answers) better than the old 512; overlap keeps a sentence that straddles a
# split readable in both halves.
TARGET_TOKENS = 300
OVERLAP_TOKENS = 40
MIN_WORDS = 8          # sections shorter than this are dropped (empty boxes, lone links)
MERGE_BELOW_WORDS = 60  # sections shorter than this are merged with neighbours

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger("BuildIndex")


def clean_title(rec):
    """Readable page title: the site map's "Guide: Page" title, else the browser title."""
    t = rec.get("map_title") or rec.get("title") or rec["url"]
    return re.sub(r"\s+", " ", t).strip()


def split_long(text, splitter):
    """Split text with the sentence splitter, or return it whole when splitter is None."""
    return splitter.split_text(text) if splitter else [text]


def guide_chunks(rec, splitter, count_tokens):
    """
    Turn a guide page's content boxes into (header, body) chunks.

    Boxes of MERGE_BELOW_WORDS words or more become their own chunk (split if
    over TARGET_TOKENS); runs of smaller boxes are merged until they approach the
    target size, so a page of many tiny boxes doesn't yield many tiny chunks.

    Args:
        rec: Cached page record with "sections" [{heading, text}].
        splitter: SentenceSplitter used for oversized sections.
        count_tokens: Function returning a text's token count.

    Returns:
        [(header, body)], header being "Page title > Box heading(s)".
    """
    page = clean_title(rec)
    out, buf_heads, buf_text = [], [], []

    def flush():
        """Emit the buffered boxes as one chunk (or several, if too long)."""
        if buf_text:
            heading = " / ".join(h for h in buf_heads if h)
            body = "\n\n".join(buf_text)
            for piece in split_long(body, splitter if count_tokens(body) > TARGET_TOKENS else None):
                out.append((heading, piece))
        buf_heads.clear(); buf_text.clear()

    for s in rec.get("sections") or []:
        text = s["text"].strip()
        words = len(text.split())
        if words < MIN_WORDS:
            continue
        if words >= MERGE_BELOW_WORDS:
            flush()
            buf_heads.append(s["heading"]); buf_text.append(text)
            flush()
        else:
            buf_heads.append(s["heading"]); buf_text.append(text)
            if count_tokens("\n\n".join(buf_text)) > TARGET_TOKENS * 0.8:
                flush()
    flush()
    return [(f"{page} > {h}" if h else page, body) for h, body in out]


def page_docs(rec, splitter, count_tokens):
    """
    Yield (text, metadata) chunks for one cached page, by page kind.

    Every chunk's text starts with a header line (page title, or "Page > Section")
    so it makes sense on its own to the embedding model, BM25 and the LLM.
    metadata always has url, title, section, content_type ("faq", "hours_schedule",
    "database_list", "database_entry" or "webpage"), category, source, guide,
    last_updated, crawl_time and content_focus; the kiosk's routing and the
    reranker's database-name match rely on content_type.

    Args:
        rec: Cached page record from site_cache/pages.jsonl; its "kind" ("faq",
            "hours", "az" or anything else for a guide/web page) picks the chunking.
        splitter: SentenceSplitter used for over-long text.
        count_tokens: Function returning a text's token count.

    Yields:
        (chunk text, metadata) pairs. An FAQ with no answer yields nothing; the
        A-Z list yields one overview chunk plus one chunk per database.
    """
    base = {"url": rec["url"], "title": clean_title(rec), "source": rec.get("source", ""),
            "guide": rec.get("guide", ""), "last_updated": rec.get("last_updated", ""),
            "crawl_time": rec.get("fetched_at", ""), "content_focus": rec.get("content_focus", "")}
    kind = rec["kind"]
    if kind == "faq":
        if not rec.get("answer"):
            return
        q = rec["question"].strip()
        body = f"Question: {q}\nAnswer: {rec['answer'].strip()}"
        if rec.get("topics"):
            body += f"\nTopics: {rec['topics']}"
        for piece in split_long(body, splitter if count_tokens(body) > 450 else None):
            yield f"{q}\n{piece}", {**base, "title": q, "section": "", "content_type": "faq",
                                    "category": "library_faq"}
    elif kind == "hours":
        rows = rec.get("hours_rows") or []
        if rows and len(rows) > 1:
            days = [re.sub(r"\s+", " ", d) for d in rows[0][1:]]
            days = [re.sub(r"^(\w{3}) (\d+) (\w+)$", r"\3 \1 \2", d) for d in days]  # "Nov 02 Monday" -> "Monday Nov 02"
            lines = []
            for r in rows[1:]:
                if len(r) == len(rows[0]):
                    lines.append(f"{r[0]}: " + "; ".join(f"{d}: {h}" for d, h in zip(days, r[1:])))
            span = f"{days[0]} to {days[-1]}" if days else ""
            body = (f"{INSTITUTION.library_name} hours for the week of {span} "
                    f"(from the library hours calendar, updated {rec.get('fetched_at', '')[:10]}).\n"
                    + "\n".join(lines)
                    + f"\nFor other weeks see {INSTITUTION.hours_url}")
        else:
            body = "\n".join(s["text"] for s in rec.get("sections") or [])
        yield f"Library Hours\n{body}", {**base, "title": "Library Hours", "section": "",
                                          "content_type": "hours_schedule", "category": "library_info"}
    elif kind == "az":
        dbs = rec.get("databases") or []
        # Overview only (each database has its own chunk); listing all names made this
        # one chunk ~1,200 tokens, which slows any answer that retrieves it
        yield (f"A-Z list of library databases\n{INSTITUTION.library_name} gives {INSTITUTION.institution_name} "
               f"students, faculty and staff access to {len(dbs)} research databases. The complete A-Z list, "
               f"with descriptions and subject filters, is at {INSTITUTION.databases_url}",
               {**base, "title": "A-Z Databases", "section": "", "content_type": "database_list",
                "category": "academic"})
        from map_library_site import canon
        extra = supplement_entries()
        for d in dbs:
            body = f"Library Database: {d['name']}"
            if d.get("desc"):
                body += f"\nDescription: {d['desc']}"
            more = extra.get(canon(d.get("href", "")))
            if more and more[1] and more[1][:80] not in (d.get("desc") or ""):
                body += f"\nMore about it: {more[1]}"
            body += f"\nAccess this database at: {d['href']}" if d.get("href") else ""
            body += f"\nThis database is available through {INSTITUTION.full_name.replace(', ', ' at ')}."
            yield (f"{d['name']} (library database)\n{body}",
                   {**base, "url": d.get("href") or rec["url"], "title": f"{d['name']} — Library Database",
                    "section": "", "content_type": "database_entry", "category": "academic",
                    "source": "Database"})
    else:
        for header, body in guide_chunks(rec, splitter, count_tokens):
            section = header.split(" > ", 1)[1] if " > " in header else ""
            yield f"{header}\n{body}", {**base, "section": section, "content_type": "webpage",
                                        "category": "class_page" if rec.get("source") == "Class page" else "general"}


# Hand-written guides added to the index (library_docs_dir in institution.json)
DOCS_DIR = APP_DIR / INSTITUTION.library_docs_dir
SUPPLEMENT = "databases_supplement.md"   # one "## Name ... **Access:** URL" section per database
# A link to the library's own website (any of its hosts), used to cite a guide section
LIBRARY_LINK = re.compile(r"https?://(?:" + "|".join(
    re.escape(h) for h in (INSTITUTION.guides_host, INSTITUTION.faq_host, INSTITUTION.calendar_host) if h
) + r")\S*")


def _md_sections(path):
    """
    Split a markdown file into its "##" sections.

    Text before the first ## is its own section (with heading '').

    Args:
        path: Path of the markdown file.

    Returns:
        [(H1 title, '## heading', body)]. The title is the file's "# " line, or
        the file name with underscores as spaces; sections of fewer than 5 words
        (after removing "# " lines and "---" rules) are dropped.
    """
    text = path.read_text(encoding="utf-8")
    m = re.search(r"^# (.+)$", text, re.M)
    title = m.group(1).strip() if m else path.stem.replace("_", " ")
    parts = re.split(r"^## (.+)$", text, flags=re.M)
    sections = [("", parts[0])] + [(parts[i].strip(), parts[i + 1]) for i in range(1, len(parts), 2)]
    out = []
    for heading, body in sections:
        body = re.sub(r"^# .+$", "", body, flags=re.M)
        body = re.sub(r"^\s*---\s*$", "", body, flags=re.M).strip()
        if len(body.split()) >= 5:
            out.append((title, heading, body))
    return out


def supplement_entries():
    """
    Read the database entries in DOCS_DIR/databases_supplement.md.

    Returns:
        {canonical access URL: (name, description, access URL as written)}.
        Sections without a "**Access:** URL" line are skipped; the dict is
        empty if the file doesn't exist.
    """
    from map_library_site import canon
    path = DOCS_DIR / SUPPLEMENT
    out = {}
    if path.exists():
        for _, name, body in _md_sections(path):
            m = re.search(r"\*\*Access:\*\*\s*(\S+)", body)
            if name and m:
                desc = re.sub(r"\*\*Access:\*\*\s*\S+", "", body).strip()
                out[canon(m.group(1))] = (name, desc, m.group(1))
    return out


def local_doc_chunks(splitter, count_tokens, az_urls):
    """
    Chunks from the hand-written guides in DOCS_DIR.

    Every file is split by "##" headings. The database supplement contributes only
    databases that are not already on the website's A-Z list (entries that are on it
    absorb the supplement text in page_docs instead).

    Args:
        splitter: Sentence splitter for sections longer than TARGET_TOKENS.
        count_tokens: Function giving a text's length in tokens.
        az_urls: Canonical access URLs of the databases on the website's A-Z list.

    Yields:
        (chunk text, metadata) pairs.
    """
    if not DOCS_DIR.exists():
        return
    for path in sorted(DOCS_DIR.glob("*.md")):
        if path.name.lower() == "readme.md":
            continue   # explains the folder; not library content
        mtime = datetime.fromtimestamp(path.stat().st_mtime).isoformat()
        base = {"source": f"Library guide ({DOCS_DIR.name}/)", "guide": "", "last_updated": mtime[:10],
                "crawl_time": mtime, "content_focus": "Databases & eResources"}
        if path.name == SUPPLEMENT:
            from map_library_site import canon
            for curl, (name, desc, url) in supplement_entries().items():
                if curl in az_urls:
                    continue
                body = (f"Library Database: {name}\nDescription: {desc}\nAccess this database at: {url}\n"
                        f"This database is available through {INSTITUTION.full_name.replace(', ', ' at ')}.")
                yield (f"{name} (library database)\n{body}",
                       {**base, "url": url, "title": f"{name} — Library Database", "section": "",
                        "content_type": "database_entry", "category": "academic"})
            continue
        for title, heading, body in _md_sections(path):
            header = f"{title} > {heading}" if heading else title
            for piece in split_long(body, splitter if count_tokens(body) > TARGET_TOKENS else None):
                # Cite the first library link in the section, if any (the file itself has no web address)
                link = LIBRARY_LINK.search(piece)
                url = link.group(0).rstrip(").,") if link else ""
                if path.name == "database_catalog.md":
                    url = INSTITUTION.databases_url   # a list of many databases: cite the A-Z list
                yield (f"{header}\n{piece}",
                       {**base, "url": url, "title": header,
                        "section": heading, "content_type": "local_guide", "category": "general"})


def load_cache():
    """Latest cached record per page (later fetches win; removed pages are dropped)."""
    from crawl_to_cache import load_cache as latest
    return list(latest().values())


def add_tags(docs, recs):
    """
    Insert one line of AI keywords after each chunk's header.

    One LLM call per page (the model in LLAMAINDEX_LLM, via Ollama), cached in
    site_cache/tags.json so rebuilds don't repeat them.

    Optional (--tags). In the Nov 2026 evaluation this helped nomic-embed-text a
    little but hurt EmbeddingGemma, so the live index is built without it.

    Args:
        docs: (chunk text, metadata) pairs; chunks are grouped into pages by
            metadata "url".
        recs: The cached page records the chunks came from (not currently used).

    Returns:
        New list of (chunk text, metadata) pairs with a "Keywords: ..." line
        after the header line. Chunks whose page has no keywords (the LLM call
        failed) are left unchanged.
    """
    import os
    import ollama
    cache = json.loads(TAG_CACHE.read_text()) if TAG_CACHE.exists() else {}
    model = os.getenv("LLAMAINDEX_LLM", "gemma4:e4b-it-q4_K_M")
    sample = {}
    for text, meta in docs:
        sample.setdefault(meta["url"], (meta["title"], text[:1500]))
    todo = [u for u in sample if u not in cache]
    log.info(f"AI keywords: {len(sample) - len(todo)} cached, {len(todo)} to generate with {model}")
    for i, u in enumerate(todo, 1):
        title, text = sample[u]
        prompt = ("List 6-10 comma-separated keywords a student might type when looking for this "
                  "library page. Use everyday words, not the page's own jargon. Output only the keywords.\n\n"
                  f"Title: {title}\nText:\n{text}")
        try:
            r = ollama.chat(model=model, think=False, keep_alive=-1,
                            options={"temperature": 0, "num_predict": 60, "num_ctx": 8192},
                            messages=[{"role": "user", "content": prompt}])
            cache[u] = r["message"]["content"].strip().split("\n")[0]
        except Exception as e:
            log.warning(f"keywords failed for {u}: {e}")
            continue
        if i % 25 == 0:
            TAG_CACHE.write_text(json.dumps(cache, indent=1))
            log.info(f"  keywords {i}/{len(todo)}")
    TAG_CACHE.write_text(json.dumps(cache, indent=1))
    out = []
    for text, meta in docs:
        kw = cache.get(meta["url"])
        if kw:
            head, _, rest = text.partition("\n")
            text = f"{head}\nKeywords: {kw}\n{rest}"
        out.append((text, meta))
    return out


def update_pages(args):
    """
    Re-chunk and re-embed the given pages from the cache, replacing their old chunks in place.

    Settings (model, label, tags) are read from the index's BUILD_INFO.json so they always match.
    New chunks are added before the old ones are deleted. If the cache has no
    content for the pages, the index is left unchanged.

    Args:
        args: Parsed command line; uses args.out (the existing index directory)
            and args.update_url (the page URLs to replace).
    """
    from llama_index.core.node_parser import SentenceSplitter
    from llama_index.core.utils import get_tokenizer
    from llama_index.embeddings.ollama import OllamaEmbedding
    import lancedb
    from map_library_site import canon

    out = Path(args.out)
    info = json.loads((out / "BUILD_INFO.json").read_text())
    tok = get_tokenizer()
    count_tokens = lambda s: len(tok(s))
    splitter = SentenceSplitter(chunk_size=TARGET_TOKENS, chunk_overlap=OVERLAP_TOKENS)
    wanted = {canon(u) for u in args.update_url}
    recs = [r for r in load_cache() if canon(r["url"]) in wanted]
    docs = [d for r in recs for d in page_docs(r, splitter, count_tokens)]
    if info.get("tags"):
        docs = add_tags(docs, recs)
    if not docs:
        log.error(f"No cached content for {sorted(wanted)}; nothing changed")
        return
    embed = OllamaEmbedding(model_name=info["embed_model"], keep_alive=-1,
                            text_instruction=info.get("doc_prefix") or None)
    vectors = embed.get_text_embedding_batch([t for t, _ in docs])

    from llama_index.core.schema import TextNode
    from llama_index.vector_stores.lancedb import LanceDBVectorStore

    tbl = lancedb.connect(str(out)).open_table(TABLE)
    df = tbl.to_arrow().select(["id", "metadata"]).to_pandas()
    page_urls = wanted | {canon(r["url"]) for r in recs}
    old_ids = [i for i, m in zip(df["id"], df["metadata"]) if canon(m.get("url", "")) in page_urls]
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    nodes = []
    for n, ((text, meta), vec) in enumerate(zip(docs, vectors)):
        node = TextNode(text=text, metadata=meta, id_=f"{meta['url']}#u{stamp}-{n}", embedding=vec)
        node.excluded_embed_metadata_keys = list(meta.keys())
        nodes.append(node)
    # Let the vector store write the rows, so they carry the same serialized fields as a full build
    LanceDBVectorStore(uri=str(out), table_name=TABLE, mode="append").add(nodes)
    rows = nodes
    if old_ids:
        quoted = ", ".join("'" + str(i).replace("'", "''") + "'" for i in old_ids)
        tbl.delete(f"id IN ({quoted})")
    log.info(f"Replaced {len(old_ids)} old chunks with {len(rows)} new ones for {len(recs)} page(s) in {out}")


def main():
    """
    Command-line entry point: chunk the cache (+ DOCS_DIR), embed, and write a new index.

    With --update-url, hands off to update_pages() instead; with --dry-run,
    stops after logging chunk statistics. A full build replaces any existing
    directory at --out and writes BUILD_INFO.json there.

    Returns:
        None in every case (the --update-url path returns update_pages()'s
        None); failures surface as exceptions.
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="directory for the new LanceDB index")
    ap.add_argument("--embed", default="nomic-embed-text")
    ap.add_argument("--doc-prefix", default="", help='label added before each chunk, e.g. "search_document:"')
    ap.add_argument("--tags", action="store_true", help="add an AI keywords line to each chunk")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--update-url", action="append", default=[], metavar="URL",
                    help="replace just this page's chunks in the existing index at --out (repeatable)")
    args = ap.parse_args()
    if args.update_url:
        return update_pages(args)

    from llama_index.core.node_parser import SentenceSplitter
    from llama_index.core.utils import get_tokenizer
    tok = get_tokenizer()
    count_tokens = lambda s: len(tok(s))
    splitter = SentenceSplitter(chunk_size=TARGET_TOKENS, chunk_overlap=OVERLAP_TOKENS)

    recs = load_cache()
    docs = [d for r in recs for d in page_docs(r, splitter, count_tokens)]
    from map_library_site import canon
    az_urls = {canon(m["url"]) for _, m in docs if m["content_type"] == "database_entry"}
    local = list(local_doc_chunks(splitter, count_tokens, az_urls))
    log.info(f"{DOCS_DIR.name}/: {len(local)} chunks ({sum(1 for _, m in local if m['content_type'] == 'database_entry')} "
             f"databases not on the website's A-Z list)")
    docs += local
    if args.tags:
        docs = add_tags(docs, recs)
    sizes = sorted(count_tokens(t) for t, _ in docs)
    kinds = {}
    for _, m in docs:
        kinds[m["content_type"]] = kinds.get(m["content_type"], 0) + 1
    log.info(f"{len(recs)} pages -> {len(docs)} chunks {kinds}; tokens median {sizes[len(sizes)//2]}, "
             f"p90 {sizes[int(len(sizes)*.9)]}, max {sizes[-1]}")
    if args.dry_run:
        return

    from llama_index.core import Settings, StorageContext, VectorStoreIndex
    from llama_index.core.schema import TextNode
    from llama_index.embeddings.ollama import OllamaEmbedding
    from llama_index.vector_stores.lancedb import LanceDBVectorStore

    Settings.llm = None
    embed = OllamaEmbedding(model_name=args.embed, keep_alive=-1, text_instruction=args.doc_prefix or None,
                            embed_batch_size=32)
    nodes = []
    for i, (text, meta) in enumerate(docs):
        n = TextNode(text=text, metadata=meta, id_=f"{meta['url']}#{i}")
        n.excluded_embed_metadata_keys = list(meta.keys())   # embed the chunk text only
        nodes.append(n)

    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    store = LanceDBVectorStore(uri=str(out), table_name=TABLE, mode="overwrite")
    t0 = datetime.now()
    VectorStoreIndex(nodes, storage_context=StorageContext.from_defaults(vector_store=store),
                     embed_model=embed, show_progress=False)
    import lancedb
    import numpy as np
    tbl = lancedb.connect(str(out)).open_table(TABLE)
    v = np.array(tbl.to_arrow().select(["vector"]).to_pandas()["vector"].iloc[0])
    (out / "BUILD_INFO.json").write_text(json.dumps({
        "built": datetime.now().isoformat(), "embed_model": args.embed, "doc_prefix": args.doc_prefix,
        "tags": args.tags, "pages": len(recs), "chunks": tbl.count_rows(),
        "target_tokens": TARGET_TOKENS}, indent=1))
    log.info(f"Wrote {tbl.count_rows()} chunks to {out} in {(datetime.now()-t0).seconds}s "
             f"(vector norm {np.linalg.norm(v):.3f}; ~1.0 means distance ranking = cosine ranking)")


if __name__ == "__main__":
    main()
