"""Retrieval and duplicate-detection metrics for eval/run_eval.py. Pure functions, no model needed."""


def precision_at_k(retrieved_ids: list[str], expected_ids: set[str], k: int) -> float:
    """Standard precision@k: hits in the top-k / k (missing slots count as non-relevant)."""
    return sum(1 for note_id in retrieved_ids[:k] if note_id in expected_ids) / k


def recall(retrieved_ids: list[str], expected_ids: set[str]) -> float:
    return len(expected_ids & set(retrieved_ids)) / len(expected_ids)


def reciprocal_rank(retrieved_ids: list[str], expected_ids: set[str]) -> float:
    """1 / rank of the first relevant result, 0 if none: the one metric that moves when only the order does."""
    return next((1 / rank for rank, note_id in enumerate(retrieved_ids, 1) if note_id in expected_ids), 0.0)


def duplicate_scores(pairs: list[tuple[float, bool]], threshold: float) -> tuple[float, float]:
    """Precision and recall of `similarity >= threshold` as a "same fact" test over labelled pairs."""
    flagged = [same for sim, same in pairs if sim >= threshold]
    same_total = sum(same for _, same in pairs)
    precision = sum(flagged) / len(flagged) if flagged else 1.0
    return precision, (sum(flagged) / same_total if same_total else 1.0)
