"""
Measure and tune hybrid-search weights against real queries.

Prepare a judgement file (YAML or JSON), e.g. scripts/search_eval_queries.yaml:

    - query: ESS
      relevant: [ess_job_monitoring.docx]        # document names (or document ids)
    - query: jobs taking too much time
      relevant: [ess_job_monitoring.docx]

Then run (uses the configured destination DB and embedding model):

    python scripts/evaluate_search.py scripts/search_eval_queries.yaml           # current weights
    python scripts/evaluate_search.py scripts/search_eval_queries.yaml --grid    # try a weight grid
    python scripts/evaluate_search.py queries.yaml --grid --apply                # save the best weights

Reports MRR, Recall@1/3/10 and nDCG@10.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.core.container import Container  # noqa: E402


def evaluate(c: Container, judgements: list[dict], weights: dict | None = None) -> dict:
    if weights is not None:
        c.search.weights_provider = lambda: weights
    mrr = r1 = r3 = r10 = ndcg = 0.0
    for j in judgements:
        rel = {str(x).lower() for x in j["relevant"]}
        res = c.search.search_documents(j["query"], top_k=10)["results"]
        ranked = [(str(r["document_name"]).lower(), str(r["document_id"])) for r in res]
        hits = [i for i, (name, did) in enumerate(ranked) if name in rel or did in rel]
        if hits:
            mrr += 1 / (hits[0] + 1)
            r1 += hits[0] < 1
            r3 += hits[0] < 3
        r10 += len(hits) / max(1, len(rel))
        dcg = sum(1 / math.log2(i + 2) for i in hits)
        idcg = sum(1 / math.log2(i + 2) for i in range(min(len(rel), 10)))
        ndcg += dcg / idcg if idcg else 0
    n = max(1, len(judgements))
    return {"MRR": mrr / n, "R@1": r1 / n, "R@3": r3 / n, "R@10": r10 / n, "nDCG@10": ndcg / n}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("queries")
    ap.add_argument("--grid", action="store_true")
    ap.add_argument("--apply", action="store_true", help="store the best grid weights in APP_SETTINGS")
    args = ap.parse_args()
    text = Path(args.queries).read_text(encoding="utf-8")
    judgements = yaml.safe_load(text) if args.queries.endswith((".yaml", ".yml")) else json.loads(text)
    c = Container(get_settings())
    current = c.search_weights()
    base = evaluate(c, judgements, current)
    print("current", current, {k: round(v, 3) for k, v in base.items()})
    if not args.grid:
        return 0
    best = (base["MRR"] + base["nDCG@10"], current, base)
    steps = [0.0, 0.15, 0.25, 0.35, 0.45, 0.6]
    for s, k, a in itertools.product(steps, steps, steps):
        m = round(1 - s - k - a, 2)
        if m < 0:
            continue
        w = {"semantic": s, "keyword": k, "acronym": a, "metadata": m}
        r = evaluate(c, judgements, w)
        score = r["MRR"] + r["nDCG@10"]
        if score > best[0] + 1e-9:
            best = (score, w, r)
            print("better ", w, {k2: round(v, 3) for k2, v in r.items()})
    print("\nbest", best[1], {k: round(v, 3) for k, v in best[2].items()})
    if args.apply:
        c.repos.settings.set("search_weights", best[1], "evaluate_search")
        print("Saved to APP_SETTINGS (search_weights)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
