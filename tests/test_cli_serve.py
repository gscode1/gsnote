import os
import sys
import types
from unittest import mock

import pytest

from app import cli


@pytest.fixture(autouse=True)
def serve_env(monkeypatch, tmp_path):
    """Fake uvicorn and app.main, keep the developer's config out, and let serve edit a scratch environment."""
    runs = []
    monkeypatch.setattr(cli, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda *a, **kw: runs.append((a, kw))))
    monkeypatch.setitem(sys.modules, "app.main", types.SimpleNamespace(app="the-app"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    with mock.patch.dict(os.environ):
        for key in ("DB_PATH", "GSNOTE_PROFILE", "FASTEMBED_CACHE_PATH", "API_TOKEN", "GSNOTE_AGENT_TOKEN"):
            os.environ.pop(key, None)
        yield runs


def test_parser_defaults():
    args = cli.build_parser().parse_args(["serve"])
    assert (args.profile, args.port, args.host, args.db) == ("notes", None, "127.0.0.1", None)
    assert cli.build_parser().parse_args(["serve", "--profile", "agent", "--port", "9"]).port == 9


def test_notes_defaults(serve_env, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("API_TOKEN", "secret-notes")
    assert cli.main(["serve"]) == 0
    assert serve_env == [(("the-app",), {"host": "127.0.0.1", "port": 8000})]
    assert os.environ["GSNOTE_PROFILE"] == "notes" and os.environ["API_TOKEN"] == "secret-notes"
    assert os.environ["DB_PATH"] == str(tmp_path / "data" / "gsnote" / "notes.db")
    assert (tmp_path / "data" / "gsnote").is_dir()
    assert os.environ["FASTEMBED_CACHE_PATH"] == str(tmp_path / "cache" / "gsnote" / "fastembed")
    err = capsys.readouterr().err
    assert "http://127.0.0.1:8000" in err and "notes.db" in err and "secret-notes" not in err


def test_agent_uses_agent_token_and_port(serve_env, monkeypatch, tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "agent.env").write_text("GSNOTE_AGENT_TOKEN=agent-secret\n")
    monkeypatch.setenv("API_TOKEN", "notes-token")  # belongs to the other profile
    assert cli.main(["serve", "--profile", "agent"]) == 0
    assert serve_env[0][1] == {"host": "127.0.0.1", "port": 8001}
    assert os.environ["API_TOKEN"] == "agent-secret" and os.environ["GSNOTE_PROFILE"] == "agent"
    assert os.environ["DB_PATH"].endswith("gsnote/agent.db")


def test_missing_token_fails(serve_env, capsys):
    assert cli.main(["serve", "--profile", "agent"]) == 1
    err = capsys.readouterr().err
    assert "openssl rand -hex 32" in err and "agent.env" in err and "GSNOTE_AGENT_TOKEN" in err
    assert serve_env == []


def test_existing_environment_wins(serve_env, monkeypatch, tmp_path):
    monkeypatch.setenv("API_TOKEN", "t")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "mine" / "x.db"))
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", "/models")
    assert cli.main(["serve", "--host", "0.0.0.0", "--port", "9000"]) == 0
    assert os.environ["DB_PATH"] == str(tmp_path / "mine" / "x.db")
    assert os.environ["FASTEMBED_CACHE_PATH"] == "/models"
    assert (tmp_path / "mine").is_dir()
    assert serve_env[0][1] == {"host": "0.0.0.0", "port": 9000}


def test_db_flag_beats_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("API_TOKEN", "t")
    monkeypatch.setenv("DB_PATH", "/env.db")
    assert cli.main(["serve", "--db", str(tmp_path / "flag.db")]) == 0
    assert os.environ["DB_PATH"] == str(tmp_path / "flag.db")


def test_missing_server_extra(monkeypatch, capsys):
    monkeypatch.setenv("API_TOKEN", "t")
    monkeypatch.setitem(sys.modules, "uvicorn", None)  # makes the import fail
    assert cli.main(["serve"]) == 1
    assert "gsnote[server] @ git+https://github.com/gscode1/gsnote" in capsys.readouterr().err


def test_no_token_flag(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["serve", "--token", "x"])  # would be visible in ps for the server's lifetime


def test_db_flag_expands_home(monkeypatch, tmp_path):
    monkeypatch.setenv("API_TOKEN", "t")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli.main(["serve", "--db=~/memory/agent.db"]) == 0  # no shell expansion after --db=
    assert os.environ["DB_PATH"] == str(tmp_path / "memory" / "agent.db")
