"""Usage stats: search/save logging, compute() metrics, GET /stats, pruning, reindex, migration."""
import hashlib
import math
import re
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import capture, db, embeddings, mcp_server, reindex, stats
from app.config import get_settings
from app.main import app
from app.retrieval import search

AUTH = {"Authorization": "Bearer s3cret"}
NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture(autouse=True)
def fake_embeddings(monkeypatch):
    def fake_embed_many(texts, task=None):
        dim = get_settings().embedding_dim
        out = []
        for text in texts:
            vec = [0.0] * dim
            for word in re.findall(r"\w+", text.lower()):
                vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % dim] += 1.0
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            out.append([x / norm for x in vec])
        return out

    monkeypatch.setattr(embeddings, "embed_many", fake_embed_many)
    monkeypatch.setenv("API_TOKEN", "s3cret")
    get_settings.cache_clear()


def ago(seconds: float) -> str:
    return (NOW - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def log_search(seconds_ago, *, caller="mcp", space="proj", has_query=1, broad=0, returned=1, sim=0.9):
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO search_log (at, caller, space, category, has_query, broad, returned, top_similarity)"
            " VALUES (?, ?, ?, NULL, ?, ?, ?, ?)",
            (ago(seconds_ago), caller, space, has_query, broad, returned, sim),
        )


def log_save(seconds_ago, *, space="proj", similar=1):
    with db.cursor() as cur:
        cur.execute("INSERT INTO save_log (at, space, similar) VALUES (?, ?, ?)", (ago(seconds_ago), space, similar))


def rows(table):
    return [dict(r) for r in db.get_conn().execute(f"SELECT * FROM {table} ORDER BY at")]


def space_row(result, name):
    return next(r for r in result["spaces"] if r["space"] == name)


# --- logging ---

def test_search_with_caller_logs_metadata_only():
    capture.capture_note("Use uv for python projects", space="proj")
    found = search("uv python", space="Proj", caller="http", gate=False)

    (row,) = rows("search_log")
    assert (row["caller"], row["space"], row["category"], row["has_query"], row["broad"]) == ("http", "proj", None, 1, 1)
    assert row["returned"] == len(found) == 1
    assert row["top_similarity"] == pytest.approx(found[0]["similarity"])
    assert "uv python" not in str(row.values())
    datetime.fromisoformat(row["at"])


def test_listing_is_logged_without_similarity():
    capture.capture_note("a note")
    search(caller="mcp")

    (row,) = rows("search_log")
    assert (row["has_query"], row["returned"], row["top_similarity"], row["space"]) == (0, 1, None, None)


def test_search_without_caller_does_not_log():
    capture.capture_note("a note")
    search("note")
    search()
    assert rows("search_log") == []


def test_search_still_succeeds_when_logging_raises(monkeypatch):
    capture.capture_note("a note")

    def boom():
        raise RuntimeError("db locked")

    monkeypatch.setattr(stats, "cursor", boom)
    assert len(search("note", caller="http")) == 1


def test_stats_disabled_logs_nothing(monkeypatch):
    monkeypatch.setenv("STATS_ENABLED", "false")
    get_settings.cache_clear()
    capture.capture_note("Use uv for python projects", space="proj")
    search("uv", caller="http")
    mcp_server.save_memory("Use uv for python projects", space="proj")

    assert rows("search_log") == [] and rows("save_log") == []
    assert stats.compute(30)["enabled"] is False


def test_http_and_mcp_callers_are_recorded():
    capture.capture_note("Use uv for python projects", space="proj")
    with TestClient(app) as client:
        assert client.get("/search", params={"q": "uv"}, headers=AUTH).status_code == 200
    mcp_server.search_notes("uv")

    assert [r["caller"] for r in rows("search_log")] == ["http", "mcp"]


def test_save_memory_logs_similar_count():
    mcp_server.save_memory("Use uv for python projects", space="proj")
    mcp_server.save_memory("Use uv for python projects", space="proj")

    assert [(r["space"], r["similar"]) for r in rows("save_log")] == [("proj", 0), ("proj", 1)]


# --- compute ---

def test_compute_empty():
    r = stats.compute(30)
    assert r["days"] == 30 and r["enabled"] is True and r["logging_since"] is None
    assert r["notes"] == {"total": 0, "added": 0, "oldest": None, "newest": None, "by_category": {}, "by_source": {}}
    assert r["searches"] == {"queries": 0, "listings": 0, "by_caller": {}, "empty": 0, "weak": 0, "broad": 0,
                             "retries": 0, "missed_duplicates": 0}
    assert r["spaces"] == []


def test_compute_notes_inventory():
    capture.capture_note("a", space="proj", category="decision", source="agent")
    capture.capture_note("b", space="proj", category="gotcha", source="agent")
    old = capture.capture_note("c", space="other", source="user")
    db.get_conn().execute("UPDATE notes SET created_at = ? WHERE id = ?", (ago(40 * 86400), old["id"]))
    db.get_conn().commit()

    r = stats.compute(30)
    assert r["notes"]["total"] == 3 and r["notes"]["added"] == 2
    assert r["notes"]["by_category"] == {"decision": 1, "gotcha": 1, "note": 1}
    assert r["notes"]["by_source"] == {"agent": 2, "user": 1}
    assert [(s["space"], s["notes"], s["added"]) for s in r["spaces"]] == [("other", 1, 0), ("proj", 2, 2)]
    assert stats.compute(30, "proj")["notes"]["total"] == 2


def test_compute_quality_metrics():
    floor = 0.45  # bge-small-en-v1.5 gets the bge default floor, so weak < 0.50
    log_search(1000, returned=0, sim=None)  # empty
    log_search(900, sim=0.47)  # weak
    log_search(800, sim=0.50)  # not weak: at the margin
    log_search(700, broad=1, sim=0.40)  # broad: skipped the gate, so not weak
    log_search(600, has_query=0, returned=5, sim=None)  # listing: not a query
    r = stats.compute(30)
    s = r["searches"]
    assert r["weak_floor"] == floor
    assert (s["queries"], s["listings"], s["empty"], s["weak"], s["broad"]) == (4, 1, 1, 1, 1)
    assert s["by_caller"] == {"mcp": 5}
    assert r["logging_since"] == ago(1000)


def test_compute_retries_need_same_space_and_caller_within_window():
    log_search(1000)
    log_search(900)  # retry: 100 s after the first
    log_search(700, caller="http")  # other caller
    log_search(600, space="other")  # other space
    log_search(300)  # 600 s after the last mcp/proj search: too late
    log_search(100, space=None)
    log_search(50, space=None)  # retry; NULL matches NULL
    r = stats.compute(30)
    assert r["searches"]["retries"] == 2
    assert space_row(r, "proj")["retries"] == 1
    assert space_row(r, None)["retries"] == 1


def test_compute_missed_duplicates():
    log_search(900)
    log_save(800, similar=2)  # counted
    log_save(790, similar=0)  # nothing similar
    log_save(780, space="other", similar=1)  # no search in that space
    log_save(100, similar=1)  # last search 800 s earlier: too late
    log_save(2000, similar=1)  # before any search
    r = stats.compute(30)
    assert r["searches"]["missed_duplicates"] == 1
    assert space_row(r, "proj")["missed_duplicates"] == 1
    assert sum(row["missed_duplicates"] for row in r["spaces"]) == 1


def test_compute_window_and_space_filter():
    with db.cursor() as cur:
        cur.execute("INSERT INTO search_log (at, caller, space, has_query, broad, returned)"
                    " VALUES (?, 'mcp', 'proj', 1, 0, 1)", (ago(40 * 86400),))
    log_search(100)
    log_search(90, space="other")
    log_search(80, space=None)

    assert stats.compute(30)["searches"]["queries"] == 3
    assert stats.compute(60)["searches"]["queries"] == 4
    only = stats.compute(30, "proj")
    assert only["searches"]["queries"] == 1
    assert [s["space"] for s in only["spaces"]] == ["proj"]  # no "all spaces" row with a space filter


def test_compute_null_space_row_last_and_searched_space_without_notes():
    capture.capture_note("a", space="zeta")
    log_search(100, space="alpha")  # searched, never had notes
    log_search(90, space=None)
    r = stats.compute(30)
    assert [s["space"] for s in r["spaces"]] == ["alpha", "zeta", None]
    assert (space_row(r, "alpha")["notes"], space_row(r, "zeta")["queries"]) == (0, 0)
    assert space_row(r, None)["notes"] is None and space_row(r, None)["added"] is None


def test_weak_is_null_when_gate_is_off(monkeypatch):
    monkeypatch.setenv("RETRIEVAL_GATE", "false")
    get_settings.cache_clear()
    log_search(100, sim=0.40)
    r = stats.compute(30)
    assert r["weak_floor"] is None and r["searches"]["weak"] is None


def test_weak_is_null_when_floor_is_zero(monkeypatch):
    monkeypatch.setenv("RETRIEVAL_MIN_SIMILARITY", "0")
    get_settings.cache_clear()
    log_search(100, sim=0.01)
    r = stats.compute(30)
    assert r["weak_floor"] is None
    assert r["searches"]["weak"] is None and space_row(r, "proj")["weak"] is None


# --- HTTP ---

def test_stats_endpoint_auth_shape_and_validation():
    capture.capture_note("a", space="proj")
    log_search(100)
    with TestClient(app) as client:
        assert client.get("/stats").status_code == 401
        resp = client.get("/stats", params={"days": 7, "space": "Proj"}, headers=AUTH)
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"days", "enabled", "logging_since", "weak_floor", "notes", "searches", "spaces"}
        assert set(body["notes"]) == {"total", "added", "oldest", "newest", "by_category", "by_source"}
        assert set(body["spaces"][0]) == {"space", "notes", "added", "queries", "listings", "empty", "weak",
                                          "broad", "retries", "missed_duplicates"}
        assert body["days"] == 7 and body["searches"]["queries"] == 1
        for bad in ({"days": 0}, {"days": 91}, {"days": "x"}, {"space": "!!bad!!"}):
            assert client.get("/stats", params=bad, headers=AUTH).status_code == 422
        assert client.get("/stats", params={"days": 90}, headers=AUTH).status_code == 200


# --- prune, reindex, migration ---

def test_prune_drops_rows_older_than_retention():
    log_search((stats.RETENTION_DAYS + 1) * 86400)
    log_save((stats.RETENTION_DAYS + 1) * 86400)
    log_search(100)
    log_save(100)
    stats.prune()
    assert len(rows("search_log")) == 1 and len(rows("save_log")) == 1


def test_startup_prunes():
    log_search((stats.RETENTION_DAYS + 1) * 86400)
    with TestClient(app):
        pass
    assert rows("search_log") == []


def test_reindex_clears_logs():
    capture.capture_note("a note")
    log_search(100)
    log_save(100)
    reindex.reindex()
    assert rows("search_log") == [] and rows("save_log") == []


def test_migration_applies_to_an_existing_db():
    conn = db.get_conn()
    capture.capture_note("kept")
    conn.executescript("DROP TABLE search_log; DROP TABLE save_log;")
    conn.execute("DELETE FROM schema_migrations WHERE version = '003_stats'")
    conn.commit()

    db.run_migrations()

    assert rows("search_log") == [] and rows("save_log") == []
    assert len(search("kept")) == 1
