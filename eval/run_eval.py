"""Retrieval eval harness (PRD §6, M2).

Seeds a small fixed (query -> expected notes) eval set, then compares precision@k of the rankers
(relevance gate off)
  - hybrid RRF (vector + keyword)
  - keyword-only (FTS5 BM25)
  - vector-only (sqlite-vec cosine)

and reports, for the hybrid search as configured: recall with the relevance gate on and off (the
difference is what the gate drops), MRR (ranking quality, gate off), the average number of results
and how many no-answer queries return nothing. A set with "duplicates" (labelled note pairs) also
gets the save_memory duplicate check scored at a range of thresholds.

Run with: python -m eval.run_eval [path/to/eval_set.json] [--model small|large] [--sweep]
  eval/eval_set.json        generic notes (default)
  eval/eval_set_mixed.json  mixed Polish/English notes with no-answer queries
  eval/eval_set_agent.json  English agent memories with no-answer queries and duplicate pairs
--model large is the default server model, the one the bge thresholds are set for (slower).
--sweep grids RRF_K, RETRIEVAL_MIN_SIMILARITY and RETRIEVAL_RELATIVE_GAP over one seeded database.
A set with "expect_hybrid_best": false gets a warning instead of the hybrid >= single-ranker assert.
A private set in the same format works too; keep it out of the repository.
"""
import argparse
import functools
import itertools
import json
import math
import statistics
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

EVAL_SET_PATH = Path(__file__).resolve().parent / "eval_set.json"
MODELS = {"small": ("BAAI/bge-small-en-v1.5", "384"), "large": ("BAAI/bge-large-en-v1.5", "1024")}

if __name__ == "__main__":  # the model is read from the environment when app is imported
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", nargs="?", type=Path, default=EVAL_SET_PATH)
    parser.add_argument("--model", choices=MODELS, help="default: EMBEDDING_MODEL if set, else small")
    parser.add_argument("--sweep", action="store_true", help="grid the fusion and gate settings")
    ARGS = parser.parse_args()
    if ARGS.model:
        os.environ["EMBEDDING_MODEL"], os.environ["EMBEDDING_DIM"] = MODELS[ARGS.model]
os.environ.setdefault("EMBEDDING_MODEL", MODELS["small"][0])
os.environ.setdefault("EMBEDDING_DIM", MODELS["small"][1])
os.environ.setdefault("DB_PATH", "./data/eval.db")

from app import db, retrieval  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import cursor, get_conn  # noqa: E402
from app.embeddings import embed_document  # noqa: E402
from app.retrieval import _duplicate_min_similarity, _keyword_candidates, _vector_candidates, search  # noqa: E402
from eval.metrics import duplicate_scores, precision_at_k, recall, reciprocal_rank  # noqa: E402

TOP_K = 5
SWEEP = {"RRF_K": ["10", "30", "60", "100"],
         "RETRIEVAL_MIN_SIMILARITY": ["0.35", "0.45", "0.55"],
         "RETRIEVAL_RELATIVE_GAP": ["0.1", "0.2", "0.3"]}

# Queries repeat across the sweep and between gated and ungated searches; embed each once.
retrieval.embed_query = functools.lru_cache(maxsize=None)(retrieval.embed_query)


def seed(eval_set: dict) -> None:
    db.reset_db_for_tests(get_settings().db_path)
    now = datetime.now(timezone.utc)

    for i, note in enumerate(eval_set["notes"]):
        created_at = (now - timedelta(days=len(eval_set["notes"]) - i)).isoformat()
        vector = embed_document(note["content"])
        with cursor() as cur:
            cur.execute(
                "INSERT INTO notes (id, content, category, source, created_at, updated_at) "
                "VALUES (?, ?, ?, 'eval', ?, ?)",
                (note["id"], note["content"], note["category"], created_at, created_at),
            )
            cur.execute("INSERT INTO notes_fts (note_id, content) VALUES (?, ?)", (note["id"], note["content"]))
            cur.execute(
                "INSERT INTO note_vectors (note_id, embedding) VALUES (?, ?)",
                (note["id"], json.dumps(vector)),
            )


def avg(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def evaluate(eval_set: dict) -> dict:
    """Hybrid search with the current settings over every query."""
    gated_recall, all_recall, rr, returned, set_precisions = [], [], [], [], []
    no_answer = no_answer_empty = 0
    for q in eval_set["queries"]:
        expected = set(q["expected_ids"])
        gated = [n["id"] for n in search(q["query"], top_k=TOP_K)]
        returned.append(len(gated))
        if not expected:
            no_answer += 1
            no_answer_empty += not gated
            continue
        ungated = [n["id"] for n in search(q["query"], top_k=TOP_K, gate=False)]
        gated_recall.append(recall(gated, expected))
        all_recall.append(recall(ungated, expected))
        rr.append(reciprocal_rank(ungated, expected))
        set_precisions.append(len(expected & set(gated)) / len(gated) if gated else 0.0)
    return {"recall": avg(gated_recall), "recall_ungated": avg(all_recall), "mrr": avg(rr),
            "precision": avg(set_precisions), "returned": avg(returned),
            "no_answer_empty": no_answer_empty, "no_answer": no_answer}


def compare_rankers(eval_set: dict) -> dict[str, float]:
    """Print precision@k per query and ranker; return the averages."""
    conn = get_conn()
    scores = {"hybrid": [], "keyword": [], "vector": []}
    print(f"{'query':<55} {'hybrid':>8} {'keyword':>8} {'vector':>8}")
    print("-" * 82)
    for q in eval_set["queries"]:
        expected = set(q["expected_ids"])
        # Ungated, like the other two: precision@k counts the slots the gate leaves empty as misses.
        row = {"hybrid": [n["id"] for n in search(q["query"], top_k=TOP_K, gate=False)],
               "keyword": _keyword_candidates(conn, q["query"], TOP_K),
               "vector": _vector_candidates(conn, q["query"], TOP_K)}
        for name, ids in row.items():
            scores[name].append(precision_at_k(ids, expected, TOP_K))
        print(f"{q['query'][:53]:<55} " + " ".join(f"{scores[n][-1]:>8.2f}" for n in scores))
    print("-" * 82)
    print(f"{'AVERAGE':<55} " + " ".join(f"{avg(scores[n]):>8.2f}" for n in scores))
    return {name: avg(values) for name, values in scores.items()}


def report(m: dict) -> None:
    gate = "on" if get_settings().retrieval_gate else "off"
    print(f"hybrid (relevance gate {gate}): recall@{TOP_K} {m['recall']:.3f} (ungated {m['recall_ungated']:.3f})   "
          f"MRR {m['mrr']:.3f}   precision of returned results {m['precision']:.3f}   "
          f"avg results {m['returned']:.2f}")
    if m["no_answer"]:
        print(f"queries without a relevant note: {m['no_answer_empty']}/{m['no_answer']} returned nothing")


def sweep(eval_set: dict) -> None:
    print()
    print(f"{'rrf_k':>6} {'min_sim':>8} {'gap':>5}  {'recall':>7} {'ungated':>8} {'MRR':>6} "
          f"{'prec':>6} {'avg n':>6} {'no-answer empty':>16}")
    saved = {name: os.environ.get(name) for name in SWEEP}
    try:
        for values in itertools.product(*SWEEP.values()):
            os.environ.update(zip(SWEEP, values))
            get_settings.cache_clear()
            m = evaluate(eval_set)
            print(f"{values[0]:>6} {values[1]:>8} {values[2]:>5}  {m['recall']:>7.3f} {m['recall_ungated']:>8.3f} "
                  f"{m['mrr']:>6.3f} {m['precision']:>6.3f} {m['returned']:>6.2f} "
                  f"{m['no_answer_empty']:>8}/{m['no_answer']}")
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))


def duplicates(pairs: list[dict]) -> None:
    """Score the save_memory duplicate check (document-to-document cosine) on labelled pairs."""
    scored = [(_cosine(embed_document(p["a"]), embed_document(p["b"])), p["same"]) for p in pairs]
    same = [s for s, is_same in scored if is_same]
    different = [s for s, is_same in scored if not is_same]
    current = _duplicate_min_similarity(get_settings())
    print()
    print(f"duplicate pairs: {len(same)} same fact, {len(different)} different   "
          f"lowest same {min(same):.3f}   highest different {max(different):.3f}")
    for label, scores in (("same", same), ("different", different)):
        q = statistics.quantiles(scores, n=4)
        print(f"{label:>9}: min {min(scores):.3f}  q1 {q[0]:.3f}  median {q[1]:.3f}  q3 {q[2]:.3f}  max {max(scores):.3f}")
    print(f"{'threshold':>10} {'precision':>10} {'recall':>7}")
    for t in sorted({0.75, 0.78, 0.80, 0.82, 0.85, 0.88, 0.90} | {current}):
        p, r = duplicate_scores(scored, t)
        print(f"{t:>10.2f} {p:>10.3f} {r:>7.3f}" + ("   <- DUPLICATE_MIN_SIMILARITY" if t == current else ""))


def run(path: Path = EVAL_SET_PATH, do_sweep: bool = False) -> None:
    eval_set = json.loads(path.read_text())
    print(f"{path.name}, {get_settings().embedding_model}")
    seed(eval_set)
    p = compare_rankers(eval_set)
    print()
    report(evaluate(eval_set))
    if eval_set.get("duplicates"):
        duplicates(eval_set["duplicates"])
    if do_sweep:
        sweep(eval_set)
    print()  # checked last, so a failing set still prints everything above
    if eval_set.get("expect_hybrid_best", True):
        assert p["hybrid"] >= p["keyword"], "hybrid should beat or match keyword-only on average"
        assert p["hybrid"] >= p["vector"], "hybrid should beat or match vector-only on average"
        print(f"PASS: hybrid RRF >= keyword-only and >= vector-only on precision@{TOP_K}")
    elif p["hybrid"] < max(p["keyword"], p["vector"]):
        print(f"WARNING: hybrid RRF is below keyword-only or vector-only on precision@{TOP_K} (known for this set)")


if __name__ == "__main__":
    run(ARGS.path, ARGS.sweep)
