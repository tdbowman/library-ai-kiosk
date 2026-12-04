#!/usr/bin/env python3
"""
Build the retrieval test set (eval/eval_set.jsonl).

Combines the hand-labelled questions in eval/hand_questions.jsonl with
questions written by the kiosk's LLM from a stratified sample of pages that
exist both in the current kiosk data and on the current website (so old and
new indexes can be compared fairly). Each generated question's gold page is
the page it was written from.

Usage:
    python eval/make_eval_set.py            # writes eval/eval_set.jsonl
"""

import csv
import json
import os
import random
import sys
from pathlib import Path

import lancedb
import ollama

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
from map_library_site import canon  # noqa: E402

HAND = APP_DIR / "eval" / "hand_questions.jsonl"
OUT = APP_DIR / "eval" / "eval_set.jsonl"
SAMPLE = {"faq": 15, "guide": 20, "database": 5}
MODEL = "gemma4:e4b-it-q4_K_M"

PROMPT = """You help test a university library's help kiosk.
Below is a page from the library website. Write ONE short question that a student
standing at the kiosk might ask, which this page answers.
Rules: use everyday words a student would use; do not copy the page title or
distinctive phrases from it; ask about something specific on the page.
Return only the question.

Page title: {title}
Page text:
{text}
"""


def main():
    """Write eval/eval_set.jsonl: hand questions + LLM questions for a fixed random sample."""
    random.seed(20261104)   # fixed, so re-running picks the same pages
    hand = [json.loads(l) for l in HAND.open()]
    used = {canon(g) for h in hand for g in h["gold"]}

    site = {canon(r["url"]) for r in csv.DictReader(open(APP_DIR / "site_map" / "library_site_map.csv"))}
    # Sample pages from the live index (LANCEDB_STORAGE_PATH in .env) that are also
    # on the current site map, so every question has a page that can still be found
    index_path = APP_DIR / os.getenv("LANCEDB_STORAGE_PATH", "./lancedb_v2/egemma")
    t = lancedb.connect(str(index_path)).open_table("library_resources")
    df = t.to_arrow().select(["text", "metadata"]).to_pandas()
    pages = {}
    for text, m in zip(df["text"], df["metadata"]):
        u = m.get("url", "")
        if not u or canon(u) in used:
            continue
        ctype = m.get("content_type", "")
        kind = "faq" if ctype == "faq" else "database" if ctype == "database_entry" else "guide"
        if kind != "database" and canon(u) not in site:
            continue          # page no longer on the website
        body = text.split("[Content]", 1)[-1].strip()
        if len(body.split()) < 25:
            continue
        pages.setdefault(u, (kind, m.get("title", ""), body))

    out = list(hand)
    for kind, n in SAMPLE.items():
        pool = sorted(u for u, v in pages.items() if v[0] == kind)
        for u in random.sample(pool, min(n, len(pool))):
            _, title, body = pages[u]
            r = ollama.chat(model=MODEL, think=False, keep_alive=-1,
                            options={"temperature": 0.3, "num_ctx": 8192, "num_predict": 60},
                            messages=[{"role": "user", "content": PROMPT.format(title=title, text=body[:2500])}])
            q = r["message"]["content"].strip().strip('"').split("\n")[0]
            out.append({"q": q, "gold": [u], "kind": f"generated-{kind}", "source_title": title})
            print(f"{kind:8} {q}  <- {title[:60]}")
    with OUT.open("w") as f:
        for row in out:
            f.write(json.dumps(row) + "\n")
    print(f"Wrote {len(out)} questions to {OUT}")


if __name__ == "__main__":
    main()
