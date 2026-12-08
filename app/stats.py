"""Usage stats for `gsnote stats`: a metadata-only log of searches and saves, and the metrics over it.

Logging never raises: a stats problem must not fail a search or a save. The search query text is
deliberately not stored (only has_query); to keep it later, add a nullable `query` column in a new
migration and insert the `query` argument of record_search.
"""
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.db import cursor

logger = logging.getLogger(__name__)

RETENTION_DAYS = 90
WEAK_MARGIN = 0.05  # a query search whose best hit is within this of the gate floor was a near miss
RETRY_SECONDS = 120
MISSED_DUPLICATE_SECONDS = 600


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def record_search(caller: str, query: str | None, filters, broad: bool, results: list[dict]) -> None:
    if not get_settings().stats_enabled:
        return
    has_query = bool(query and query.strip())
    sims = [r["similarity"] for r in results if r.get("similarity") is not None]
    try:
        with cursor() as cur:
            cur.execute(
                "INSERT INTO search_log (at, caller, space, category, has_query, broad, returned, top_similarity)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (_iso(_now()), caller, _first(filters.spaces), _first(filters.categories), int(has_query), int(broad),
                 len(results), max(sims) if sims else None),
            )
    except Exception:
        logger.exception("search stats logging failed")


def _first(values: tuple[str, ...] | None) -> str | None:
    # A search over several spaces (project + global) is counted for the first, the project.
    return values[0] if values else None


def record_save(space: str, similar: int) -> None:
    if not get_settings().stats_enabled:
        return
    try:
        with cursor() as cur:
            cur.execute("INSERT INTO save_log (at, space, similar) VALUES (?, ?, ?)",
                        (_iso(_now()), space, similar))
    except Exception:
        logger.exception("save stats logging failed")


def prune() -> None:
    cutoff = _iso(_now() - timedelta(days=RETENTION_DAYS))
    try:
        with cursor() as cur:
            cur.execute("DELETE FROM search_log WHERE at < ?", (cutoff,))
            cur.execute("DELETE FROM save_log WHERE at < ?", (cutoff,))
    except Exception:
        logger.exception("stats prune failed")


def _counts() -> dict:
    return dict(queries=0, listings=0, empty=0, weak=0, broad=0, retries=0, missed_duplicates=0)


def compute(days: int, space: str | None = None) -> dict:
    """Notes inventory plus search-quality metrics for the last `days` days (see the /stats JSON)."""
    from app.retrieval import _min_similarity  # lazy: retrieval imports this module

    settings = get_settings()
    floor = _min_similarity(settings)
    # Only gated searches can barely pass the gate.
    weak_below = floor + WEAK_MARGIN if floor > 0 and settings.retrieval_gate else None
    since = _iso(_now() - timedelta(days=days))
    space_sql, space_params = (" AND space = ?", [space]) if space else ("", [])

    with cursor() as cur:
        searches = cur.execute(
            f"SELECT * FROM search_log WHERE at >= ?{space_sql} ORDER BY at, id", [since, *space_params]
        ).fetchall()
        saves = cur.execute(
            f"SELECT * FROM save_log WHERE at >= ?{space_sql} ORDER BY at", [since, *space_params]
        ).fetchall()
        logging_since = cur.execute(
            "SELECT MIN(m) FROM (SELECT MIN(at) AS m FROM search_log UNION ALL SELECT MIN(at) FROM save_log)"
        ).fetchone()[0]
        total, oldest, newest = cur.execute(
            f"SELECT COUNT(*), MIN(created_at), MAX(created_at) FROM notes WHERE 1=1{space_sql}", space_params
        ).fetchone()
        by_category = dict(cur.execute(
            f"SELECT category, COUNT(*) FROM notes WHERE 1=1{space_sql} GROUP BY category ORDER BY 2 DESC, 1",
            space_params).fetchall())
        by_source = dict(cur.execute(
            f"SELECT source, COUNT(*) FROM notes WHERE 1=1{space_sql} GROUP BY source ORDER BY 2 DESC, 1",
            space_params).fetchall())
        # datetime() normalizes created_at's ISO offsets, like the search date filters
        note_rows = cur.execute(
            f"SELECT space, COUNT(*) AS notes, COALESCE(SUM(datetime(created_at) >= datetime(?)), 0) AS added"
            f" FROM notes WHERE 1=1{space_sql} GROUP BY space", [since, *space_params]).fetchall()

    per_space: dict[str | None, dict] = defaultdict(_counts)
    by_caller: dict[str, int] = defaultdict(int)
    last_query: dict[tuple, datetime] = {}  # (space, caller) -> time of the previous query search
    query_times: dict[str | None, list[datetime]] = defaultdict(list)
    for r in searches:
        c = per_space[r["space"]]
        by_caller[r["caller"]] += 1
        if not r["has_query"]:
            c["listings"] += 1
            continue
        at = datetime.fromisoformat(r["at"])
        c["queries"] += 1
        c["empty"] += r["returned"] == 0
        c["weak"] += (weak_below is not None and not r["broad"] and r["returned"] > 0
                      and r["top_similarity"] is not None and r["top_similarity"] < weak_below)
        c["broad"] += r["broad"]
        prev = last_query.get((r["space"], r["caller"]))
        c["retries"] += prev is not None and (at - prev).total_seconds() <= RETRY_SECONDS
        last_query[(r["space"], r["caller"])] = at
        query_times[r["space"]].append(at)
    for r in saves:
        saved_at = datetime.fromisoformat(r["at"])
        if r["similar"] > 0 and any(0 <= (saved_at - t).total_seconds() <= MISSED_DUPLICATE_SECONDS
                                    for t in query_times[r["space"]]):
            per_space[r["space"]]["missed_duplicates"] += 1

    notes_by_space = {r["space"]: r for r in note_rows}
    rows = []
    for name in sorted({*notes_by_space, *(k for k in per_space if k is not None)}):
        n = notes_by_space.get(name)
        rows.append({"space": name, "notes": n["notes"] if n else 0, "added": n["added"] if n else 0,
                     **per_space[name]})
    if None in per_space and not space:
        rows.append({"space": None, "notes": None, "added": None, **per_space[None]})
    for row in rows:
        if weak_below is None:
            row["weak"] = None

    def total_of(key: str) -> int:
        return sum(c[key] for c in per_space.values())

    return {
        "days": days,
        "enabled": settings.stats_enabled,
        "logging_since": logging_since,
        "weak_floor": floor if weak_below is not None else None,
        "notes": {
            "total": total,
            "added": sum(r["added"] for r in note_rows),
            "oldest": oldest,
            "newest": newest,
            "by_category": by_category,
            "by_source": by_source,
        },
        "searches": {
            "queries": total_of("queries"),
            "listings": total_of("listings"),
            "by_caller": dict(by_caller),
            **{k: total_of(k) for k in ("empty", "weak", "broad", "retries", "missed_duplicates")},
            **({"weak": None} if weak_below is None else {}),
        },
        "spaces": rows,
    }
