"""
Compare saved evaluation results side by side.

    python eval/show.py baseline-answers final-answers nightly-live

Each name is a file eval/results/<name>.json written by eval/eval_rag.py.
Columns: right page ranked first / in top 3 / in top 5, MRR, off-topic questions
refused, average search time, average context characters sent to the LLM,
answer timing (if measured with --answers), and top-3 hits by question kind.
"""
import json, sys
from pathlib import Path
for n in sys.argv[1:]:
    s = json.load(open(Path(__file__).parent / "results" / f"{n}.json"))["summary"]
    print(f"{n:30} first {s['hit@1']:.0%}  top3 {s['hit@3']:.0%}  top5 {s['hit@5']:.0%}  MRR {s['MRR']:.2f}  "
          f"offtopic {s['offtopic_rejected']}  search {s['avg_retrieve_s']}s  ctx {s['avg_context_chars']}  "
          + (f"answer {s.get('avg_first_word_s')}/{s.get('avg_total_s')}s  " if 'avg_total_s' in s else "")
          + f"{s['hit@3_by_kind']}")
