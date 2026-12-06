"""Tests for named note spaces."""
import pytest
from fastapi.testclient import TestClient

from app import capture, spaces
from app.config import get_settings
from app.main import app
from app.retrieval import Filters, search


def test_normalize_space():
    assert spaces.normalize_space("  Side Project_X ") == "side-project-x"
    with pytest.raises(ValueError):
        spaces.normalize_space("!!bad name!!")


def test_space_filter_sql():
    assert Filters().sql() == ("", [])
    assert not Filters()
    assert Filters(spaces=("work",)).sql() == (" AND space = ?", ["work"])
    assert Filters(spaces=("work",)).sql(alias="n") == (" AND n.space = ?", ["work"])


def test_list_spaces_counts_sorted():
    assert spaces.list_spaces() == []
    capture.capture_note("work thing", space="work")
    capture.capture_note("another work thing", space="work")
    capture.capture_note("hobby thing", space="hobby")
    gone = capture.capture_note("deleted thing", space="trash")
    capture.delete_note(gone["id"])

    assert spaces.list_spaces() == [
        {"space": "hobby", "notes": 1},
        {"space": "work", "notes": 2},
    ]


def test_spaces_endpoint_requires_token_and_lists(monkeypatch):
    monkeypatch.setenv("API_TOKEN", "s3cret")
    get_settings.cache_clear()
    capture.capture_note("a", space="work")
    capture.capture_note("b", space="work")
    capture.capture_note("c")
    with TestClient(app) as client:
        assert client.get("/spaces").status_code == 401
        resp = client.get("/spaces", headers={"Authorization": "Bearer s3cret"})
        assert resp.status_code == 200
        assert resp.json() == [{"space": "default", "notes": 1}, {"space": "work", "notes": 2}]


def test_custom_space_isolates_notes():
    capture.capture_note("hobby guitar practice", space="hobby")
    capture.capture_note("hobby project deadline", space="work")

    hobby_hits = [n["content"] for n in search("hobby", space="hobby")]
    assert hobby_hits == ["hobby guitar practice"]


def test_search_is_space_scoped():
    capture.capture_note("quarterly budget planning deck", space="work")
    capture.capture_note("plan a weekend hiking trip", space="personal")

    work_hits = [n["content"] for n in search("plan", space="work")]
    personal_hits = [n["content"] for n in search("plan", space="personal")]

    assert any("budget" in c for c in work_hits)
    assert all("hiking" not in c for c in work_hits)  # personal note must not leak into work
    assert any("hiking" in c for c in personal_hits)
    assert all("budget" not in c for c in personal_hits)


def test_search_across_all_spaces_when_none():
    capture.capture_note("quarterly budget planning deck", space="work")
    capture.capture_note("plan a weekend hiking trip", space="personal")

    all_hits = [n["content"] for n in search("plan", space=None)]
    assert any("budget" in c for c in all_hits)
    assert any("hiking" in c for c in all_hits)


def test_delete_space_removes_all_tables_and_leaves_others():
    from app import capture
    from app.db import get_conn
    from app.spaces import delete_space

    a = [capture.capture_note(f"old project fact {i} about widgets", space="old")["id"] for i in range(2)]
    keep = capture.capture_note("other project fact about gadgets", space="keep")["id"]

    assert delete_space("old") == 2
    conn = get_conn()
    for table, col in (("notes", "id"), ("notes_fts", "note_id"), ("note_vectors", "note_id")):
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} IN (?, ?)", a).fetchone()[0] == 0
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} = ?", (keep,)).fetchone()[0] == 1
    assert delete_space("old") == 0


def test_delete_space_endpoint(monkeypatch):
    from fastapi.testclient import TestClient

    from app import capture
    from app.config import get_settings
    from app.main import app

    monkeypatch.setenv("API_TOKEN", "s3cret")
    get_settings.cache_clear()
    capture.capture_note("some note to drop", space="old")
    auth = {"Authorization": "Bearer s3cret"}
    with TestClient(app) as c:
        assert c.delete("/spaces/old", headers=auth).json() == {"space": "old", "deleted": 1}
        assert c.delete("/spaces/old", headers=auth).status_code == 404
