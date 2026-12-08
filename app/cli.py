"""gsnote CLI: thin client over the HTTP API (see app/main.py). Stdlib only."""
import argparse
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from app.project import project_space

DEFAULT_URL = "http://localhost:8000"


class CliError(Exception):
    pass


def _request(method: str, path: str, *, base_url: str, token: str | None,
             body: dict | None = None, params: dict | None = None, timeout: float | None = None):
    url = base_url.rstrip("/") + path
    if params:
        url += "?" + urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except HTTPError as e:
        detail = e.read().decode(errors="replace")
        try:
            detail = json.loads(detail).get("detail", detail)
        except ValueError:
            pass
        raise CliError(f"{e.code} from server: {detail}") from e
    except URLError as e:
        raise CliError(f"cannot reach {base_url}: {e.reason}") from e
    except OSError as e:
        raise CliError(f"connection to {base_url} failed: {e}") from e


CONFIG_DIR = Path.home() / ".config" / "gsnote"


def _config(args) -> dict[str, str]:
    """URL and token: flags, then environment, then ~/.config/gsnote/notes.env (agent.env with --agent)."""
    if args.agent:
        file, url_key, token_key = CONFIG_DIR / "agent.env", "GSNOTE_AGENT_URL", "GSNOTE_AGENT_TOKEN"
    else:
        file, url_key, token_key = CONFIG_DIR / "notes.env", "GSNOTE_URL", "API_TOKEN"
    values = {}
    if file.exists():
        for line in file.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                values[key.strip()] = value.strip().strip("\"'")
    return {"url": args.url or os.environ.get(url_key) or values.get(url_key) or DEFAULT_URL,
            "token": args.token or os.environ.get(token_key) or values.get(token_key, "")}


def _require_token(args) -> str:
    token = _config(args)["token"]
    if not token:
        raise CliError("no API token: set API_TOKEN, pass --token or put it in ~/.config/gsnote/notes.env")
    return token


def _base_url(args) -> str:
    return _config(args)["url"]


def _emit(args, payload, human) -> None:
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        human(payload)


def cmd_health(args) -> None:
    url = _base_url(args)
    payload = _request("GET", "/health", base_url=url, token=None)
    _emit(args, payload, lambda p: print(f"{p.get('status', 'ok')}  {url}"))


def cmd_add(args) -> None:
    content = args.content
    if content in (None, "-"):
        content = sys.stdin.read().strip()
    if not content:
        raise CliError("empty note: pass content as an argument or via stdin")
    payload = _request("POST", "/capture", base_url=_base_url(args),
                       token=_require_token(args),
                       body={"content": content, "source": args.source, "space": args.space,
                             "category": args.category})
    _emit(args, payload, lambda p: print(f"saved {p['id']} [{p['space']}]"))


def cmd_search(args) -> None:
    payload = _request("GET", "/search", base_url=_base_url(args),
                       token=_require_token(args),
                       params={"q": args.query, "space": args.space, "category": args.category,
                               "since": args.since, "until": args.until, "top_k": args.top_k,
                               "broad": "true" if args.broad else None})

    def human(p):
        for note in p["notes"]:
            print(f"{note['created_at'][:10]}  [{note['space']}/{note['category']}]  "
                  f"{note['content']}  ({note['id']})")
        if not p["notes"]:
            print("no notes found")

    _emit(args, payload, human)


def cmd_spaces(args) -> None:
    payload = _request("GET", "/spaces", base_url=_base_url(args),
                       token=_require_token(args))

    def human(p):
        for sp in p:
            print(f"{sp['space']}\t{sp['notes']}")
        if not p:
            print("no spaces yet")

    _emit(args, payload, human)


def _pct(count: int, queries: int) -> str:
    return f"{round(100 * count / queries)}%" if queries else "-"


def _print_stats(p: dict, url: str) -> None:
    since = f", logging since {p['logging_since'][:10]}" if p["logging_since"] else ""
    print(f"gsnote stats  ({url}, last {p['days']} days{since})\n")

    n = p["notes"]
    span = f"   {n['oldest'][:10]} .. {n['newest'][:10]}" if n["oldest"] else ""
    print(f"Notes     {n['total']} total, +{n['added']} in window{span}")
    if n["by_category"]:
        print("          " + " · ".join(f"{k} {v}" for k, v in n["by_category"].items()))
    if n["by_source"]:
        print("          sources: " + " · ".join(f"{k} {v}" for k, v in n["by_source"].items()))

    if not p["enabled"]:
        print("\nsearch logging is off (STATS_ENABLED=false)")
        return
    s = p["searches"]
    callers = " · ".join(f"{k} {v}" for k, v in s["by_caller"].items())
    print(f"\nSearches  {s['queries']} queries · {s['listings']} listings   ({callers})")
    rates = [("empty", s["empty"]), ("weak", s["weak"]), ("broad", s["broad"]), ("retries", s["retries"])]
    print("          " + " · ".join(f"{name} {_pct(v, s['queries'])}" for name, v in rates if v is not None)
          + f" · missed duplicates {s['missed_duplicates']}")

    # weak is null everywhere when the gate has no floor, so drop its column
    has_weak = p["weak_floor"] is not None
    header = ["space", "notes", "added", "queries", "listings", "empty"] + (["weak"] if has_weak else []) + ["retries"]
    rows = []
    for sp in p["spaces"]:
        q = sp["queries"]
        rows.append([sp["space"] or "(all spaces)", *("-" if sp[k] is None else str(sp[k]) for k in ("notes", "added")),
                     str(q), str(sp["listings"]), _pct(sp["empty"], q)]
                    + ([_pct(sp["weak"], q)] if has_weak else []) + [str(sp["retries"])])
    if rows:
        widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header))]
        print()
        for r in [header, *rows]:
            print("  ".join(c.ljust(w) if i == 0 else c.rjust(w) for i, (c, w) in enumerate(zip(r, widths))).rstrip())


def cmd_stats(args) -> None:
    url = _base_url(args)
    payload = _request("GET", "/stats", base_url=url, token=_require_token(args),
                       params={"days": args.days, "space": args.space})
    _emit(args, payload, lambda p: _print_stats(p, url))


def cmd_export(args) -> None:
    payload = _request("GET", "/export", base_url=_base_url(args),
                       token=_require_token(args))
    out = json.dumps(payload, indent=2, ensure_ascii=False)
    if args.output:
        with open(args.output, "w") as f:
            f.write(out + "\n")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(out)


def cmd_delete(args) -> None:
    payload = _request("DELETE", f"/notes/{quote(args.id, safe='')}", base_url=_base_url(args),
                       token=_require_token(args))
    _emit(args, payload, lambda p: print(f"deleted {p['deleted']}"))


def cmd_delete_space(args) -> None:
    base, token = _base_url(args), _require_token(args)
    spaces = {sp["space"]: sp["notes"] for sp in _request("GET", "/spaces", base_url=base, token=token)}
    if args.space not in spaces:
        raise CliError(f"no space {args.space!r}; nothing deleted (see `gsnote spaces`)")
    # Irreversible, so ask unless --yes. `global` holds preferences for every project: --yes does
    # not skip it, the name must be typed.
    if args.space == "global":
        prompt = f"'global' applies to ALL projects. Delete its {spaces['global']} notes? Type 'global' to confirm: "
        confirmed = input(prompt).strip() == "global"
    elif args.yes:
        confirmed = True
    else:
        confirmed = input(f"Permanently delete space {args.space!r} and its {spaces[args.space]} notes? [y/N] ").strip().lower() in ("y", "yes")
    if not confirmed:
        raise CliError("cancelled; nothing deleted")
    payload = _request("DELETE", f"/spaces/{quote(args.space, safe='')}", base_url=base, token=token)
    _emit(args, payload, lambda p: print(f"deleted space {p['space']} ({p['deleted']} notes)"))


def cmd_import(args) -> None:
    raw = sys.stdin.read() if args.file == "-" else open(args.file).read()
    try:
        body = json.loads(raw)
    except ValueError as e:
        raise CliError(f"not valid JSON: {e}") from e
    payload = _request("POST", "/import", base_url=_base_url(args),
                       token=_require_token(args), body=body)
    _emit(args, payload,
          lambda p: print(f"imported {p['imported']}, skipped {p['skipped']}"))


def cmd_project_space(args) -> None:
    try:
        space = project_space(args.path)
    except ValueError as e:
        raise CliError(str(e)) from e
    if space is None:
        raise CliError(f"no project space for {args.path} (not a git repository?)")
    print(space)


def cmd_hook(args) -> None:
    from app import hooks  # imported here: hooks imports this module

    sys.exit(hooks.run(args.event, fmt=args.format))


def cmd_mcp_headers(args) -> None:
    """Auth headers for the Claude Code plugin's MCP server (its `headersHelper`), so the token stays in agent.env."""
    token = _config(argparse.Namespace(agent=True, url=None, token=None))["token"]
    if not token:
        raise CliError("no token: put GSNOTE_AGENT_TOKEN in ~/.config/gsnote/agent.env")
    print(json.dumps({"Authorization": f"Bearer {token}"}))


def _xdg(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default) / "gsnote"


def cmd_serve(args) -> None:
    """Run the server in this process. Settings come from the environment, so set it before importing the app."""
    agent = args.profile == "agent"
    token = _config(argparse.Namespace(agent=agent, url=None, token=None))["token"]
    if not token:
        env_file, key = ("agent.env", "GSNOTE_AGENT_TOKEN") if agent else ("notes.env", "API_TOKEN")
        raise CliError(f"no API token for the {args.profile} profile. Create one with:\n"
                       f"  mkdir -p ~/.config/gsnote && echo {key}=$(openssl rand -hex 32) >> ~/.config/gsnote/{env_file}"
                       f" && chmod 600 ~/.config/gsnote/{env_file}")
    data_dir = _xdg("XDG_DATA_HOME", ".local/share")
    os.environ["GSNOTE_PROFILE"] = args.profile
    os.environ["API_TOKEN"] = token  # the server always reads API_TOKEN; an exported one may belong to the other profile
    if args.db:
        os.environ["DB_PATH"] = str(Path(args.db).expanduser())  # the shell leaves ~ in --db=~/x
    os.environ.setdefault("DB_PATH", str(data_dir / f"{args.profile}.db"))
    # fastembed's default cache is a temp dir the OS may wipe
    os.environ.setdefault("FASTEMBED_CACHE_PATH", str(_xdg("XDG_CACHE_HOME", ".cache") / "fastembed"))
    Path(os.environ["DB_PATH"]).expanduser().parent.mkdir(parents=True, exist_ok=True)
    try:
        import uvicorn

        from app.main import app  # after the environment: settings are read at import
    except ImportError as e:
        raise CliError(f"the server needs its extra ({e}). Install it with:\n"
                       "  uv tool install 'gsnote[server] @ git+https://github.com/gscode1/gsnote'") from e
    port = args.port or (8001 if agent else 8000)
    print(f"gsnote {args.profile} on http://{args.host}:{port}, database {os.environ['DB_PATH']} "
          f"(the first start downloads the ~1.3 GB embedding model)", file=sys.stderr)
    uvicorn.run(app, host=args.host, port=port)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--url", help=f"server URL (env GSNOTE_URL, default {DEFAULT_URL})")
    common.add_argument("--token", help="API token (env API_TOKEN)")
    common.add_argument("--json", action="store_true", help="print raw API response")
    common.add_argument("--agent", action="store_true",
                        help="use the agent-memory instance (GSNOTE_AGENT_URL/TOKEN, ~/.config/gsnote/agent.env)")

    parser = argparse.ArgumentParser(prog="gsnote", description="CLI for the gsnote HTTP API")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("health", parents=[common], help="check server health")
    p.set_defaults(func=cmd_health)

    p = sub.add_parser("add", parents=[common], help="capture a note")
    p.add_argument("content", nargs="?", help="note text ('-' or omitted reads stdin)")
    p.add_argument("--space", default="default")
    p.add_argument("--category", default="note")
    p.add_argument("--source", default="cli")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("search", parents=[common],
                       help="search notes (no query = list newest matching notes)")
    p.add_argument("query", nargs="?")
    p.add_argument("--space", help="only this space (default: all spaces)")
    p.add_argument("--category")
    p.add_argument("--since", help="YYYY-MM-DD or ISO-8601 datetime (inclusive)")
    p.add_argument("--until", help="YYYY-MM-DD or ISO-8601 datetime (inclusive)")
    p.add_argument("--top-k", type=int, default=None)
    p.add_argument("--broad", action="store_true",
                   help="skip the relevance filter (open-ended questions spanning many notes)")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("spaces", parents=[common], help="list spaces with note counts")
    p.set_defaults(func=cmd_spaces)

    p = sub.add_parser("stats", parents=[common], help="usage and search-quality statistics")
    p.add_argument("--days", type=int, default=30, help="window in days, 1-90 (default 30)")
    p.add_argument("--space", help="only this space")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("export", parents=[common], help="export all notes as JSON")
    p.add_argument("-o", "--output", help="output file (default stdout)")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("delete", parents=[common], help="permanently delete a note")
    p.add_argument("id")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("delete-space", parents=[common], help="permanently delete a space and all its notes")
    p.add_argument("space")
    p.add_argument("--yes", action="store_true", help="skip the confirmation (not for the global space)")
    p.set_defaults(func=cmd_delete_space)

    p = sub.add_parser("import", parents=[common], help="import notes from an export file")
    p.add_argument("file", help="export JSON file ('-' reads stdin)")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("project-space", help="print the agent-memory space for a git repository")
    p.add_argument("path", nargs="?", default=".")
    p.set_defaults(func=cmd_project_space)

    p = sub.add_parser("hook", help="coding-agent hook for agent memory (reads the hook JSON on stdin)")
    p.add_argument("event", choices=["session-start", "user-prompt-submit", "pre-tool-use", "stop"])
    p.add_argument("--format", choices=["claude", "agy"], default="claude",
                   help="hook JSON dialect: claude (Claude Code, Codex) or agy (Antigravity CLI)")
    p.set_defaults(func=cmd_hook)

    p = sub.add_parser("mcp-headers", help="print the agent instance's MCP auth headers as JSON (for Claude Code)")
    p.set_defaults(func=cmd_mcp_headers)

    p = sub.add_parser("serve", help="run the server on this machine (needs the server extra); token from the environment or the 0600 env file, never a flag (it would show in ps)")
    p.add_argument("--profile", choices=["notes", "agent"], default="notes",
                   help="notes: user notes (default); agent: coding-agent memory")
    p.add_argument("--port", type=int, help="default 8000 for notes, 8001 for agent")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--db", help="database file (default ~/.local/share/gsnote/<profile>.db; env DB_PATH)")
    p.set_defaults(func=cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except CliError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
