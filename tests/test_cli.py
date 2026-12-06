import io
import json
from copy import deepcopy
from urllib.error import HTTPError

import pytest

from app import cli


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def no_user_config(monkeypatch, tmp_path):
    """Keep the developer's ~/.config/gsnote out of the tests."""
    monkeypatch.setattr(cli, "CONFIG_DIR", tmp_path / "config")
    for key in ("GSNOTE_URL", "API_TOKEN", "GSNOTE_AGENT_URL", "GSNOTE_AGENT_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path / "config"


STATS = {
    "days": 30, "enabled": True, "logging_since": "2026-12-04T10:00:00+00:00", "weak_floor": 0.45,
    "notes": {"total": 142, "added": 38, "oldest": "2026-10-02T08:00:00+00:00",
              "newest": "2026-12-04T09:00:00+00:00",
              "by_category": {"decision": 58, "gotcha": 41}, "by_source": {"agent": 130, "user": 12}},
    "searches": {"queries": 235, "listings": 410, "by_caller": {"mcp": 201, "http": 444},
                 "empty": 28, "weak": 12, "broad": 14, "retries": 9, "missed_duplicates": 3},
    "spaces": [
        {"space": "gscode1-gsnote", "notes": 61, "added": 22, "queries": 184, "listings": 300,
         "empty": 17, "weak": 8, "broad": 10, "retries": 6, "missed_duplicates": 2},
        {"space": None, "notes": None, "added": None, "queries": 11, "listings": 0,
         "empty": 3, "weak": 1, "broad": 0, "retries": 0, "missed_duplicates": 0},
    ],
}


@pytest.fixture
def api(monkeypatch):
    """Intercept urlopen and record requests; returns a dict of path -> payload."""
    calls = []
    routes = {
        "GET /health": {"status": "ok"},
        "POST /capture": {"id": "n1", "content": "x", "space": "default"},
        "GET /search": {"notes": [{"id": "n1", "content": "fix the tap", "space": "default",
                                   "category": "task", "created_at": "2026-03-02T10:00:00+00:00"}]},
        "GET /spaces": [{"space": "default", "notes": 2}, {"space": "work", "notes": 1}],
        "GET /stats": STATS,
        "GET /export": {"version": 2, "notes": []},
        "DELETE /notes/abc": {"deleted": "abc"},
        "POST /import": {"imported": 3, "skipped": 1},
    }

    def fake_urlopen(req, timeout=None):
        key = f"{req.get_method()} {req.full_url.split('?')[0].replace('http://test', '')}"
        body = json.loads(req.data) if req.data else None
        calls.append((key, req.full_url, dict(req.headers), body))
        return FakeResponse(routes[key])

    monkeypatch.setattr(cli, "urlopen", fake_urlopen)
    return calls


def run(argv, monkeypatch):
    monkeypatch.setenv("GSNOTE_URL", "http://test")
    monkeypatch.setenv("API_TOKEN", "tok")
    return cli.main(argv)


def test_health_no_token(api, monkeypatch, capsys):
    monkeypatch.setenv("GSNOTE_URL", "http://test")
    monkeypatch.delenv("API_TOKEN", raising=False)
    assert cli.main(["health"]) == 0
    assert capsys.readouterr().out.strip() == "ok  http://test"


def test_add(api, monkeypatch, capsys):
    assert run(["add", "fix the tap"], monkeypatch) == 0
    assert "saved n1 [default]" in capsys.readouterr().out
    key, url, headers, body = api[0]
    assert key == "POST /capture"
    assert body == {"content": "fix the tap", "source": "cli", "space": "default",
                    "category": "note"}
    assert headers["Authorization"] == "Bearer tok"


def test_add_stdin_and_space(api, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin\n"))
    assert run(["add", "--space", "work"], monkeypatch) == 0
    assert api[0][3] == {"content": "from stdin", "source": "cli", "space": "work",
                          "category": "note"}


def test_add_missing_token(api, monkeypatch, capsys):
    monkeypatch.setenv("GSNOTE_URL", "http://test")
    monkeypatch.delenv("API_TOKEN", raising=False)
    assert cli.main(["add", "hi"]) == 1
    assert "API_TOKEN" in capsys.readouterr().err


def test_search(api, monkeypatch, capsys):
    assert run(["search", "tap", "--top-k", "3"], monkeypatch) == 0
    assert "2026-03-02  [default/task]  fix the tap  (n1)" in capsys.readouterr().out
    assert "q=tap" in api[0][1] and "top_k=3" in api[0][1]


def test_search_filters_passed_through(api, monkeypatch, capsys):
    argv = ["search", "tap", "--space", "work", "--category", "task",
            "--since", "2026-03-01", "--until", "2026-03-31", "--top-k", "5"]
    assert run(argv, monkeypatch) == 0
    url = api[0][1]
    for part in ("q=tap", "space=work", "category=task", "since=2026-03-01",
                 "until=2026-03-31", "top_k=5"):
        assert part in url


def test_search_broad_flag(api, monkeypatch, capsys):
    assert run(["search", "tap", "--broad"], monkeypatch) == 0
    assert "broad=true" in api[0][1]
    assert run(["search", "tap"], monkeypatch) == 0
    assert "broad" not in api[1][1]


def test_search_without_query_lists_and_omits_unset_params(api, monkeypatch, capsys):
    assert run(["search", "--since", "2026-03-01"], monkeypatch) == 0
    url = api[0][1]
    assert "since=2026-03-01" in url
    assert "q=" not in url and "space=" not in url and "category=" not in url
    assert "fix the tap" in capsys.readouterr().out


def test_add_category(api, monkeypatch, capsys):
    assert run(["add", "ship it", "--category", "task"], monkeypatch) == 0
    assert api[0][3]["category"] == "task"


def test_spaces(api, monkeypatch, capsys):
    assert run(["spaces"], monkeypatch) == 0
    out = capsys.readouterr().out
    assert "default\t2" in out and "work\t1" in out
    assert api[0][0] == "GET /spaces"


def test_spaces_json(api, monkeypatch, capsys):
    assert run(["spaces", "--json"], monkeypatch) == 0
    assert json.loads(capsys.readouterr().out)[0] == {"space": "default", "notes": 2}


def test_search_json(api, monkeypatch, capsys):
    assert run(["search", "tap", "--json"], monkeypatch) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["notes"][0]["content"] == "fix the tap"


def test_export_stdout(api, monkeypatch, capsys):
    assert run(["export"], monkeypatch) == 0
    assert json.loads(capsys.readouterr().out)["version"] == 2


def test_export_file(api, monkeypatch, tmp_path):
    out = tmp_path / "export.json"
    assert run(["export", "-o", str(out)], monkeypatch) == 0
    assert json.loads(out.read_text())["version"] == 2


def test_delete(api, monkeypatch, capsys):
    assert run(["delete", "abc"], monkeypatch) == 0
    assert "deleted abc" in capsys.readouterr().out
    assert api[0][0] == "DELETE /notes/abc"
    assert api[0][2]["Authorization"] == "Bearer tok"


def test_import_file(api, monkeypatch, capsys, tmp_path):
    f = tmp_path / "export.json"
    f.write_text(json.dumps({"version": 2, "notes": [{"id": "x"}]}))
    assert run(["import", str(f)], monkeypatch) == 0
    assert "imported 3, skipped 1" in capsys.readouterr().out
    assert api[0][0] == "POST /import"
    assert api[0][3] == {"version": 2, "notes": [{"id": "x"}]}


def test_import_stdin(api, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO('{"version": 1, "notes": []}'))
    assert run(["import", "-"], monkeypatch) == 0
    assert api[0][3] == {"version": 1, "notes": []}


def test_import_invalid_json(api, monkeypatch, capsys, tmp_path):
    f = tmp_path / "bad.json"
    f.write_text("{nope")
    assert run(["import", str(f)], monkeypatch) == 1
    assert "not valid JSON" in capsys.readouterr().err


def test_http_error(monkeypatch, capsys):
    monkeypatch.setenv("GSNOTE_URL", "http://test")
    monkeypatch.setenv("API_TOKEN", "bad")

    def raise_401(req, timeout=None):
        raise HTTPError(req.full_url, 401, "Unauthorized", {},
                        io.BytesIO(b'{"detail": "Unauthorized"}'))

    monkeypatch.setattr(cli, "urlopen", raise_401)
    assert cli.main(["search", "x"]) == 1
    assert "401" in capsys.readouterr().err


def test_config_files_and_agent_flag(api, no_user_config, capsys):
    no_user_config.mkdir()
    (no_user_config / "notes.env").write_text("GSNOTE_URL=http://test\nAPI_TOKEN='notes-tok'\n")
    (no_user_config / "agent.env").write_text("GSNOTE_AGENT_URL=http://test\nGSNOTE_AGENT_TOKEN=agent-tok\n")
    assert cli.main(["spaces"]) == 0
    assert cli.main(["spaces", "--agent"]) == 0
    assert [c[2]["Authorization"] for c in api] == ["Bearer notes-tok", "Bearer agent-tok"]


def test_mcp_headers_reads_agent_token(no_user_config, capsys):
    assert cli.main(["mcp-headers"]) == 1  # no token yet
    capsys.readouterr()
    no_user_config.mkdir()
    (no_user_config / "agent.env").write_text("GSNOTE_AGENT_TOKEN='agent-tok'\n")
    assert cli.main(["mcp-headers"]) == 0
    assert json.loads(capsys.readouterr().out) == {"Authorization": "Bearer agent-tok"}


def test_stats(api, monkeypatch, capsys):
    assert run(["stats", "--days", "7", "--space", "work"], monkeypatch) == 0
    key, url, *_ = api[0]
    assert key == "GET /stats"
    assert "days=7" in url and "space=work" in url
    out = capsys.readouterr().out
    assert "last 30 days, logging since 2026-12-04)" in out
    assert "142 total, +38 in window   2026-10-02 .. 2026-12-04" in out
    assert "decision 58 · gotcha 41" in out
    assert "235 queries · 410 listings   (mcp 201 · http 444)" in out
    assert "empty 12% · weak 5% · broad 6% · retries 4% · missed duplicates 3" in out
    assert "gscode1-gsnote" in out and "(all spaces)" in out
    assert "27%" in out  # 3 of 11 queries empty in the unfiltered row


def test_stats_default_days_and_json(api, monkeypatch, capsys):
    assert run(["stats", "--json"], monkeypatch) == 0
    assert "days=30" in api[0][1] and "space" not in api[0][1]
    assert json.loads(capsys.readouterr().out) == STATS


def test_stats_logging_off_and_no_floor(capsys):
    payload = deepcopy(STATS)
    payload["enabled"] = False
    cli._print_stats(payload, "http://test")
    out = capsys.readouterr().out
    assert "search logging is off (STATS_ENABLED=false)" in out
    assert "queries" not in out

    payload = deepcopy(STATS)
    payload["weak_floor"] = None
    payload["searches"]["weak"] = None
    for sp in payload["spaces"]:
        sp["weak"] = None
    cli._print_stats(payload, "http://test")
    out = capsys.readouterr().out
    assert "weak" not in out
    assert "empty 12% · broad 6%" in out


def test_stats_no_queries(capsys):
    payload = {"days": 30, "enabled": True, "logging_since": None, "weak_floor": None,
               "notes": {"total": 0, "added": 0, "oldest": None, "newest": None,
                         "by_category": {}, "by_source": {}},
               "searches": {"queries": 0, "listings": 0, "by_caller": {}, "empty": 0, "weak": None,
                            "broad": 0, "retries": 0, "missed_duplicates": 0},
               "spaces": []}
    cli._print_stats(payload, "http://test")
    out = capsys.readouterr().out
    assert "empty - · broad - · retries -" in out


def _delete_space_api(api, monkeypatch):
    # Reuse the fixture's routes by patching the wrapped urlopen to add the space routes.
    inner = cli.urlopen

    def fake(req, timeout=None):
        if req.full_url.endswith("/spaces/work") and req.get_method() == "DELETE":
            api.append(("DELETE /spaces/work", req.full_url, {}, None))
            return FakeResponse({"space": "work", "deleted": 1})
        if req.full_url.endswith("/spaces/global") and req.get_method() == "DELETE":
            api.append(("DELETE /spaces/global", req.full_url, {}, None))
            return FakeResponse({"space": "global", "deleted": 4})
        if req.full_url.endswith("/spaces"):
            return FakeResponse([{"space": "work", "notes": 1}, {"space": "global", "notes": 4}])
        return inner(req, timeout)

    monkeypatch.setattr(cli, "urlopen", fake)


def _deleted(api):
    return [c[0] for c in api if c[0].startswith("DELETE")]


def test_delete_space_yes(api, monkeypatch, capsys):
    _delete_space_api(api, monkeypatch)
    assert run(["delete-space", "work", "--yes"], monkeypatch) == 0
    assert _deleted(api) == ["DELETE /spaces/work"]
    assert "deleted space work (1 notes)" in capsys.readouterr().out


def test_delete_space_declined(api, monkeypatch, capsys):
    _delete_space_api(api, monkeypatch)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert run(["delete-space", "work"], monkeypatch) == 1
    assert _deleted(api) == []


def test_delete_space_unknown(api, monkeypatch, capsys):
    _delete_space_api(api, monkeypatch)
    assert run(["delete-space", "nope", "--yes"], monkeypatch) == 1
    assert "nothing deleted" in capsys.readouterr().err
    assert _deleted(api) == []


def test_delete_space_global_needs_typed_name(api, monkeypatch):
    _delete_space_api(api, monkeypatch)
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert run(["delete-space", "global", "--yes"], monkeypatch) == 1
    assert _deleted(api) == []
    monkeypatch.setattr("builtins.input", lambda prompt: "global")
    assert run(["delete-space", "global"], monkeypatch) == 0
    assert _deleted(api) == ["DELETE /spaces/global"]
