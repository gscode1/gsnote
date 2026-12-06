"""Eval fixtures are well formed and the metrics compute what they claim. No embedding model needed."""
import json
from pathlib import Path

import pytest

from eval.metrics import duplicate_scores, precision_at_k, recall, reciprocal_rank

EVAL_SETS = sorted((Path(__file__).resolve().parent.parent / "eval").glob("eval_set*.json"))


@pytest.mark.parametrize("path", EVAL_SETS, ids=lambda p: p.name)
def test_eval_set_is_well_formed(path):
    data = json.loads(path.read_text())
    ids = [n["id"] for n in data["notes"]]
    assert len(ids) == len(set(ids)), "duplicate note ids"
    assert all(n["content"].strip() and n["category"] for n in data["notes"])
    assert isinstance(data.get("expect_hybrid_best", True), bool)
    for q in data["queries"]:
        assert q["query"].strip()
        assert set(q["expected_ids"]) <= set(ids), f"unknown expected id in {q['query']!r}"
    for pair in data.get("duplicates", []):
        assert pair["a"].strip() and pair["b"].strip() and isinstance(pair["same"], bool)


def test_eval_sets_found():
    assert {p.name for p in EVAL_SETS} >= {"eval_set.json", "eval_set_mixed.json", "eval_set_agent.json"}


def test_retrieval_metrics():
    assert precision_at_k(["a", "x"], {"a", "b"}, 5) == 0.2  # missing slots count as misses
    assert recall(["x", "b"], {"a", "b"}) == 0.5
    assert reciprocal_rank(["x", "y", "b", "a"], {"a", "b"}) == pytest.approx(1 / 3)
    assert reciprocal_rank(["x"], {"a"}) == 0.0


def test_duplicate_scores():
    pairs = [(0.95, True), (0.88, True), (0.86, False), (0.70, False)]
    assert duplicate_scores(pairs, 0.85) == (pytest.approx(2 / 3), 1.0)
    assert duplicate_scores(pairs, 0.90) == (1.0, 0.5)
    assert duplicate_scores(pairs, 0.99) == (1.0, 0.0)  # nothing flagged: no false alarms
