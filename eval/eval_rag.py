#!/usr/bin/env python3
"""
Measure the kiosk's retrieval (and optionally answer speed) on eval/eval_set.jsonl.

Settings are taken from .env, overridden by KEY=VALUE arguments, so any
configuration can be tested without editing .env:

    python eval/eval_rag.py --name baseline
    python eval/eval_rag.py --name v2-rerank LANCEDB_STORAGE_PATH=./lancedb_v2/nomic \
        EMBED_QUERY_PREFIX="search_query:" RERANKER_MODEL=BAAI/bge-reranker-v2-m3 \
        NUM_QUERY_VARIATIONS=1 HOURS_ROUTING=true
    python eval/eval_rag.py --name v2-rerank --answers ...   # also time full answers
    python eval/eval_rag.py --name es-v1 --set eval/eval_set_es.jsonl --lang es --answers
                                    # Spanish: translate each question, search in English

Metrics (questions with a gold page):
  hit@1 / hit@3 / hit@5  share of questions whose answer page is among the first k
                         distinct pages the LLM would see
  MRR                    mean reciprocal rank of the first correct page
Off-topic questions (no gold page): "rejected" = the LLM was given no context.

Results are written to eval/results/<name>.json. Nothing is logged to the
analytics database.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

APP_DIR = Path(__file__).resolve().parent.parent


def norm(url: str) -> str:
    """
    Canonical form of a page address for comparing with the test set's gold pages.

    Args:
        url: Any page address.

    Returns:
        The canonical address; a guide's /home page and its bare address count as the same page.
    """
    from map_library_site import canon
    u = canon(url)
    p = urlparse(u)
    from institution import INSTITUTION
    if p.netloc == INSTITUTION.guides_host and p.path.endswith("/home") and p.path.count("/") == 2:
        u = u[: -len("/home")]
    return u


def main():
    """Run every question in eval/eval_set.jsonl through LlamaIndexRAGAdapter.retrieve()
    (and, with --answers, the full streamed answer), then score and save the results."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--answers", action="store_true", help="also generate answers and time them")
    ap.add_argument("--set", default="eval/eval_set.jsonl", help="question file (relative to the app folder)")
    ap.add_argument("--lang", default="en", choices=["en", "es"],
                    help="es = translate each question to English before searching, answer in Spanish")
    ap.add_argument("overrides", nargs="*", help="KEY=VALUE settings")
    args = ap.parse_args()

    os.chdir(APP_DIR)
    sys.path.insert(0, str(APP_DIR))
    # Settings must be in the environment before llamaindex_rag is imported: it reads
    # them at import time, and load_dotenv() never overrides variables already set
    for kv in args.overrides:
        k, _, v = kv.partition("=")
        os.environ[k] = v
    import logging
    logging.disable(logging.INFO)
    from llamaindex_rag import LlamaIndexRAGAdapter  # reads settings at import

    qs = [json.loads(l) for l in open(APP_DIR / args.set)]
    rag = LlamaIndexRAGAdapter()
    rag.db.log_query = lambda *a, **k: None      # keep evaluation out of analytics
    rag.db.log_error = lambda *a, **k: None
    rag.retrieve("warm up")

    rows = []
    for item in qs:
        gold = {norm(g) for g in item["gold"]}
        t = time.time()
        # Spanish: the same translation step the kiosk runs, timed as part of the search
        search_q = rag.translate_to_english(item["q"]) if args.lang == "es" else item["q"]
        translate_s = time.time() - t
        nodes = rag.retrieve(search_q)
        retr_s = time.time() - t
        urls = []
        for n in nodes:
            u = norm(n.node.metadata.get("url", ""))
            if u not in urls:
                urls.append(u)
        # rank = position of the first correct page among distinct pages (None = not found)
        rank = next((i + 1 for i, u in enumerate(urls) if u in gold), None)
        row = {"q": item["q"], "kind": item["kind"], "gold": sorted(gold), "retrieved": urls[:5],
               "rank": rank, "n_context": len(nodes), "retrieve_s": round(retr_s, 3),
               **({"translated": search_q, "translate_s": round(translate_s, 3)} if args.lang == "es" else {}),
               "context_chars": sum(len(n.node.get_content(metadata_mode="llm")) for n in nodes),
               "top_score": round(max((n.score or 0) for n in nodes), 3) if nodes else None}
        if args.answers:
            t = time.time()
            a = rag.stream_query(item["q"], lang=args.lang); a.start(); first = time.time() - t
            text = "".join(a)
            row.update({"first_word_s": round(first, 2), "total_s": round(time.time() - t, 2), "answer": text})
        rows.append(row)

    answerable = [r for r in rows if r["gold"]]
    off = [r for r in rows if not r["gold"]]
    hit = lambda k: sum(1 for r in answerable if r["rank"] and r["rank"] <= k) / len(answerable)
    summary = {
        "name": args.name, "settings": args.overrides + [f"--set {args.set}", f"--lang {args.lang}"],
        "questions": len(rows),
        "hit@1": round(hit(1), 3), "hit@3": round(hit(3), 3), "hit@5": round(hit(5), 3),
        "MRR": round(sum(1 / r["rank"] for r in answerable if r["rank"]) / len(answerable), 3),
        "offtopic_rejected": f"{sum(1 for r in off if r['n_context'] == 0)}/{len(off)}",
        "avg_retrieve_s": round(sum(r["retrieve_s"] for r in rows) / len(rows), 2),
        "avg_context_chars": round(sum(r["context_chars"] for r in rows) / len(rows)),
    }
    if args.lang == "es":
        summary["avg_translate_s"] = round(sum(r["translate_s"] for r in rows) / len(rows), 2)
    if args.answers:
        summary["avg_first_word_s"] = round(sum(r["first_word_s"] for r in rows) / len(rows), 2)
        summary["avg_total_s"] = round(sum(r["total_s"] for r in rows) / len(rows), 2)
    by_kind = {}
    for r in answerable:
        k = r["kind"].replace("generated-", "gen-")
        by_kind.setdefault(k, []).append(1 if r["rank"] and r["rank"] <= 3 else 0)
    summary["hit@3_by_kind"] = {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_kind.items())}

    out = APP_DIR / "eval" / "results"
    out.mkdir(exist_ok=True)
    json.dump({"summary": summary, "rows": rows}, open(out / f"{args.name}.json", "w"), indent=1)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
