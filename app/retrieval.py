"""Hybrid retrieval: vector + keyword (FTS5 BM25) candidates -> plain Reciprocal Rank Fusion -> top-K.

Filters (space, category, since, until) are hard filters applied inside both candidate
generators and in the final fetch. Without a query, search lists the newest matching notes.
"""
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from app import stats
from app.capture import normalize_category
from app.config import get_settings
from app.db import reading, require_vectors_ready
from app.embeddings import BGE_MIN_SIMILARITY, embed_query, is_bge_v15_en, is_e5
from app.spaces import normalize_space

# Compare created_at through SQLite datetime(): it normalizes any ISO-8601 string (with or
# without fractional seconds, any UTC offset) to a fixed-width UTC "YYYY-MM-DD HH:MM:SS",
# so plain string comparison is correct. Bounds are inclusive at one-second granularity.
_CREATED = "datetime({col}created_at)"
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_UTC_FMT = "%Y-%m-%d %H:%M:%S"
MAX_TOP_K = 50  # per-call ceiling for every caller (HTTP, CLI, MCP)


@dataclass(frozen=True)
class Filters:
    """Normalized note filters. A note matches any of `spaces` and any of `categories`.
    since/until are UTC "YYYY-MM-DD HH:MM:SS" strings, inclusive."""

    spaces: tuple[str, ...] | None = None
    categories: tuple[str, ...] | None = None
    since: str | None = None
    until: str | None = None

    def sql(self, alias: str = "") -> tuple[str, list]:
        """` AND ...` clauses for a notes query (empty when no filter is set)."""
        col = f"{alias}." if alias else ""
        sql, params = "", []
        for name, values in (("space", self.spaces), ("category", self.categories)):
            if values is not None:
                sql += f" AND {col}{name} = ?" if len(values) == 1 else \
                    f" AND {col}{name} IN ({','.join('?' for _ in values)})"
                params.extend(values)
        if self.since is not None:
            sql += f" AND {_CREATED.format(col=col)} >= ?"
            params.append(self.since)
        if self.until is not None:
            sql += f" AND {_CREATED.format(col=col)} <= ?"
            params.append(self.until)
        return sql, params

    def __bool__(self) -> bool:
        return any(v is not None for v in (self.spaces, self.categories, self.since, self.until))


def _parse_bound(value: str, tz: ZoneInfo, end_of_day: bool) -> datetime:
    """YYYY-MM-DD (whole local day) or ISO-8601 datetime (naive = local) -> UTC, whole seconds."""
    value = value.strip()
    try:
        if _DATE_RE.fullmatch(value):
            dt = datetime.combine(
                date.fromisoformat(value), time(23, 59, 59) if end_of_day else time.min, tzinfo=tz
            )
        else:
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc).replace(microsecond=0)
    except (ValueError, OverflowError):
        raise ValueError(f"Invalid date: {value!r} (use YYYY-MM-DD or an ISO-8601 datetime)") from None


def build_filters(
    space: str | list[str] | None = None,
    category: str | list[str] | None = None,
    since: str | None = None,
    until: str | None = None,
) -> Filters:
    """Normalize raw filter inputs. Raises ValueError on invalid values or since > until."""
    tz = ZoneInfo(get_settings().timezone)
    start = _parse_bound(since, tz, end_of_day=False) if since else None
    end = _parse_bound(until, tz, end_of_day=True) if until else None
    if start and end and start > end:
        raise ValueError(f"since ({since}) is after until ({until})")
    return Filters(
        spaces=_normalized(space, normalize_space),
        categories=_normalized(category, normalize_category),
        since=start.strftime(_UTC_FMT) if start else None,
        until=end.strftime(_UTC_FMT) if end else None,
    )


def _normalized(value: str | list[str] | None, normalize) -> tuple[str, ...] | None:
    values = [value] if isinstance(value, str) else value or []
    return tuple(dict.fromkeys(normalize(v) for v in values if v)) or None


def _vector_candidates(
    conn: sqlite3.Connection,
    query: str,
    n: int,
    filters: Filters = Filters(),
    vector: list[float] | None = None,
) -> list[str]:
    if vector is None:
        vector = embed_query(query)
    if not filters:
        rows = conn.execute(
            "SELECT note_id FROM note_vectors WHERE embedding MATCH ? AND k = ? ORDER BY distance",
            (json.dumps(vector), n),
        ).fetchall()
        return [r["note_id"] for r in rows]
    # vec0 applies k before any SQL filter, so a small matching set falls outside the global
    # top-k. Rank only the notes that pass the filter instead (exact; cheap at this scale).
    # Embeddings are unit length, so cosine order equals the L2 order of the KNN path.
    filter_sql, filter_params = filters.sql(alias="n")
    rows = conn.execute(
        f"SELECT v.note_id FROM note_vectors v JOIN notes n ON n.id = v.note_id WHERE 1=1{filter_sql}"
        " ORDER BY vec_distance_cosine(v.embedding, ?) LIMIT ?",
        (*filter_params, json.dumps(vector), n),
    ).fetchall()
    return [r["note_id"] for r in rows]


def _similarities(conn: sqlite3.Connection, ids: list[str], vector: list[float]) -> dict[str, float]:
    """Exact cosine similarity between the query vector and each note's stored embedding.

    note_vectors uses sqlite-vec's default L2 distance for its KNN ranking; the relevance gate
    wants cosine, which is comparable across queries and independent of vector length.
    """
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT note_id, vec_distance_cosine(embedding, ?) AS d FROM note_vectors"
        f" WHERE note_id IN ({placeholders})",
        (json.dumps(vector), *ids),
    ).fetchall()
    return {r["note_id"]: 1.0 - r["d"] for r in rows}


_STOPWORDS = {
    "a", "an", "the", "i", "me", "my", "myself", "we", "you", "he", "she", "it", "they",
    "is", "am", "are", "was", "were", "be", "been", "being",
    "do", "does", "did", "have", "has", "had",
    "what", "when", "who", "where", "why", "how", "which",
    "to", "of", "in", "on", "at", "for", "with", "about", "from", "by", "as",
    "and", "or", "but", "if", "this", "that", "these", "those",
    "set", "get", "any", "all", "some",
}

# Common Polish function words, so e.g. "na" does not match unrelated notes.
_STOPWORDS_PL = {
    "a", "i", "w", "we", "z", "ze", "o", "u", "na", "do", "od", "po", "za", "przez", "przy",
    "dla", "bez", "pod", "nad", "przed", "że", "się", "to", "ten", "ta", "te", "tego",
    "jest", "są", "był", "była", "było", "czy", "jak", "jaki", "jaka", "jakie",
    "co", "kto", "gdzie", "kiedy", "nie", "tak", "ale", "lub", "oraz",
    "mój", "moja", "moje", "mi", "mnie", "ja", "my", "ty", "on", "ona", "ono", "oni",
    "jej", "jego", "ich", "już", "też", "tylko",
}
_STOPWORDS |= _STOPWORDS_PL


def _fts5_query(query: str, operator: str = "OR") -> str | None:
    """Build a safe FTS5 MATCH expression from free text (quoted tokens joined by OR, or by AND
    for notes containing every token; stopwords dropped)."""
    # A token of only ' or _ is an empty phrase to FTS5, which matches nothing in AND mode.
    tokens = [t for t in re.findall(r"[\w']+", query, re.UNICODE)
              if t.strip("'_") and t.lower() not in _STOPWORDS]
    if not tokens:
        return None
    return f" {operator} ".join(f'"{t}"' for t in tokens)


def _keyword_candidates(
    conn: sqlite3.Connection,
    query: str,
    n: int,
    filters: Filters = Filters(),
    match_all: bool = False,
) -> list[str]:
    fts_query = _fts5_query(query, "AND" if match_all else "OR")
    if fts_query is None:
        return []
    # FTS5 bm25: lower score = better match -> ascending order. Join notes to filter.
    sql = (
        "SELECT f.note_id, bm25(notes_fts) AS score "
        "FROM notes_fts f JOIN notes n ON n.id = f.note_id "
        "WHERE notes_fts MATCH ?"
    )
    params: list = [fts_query]
    filter_sql, filter_params = filters.sql(alias="n")
    sql += filter_sql
    params.extend(filter_params)
    sql += " ORDER BY score LIMIT ?"
    params.append(n)
    rows = conn.execute(sql, params).fetchall()
    return [r["note_id"] for r in rows]


def _rrf_fuse(ranked_lists: list[list[str]], k: int) -> list[tuple[str, float]]:
    """Plain unweighted Reciprocal Rank Fusion."""
    scores: dict[str, float] = {}
    for ids in ranked_lists:
        for rank, note_id in enumerate(ids, start=1):
            scores[note_id] = scores.get(note_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)


def _min_similarity(settings) -> float:
    """Absolute cosine floor: the setting, else a floor for models with a known score scale.

    bge v1.5 English scores of related text sit well above 0.45 (query prefix on), while
    other models scale differently (multilingual MiniLM/mpnet relevant hits can be ~0.2),
    so an absolute floor is only safe by default for bge.
    """
    if settings.retrieval_min_similarity is not None:
        return settings.retrieval_min_similarity
    return BGE_MIN_SIMILARITY if is_bge_v15_en(settings.embedding_model) else 0.0


def _duplicate_min_similarity(settings) -> float:
    """Document-to-document cosine above which two notes likely state the same fact.

    On the 71 labelled pairs in eval/eval_set_agent.json, bge-large-en scores same-fact pairs
    (reworded or superseding) 0.78-0.98 and related but different facts 0.55-0.89, so the two
    overlap and no threshold is clean. 0.80 has the best F1 (precision 0.89, recall 0.97): the
    misses are rare, and the false alarms are sibling facts that only cost the agent a look.
    0.85 would miss 16% of duplicates for 0.96 precision. multilingual-e5-large was checked on
    a few pairs only (~0.95 vs below ~0.87). Unknown models get no default.
    """
    if settings.duplicate_min_similarity is not None:
        return settings.duplicate_min_similarity
    if is_bge_v15_en(settings.embedding_model):
        return 0.80
    return 0.92 if is_e5(settings.embedding_model) else 0.0


def similar_notes(note_id: str, space: str, limit: int = 3) -> list[dict]:
    """Other notes in `space` close to note_id's stored embedding, most similar first.

    Uses the stored vector, so it embeds nothing. Empty when the threshold is off.
    """
    threshold = _duplicate_min_similarity(get_settings())
    if threshold <= 0:
        return []
    with reading() as conn:
        row = conn.execute("SELECT vec_to_json(embedding) AS v FROM note_vectors WHERE note_id = ?",
                           (note_id,)).fetchone()
        if row is None:
            return []
        vector = json.loads(row["v"])
        ids = [i for i in _vector_candidates(conn, "", limit + 1, Filters(spaces=(space,)), vector=vector)
               if i != note_id]
        sims = _similarities(conn, ids, vector)
        close = sorted((i for i in ids if sims.get(i, 0.0) >= threshold), key=lambda i: -sims[i])[:limit]
        if not close:
            return []
        placeholders = ",".join("?" for _ in close)
        notes = {r["id"]: dict(r) for r in conn.execute(
            f"SELECT id, content, created_at FROM notes WHERE id IN ({placeholders})", close)}
    return [notes[i] for i in close if i in notes]


def gate_results(
    results: list[dict],
    *,
    min_similarity: float,
    relative_gap: float,
    exempt: set[str] = frozenset(),
) -> list[dict]:
    """Keep results that are plausibly relevant, preserving order.

    A result survives when its cosine similarity is at least `min_similarity` AND within
    `relative_gap` of the best similarity in the candidate pool (0 disables either check).
    Notes in `exempt` (keyword matches containing every query term) always survive, and so
    does a result without a similarity (nothing to judge it by).
    """
    sims = [r["similarity"] for r in results if r.get("similarity") is not None]
    if not sims:
        return results
    cutoff = max(min_similarity, max(sims) - relative_gap if relative_gap > 0 else min_similarity)
    return [
        r for r in results
        if r.get("similarity") is None or r["id"] in exempt or r["similarity"] >= cutoff
    ]


def search(
    query: str | None = None,
    *,
    space: str | list[str] | None = None,
    category: str | list[str] | None = None,
    since: str | None = None,
    until: str | None = None,
    top_k: int | None = None,
    gate: bool | None = None,
    caller: str | None = None,
) -> list[dict]:
    """Hybrid retrieval over notes matching the filters (space=None = all spaces).

    space and category take one value or a list (a note matches any of them).

    gate: relevance gate for query searches. None follows settings.retrieval_gate; False skips
    it (broad recall: the top `top_k` by fused rank); True forces it.

    since/until: YYYY-MM-DD (whole day in the configured TIMEZONE) or an ISO-8601 datetime.
    Raises ValueError on invalid filters or top_k outside 1..MAX_TOP_K. With an empty query,
    lists the newest matching notes (score is None). Otherwise each result carries its fused `score`.

    caller ("mcp" or "http"): log this search for `gsnote stats`; None logs nothing (eval, tests).
    """
    results = _search(query, space, category, since, until, top_k, gate)
    if caller:
        stats.record_search(caller, query, build_filters(space, category), gate is False, results)
    return results


def _search(query, space, category, since, until, top_k, gate) -> list[dict]:
    if top_k is not None and not 1 <= top_k <= MAX_TOP_K:
        # Unchecked, a negative LIMIT is unlimited in SQLite and slices off the tail of the results.
        raise ValueError(f"top_k must be between 1 and {MAX_TOP_K}")
    filters = build_filters(space, category, since, until)
    settings = get_settings()
    top_k = top_k or settings.retrieval_top_k
    filter_sql, filter_params = filters.sql()

    if not (query and query.strip()):
        with reading() as conn:
            rows = conn.execute(
                f"SELECT * FROM notes WHERE 1=1{filter_sql}"
                f" ORDER BY {_CREATED.format(col='')} DESC, created_at DESC LIMIT ?",
                [*filter_params, top_k],
            ).fetchall()
        return [{**dict(r), "score": None, "similarity": None} for r in rows]

    require_vectors_ready()
    vector = embed_query(query)  # outside reading(): an API embedding can be slow
    with reading() as conn:
        return _ranked(conn, query, filters, vector, top_k, gate, settings)


def _ranked(conn, query, filters, vector, top_k, gate, settings) -> list[dict]:
    filter_sql, filter_params = filters.sql()
    n = settings.retrieval_candidate_n
    fused = _rrf_fuse(
        [_vector_candidates(conn, query, n, filters, vector), _keyword_candidates(conn, query, n, filters)],
        settings.rrf_k,
    )
    if not fused:
        return []

    ids = [note_id for note_id, _ in fused]
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM notes WHERE id IN ({placeholders}){filter_sql}", [*ids, *filter_params]
    ).fetchall()
    by_id = {r["id"]: dict(r) for r in rows}

    similarities = _similarities(conn, list(by_id), vector)
    results = []
    for note_id, score in fused:
        note = by_id.get(note_id)
        if note is not None:
            note["score"] = score
            note["similarity"] = similarities.get(note_id)
            results.append(note)

    if settings.retrieval_gate if gate is None else gate:
        exempt = set(_keyword_candidates(conn, query, n, filters, match_all=True))
        results = gate_results(
            results,
            min_similarity=_min_similarity(settings),
            relative_gap=settings.retrieval_relative_gap,
            exempt=exempt,
        )
    return results[:top_k]
