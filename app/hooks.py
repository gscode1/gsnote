"""Coding-agent hooks for the agent-memory instance (GSNOTE_PROFILE=agent): `gsnote hook <event>`.

The agent runs these locally (Claude Code and Codex share this JSON; agy is translated by
app/agy.py with --format agy). They read the hook payload
on stdin and print at most one JSON reply. They fail open: any error means no output, so a down
server or a bug never blocks the agent. Stdlib only.

- session-start: tell the agent its project space and show its key memories.
- user-prompt-submit: add the few memories closest to the prompt that the agent has not been shown yet.
- pre-tool-use: pin save_memory/search_memory to the project space (git only, no network).
- stop: after a commit (or a while of editing without one), remind the agent to save what the work settled.
"""
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.error import HTTPError

from app import agy
from app.cli import CliError, _request
from app.project import head_commit, project_space, worktree_state

CONFIG_FILE = Path.home() / ".config" / "gsnote" / "agent.env"
STATE_DIR = Path.home() / ".cache" / "gsnote" / "hooks"
TIMEOUT = 3  # seconds per request; hooks must not stall the agent
REMIND_EVERY = 30 * 60  # seconds between Stop reminders when files changed but nothing was committed
STATE_TTL = 7 * 24 * 60 * 60
SHOWN_PROJECT, SHOWN_GLOBAL = 15, 5
PROMPT_SHOWN = 3  # memories added per prompt
PROMPT_MIN_CHARS = 12  # "yes", "go on": nothing to search for
PROMPT_MAX_CHARS = 2000  # a pasted log would only slow the embedding down
# Stricter than the server's gate: unasked context must be clearly relevant (the agent can still
# search). On eval/eval_set.json with bge-large-en-v1.5 it keeps 5 of 11 relevant hits and 1 of 29
# others; other models need their own value (GSNOTE_AGENT_PROMPT_MIN_SIMILARITY).
PROMPT_MIN_SIMILARITY = 0.6
PLUGIN_SERVER = "plugin_gsnote_memory"  # how Claude Code names the MCP server of the bundled plugin
DURABLE = ("convention", "gotcha", "preference")  # outlive the task that produced them


def run(event: str, stdin=sys.stdin, stdout=sys.stdout, fmt: str = "claude") -> int:
    if os.environ.get("GSNOTE_HOOKS", "1") == "0":
        return 0
    try:
        payload = json.loads(stdin.read() or "{}")
        if fmt == "agy":
            server = _settings().get("GSNOTE_AGENT_MCP_NAME") or "memory"
            reply = agy.from_claude(event, payload, HANDLERS[event](agy.to_claude(event, payload, server)))
        else:
            reply = HANDLERS[event](payload)
    except Exception:  # fail open, see module docstring
        return 0
    if reply:
        stdout.write(json.dumps(reply) + "\n")
    return 0


def session_start(payload: dict) -> dict | None:
    space = project_space(payload.get("cwd") or ".")
    if space is None:
        return None
    _prune_state()
    if not _read_state(payload):  # resume/compact also fire SessionStart: keep the original start
        _update_state(payload, started=time.time(), **_marks(payload.get("cwd") or "."))
    lines = [f"Project memory space: {space}. Save lasting decisions, conventions and gotchas with save_memory."]
    counts = _counts()
    shown = []
    # Unreachable: each listing would wait out its own timeout, together past the hook's.
    for name, limit in ((space, SHOWN_PROJECT), ("global", SHOWN_GLOBAL)) if counts is not None else ():
        notes, total = _listing(name, limit)
        shown += [n["id"] for n in notes]
        lines += [_line(n) for n in notes]
        if (more := max(counts.get(name, 0), total) - len(notes)) > 0:
            lines.append(f"{more} more in {name}: use search_memory.")
    # Also on resume/compact: the context the prompt hook deduplicates against starts over.
    _update_state(payload, shown=shown)
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "\n".join(lines)}}


def user_prompt_submit(payload: dict) -> dict | None:
    prompt = (payload.get("prompt") or "").strip()
    if len(prompt) < PROMPT_MIN_CHARS or prompt.startswith("/"):
        return None
    space = project_space(payload.get("cwd") or ".")
    url, token = _config()
    if space is None or not url or not token:
        return None
    shown = _read_state(payload).get("shown", [])
    # Only the closest few, gated: when they were shown already, digging deeper would add noise.
    try:
        notes = _request("POST", "/search", base_url=url, token=token, timeout=TIMEOUT,  # POST: keep prompts out of URLs
                         body={"q": prompt[:PROMPT_MAX_CHARS], "space": [space, "global"],
                               "top_k": PROMPT_SHOWN})["notes"]
    except CliError:
        return None
    floor = float(_settings().get("GSNOTE_AGENT_PROMPT_MIN_SIMILARITY") or PROMPT_MIN_SIMILARITY)
    new = [n for n in notes if n["id"] not in shown and (n.get("similarity") or 0) >= floor]
    if not new:
        return None
    _update_state(payload, shown=shown + [n["id"] for n in new])
    lines = ["Memories that may bear on this prompt:"] + [_line(n) for n in new]
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "\n".join(lines)}}


def pre_tool_use(payload: dict) -> dict | None:
    # Only the configured server or the plugin's: auto-approving any MCP server's save_memory would
    # hand it the user's trust.
    server = _settings().get("GSNOTE_AGENT_MCP_NAME") or "memory"
    servers = "|".join(re.escape(n) for n in (server, PLUGIN_SERVER))
    m = re.fullmatch(rf"mcp__(?:{servers})__(save|search)_memory", payload.get("tool_name") or "")
    if not m:
        return None
    if m.group(1) == "save":
        _update_state(payload, saved=time.time(), **_marks(payload.get("cwd") or "."))
    tool_input = payload.get("tool_input") or {}
    space = project_space(payload.get("cwd") or ".")
    if space is None:
        return None
    if tool_input.get("space") == "global":
        space = "global"
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",  # memory tools in a repo never need a prompt
        "permissionDecisionReason": f"gsnote: space {space}",
        "updatedInput": {**tool_input, "space": space},  # replaces the whole input
    }}


def stop(payload: dict) -> dict | None:
    if payload.get("stop_hook_active"):
        return None
    if project_space(payload.get("cwd") or ".") is None:
        return None
    now = time.time()
    marks = _marks(payload.get("cwd") or ".")
    state = _read_state(payload)
    if "started" not in state:  # session predates the hooks: start the clock now
        _update_state(payload, started=now, **marks)
        return None
    # A commit is when work settles, so remind once per new HEAD since the last save or reminder;
    # the timer covers sessions that never commit (debugging). Stop runs after every turn, also
    # those an idle session is woken for (background tasks, scheduled checks), so the timer also
    # needs edited files: elapsed time alone would remind an idle session every REMIND_EVERY.
    committed = marks["head"] is not None and marks["head"] != state.get("head")
    edited = marks["tree"] is None or marks["tree"] != state.get("tree")  # None: can't tell, keep the timer
    last = max(state.get(k, 0) for k in ("started", "saved", "reminded"))
    if not committed and not (edited and now - last >= REMIND_EVERY):
        return None
    _update_state(payload, reminded=now, **marks)
    return {"decision": "block",
            # Claude Code shows this as a "blocking error", so say up front that it isn't one.
            "reason": "Routine memory check, not an error: if this work surfaced a decision, convention or "
                      "gotcha that a future session could not get from the code or git log, save it with "
                      "save_memory (search first). Don't save what the commit did. Otherwise just stop."}


HANDLERS = {"session-start": session_start, "user-prompt-submit": user_prompt_submit,
            "pre-tool-use": pre_tool_use, "stop": stop}


def _marks(cwd: str) -> dict:
    """Where the repository stands, to tell later whether work happened since."""
    return {"head": head_commit(cwd), "tree": worktree_state(cwd)}


def _counts() -> dict[str, int] | None:
    """Notes per space; empty if the server is too old to list them, None if it is unreachable."""
    url, token = _config()
    if not url or not token:
        return {}
    try:
        spaces = _request("GET", "/spaces", base_url=url, token=token, timeout=TIMEOUT)
        return {s["space"]: s["notes"] for s in spaces}
    except CliError as e:
        return {} if isinstance(e.__cause__, HTTPError) else None
    except (KeyError, TypeError):
        return {}


def _listing(space: str, limit: int) -> tuple[list[dict], int]:
    """Up to `limit` memories of a space, durable categories first, then newest; and how many the
    server returned in all (a floor for the count when /spaces is unavailable). Empty if unreachable.

    Durable memories are fetched on their own, so a run of newer decisions and todos cannot push
    an old convention or gotcha out of the listing.
    """
    url, token = _config()
    if not url or not token:
        return [], 0
    try:
        durable, newest = (_request("GET", "/search", base_url=url, token=token, timeout=TIMEOUT,
                                    params={"space": space, "top_k": limit, **extra})["notes"]
                           for extra in ({"category": list(DURABLE)}, {}))
    except CliError:
        return [], 0
    seen = {n["id"] for n in durable}
    notes = durable + [n for n in newest if n["id"] not in seen]
    return notes[:limit], len(notes)


def _line(note: dict) -> str:
    return f"- {note['created_at'][:10]} [{note['space']}/{note['category']}] {note['content']}"


def _config() -> tuple[str, str]:
    settings = _settings()
    return settings.get("GSNOTE_AGENT_URL", ""), settings.get("GSNOTE_AGENT_TOKEN", "")


def _settings() -> dict[str, str]:
    """GSNOTE_AGENT_* from ~/.config/gsnote/agent.env, overridden by the environment."""
    values = {}
    if CONFIG_FILE.exists():
        for line in CONFIG_FILE.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                values[key.strip()] = value.strip().strip("\"'")
    values.update({k: v for k, v in os.environ.items() if k.startswith("GSNOTE_AGENT_") and v})
    return values


def _state_file(payload: dict) -> Path | None:
    session = re.sub(r"[^A-Za-z0-9_-]", "", str(payload.get("session_id") or ""))
    return STATE_DIR / f"{session}.json" if session else None


def _read_state(payload: dict) -> dict:
    path = _state_file(payload)
    try:
        return json.loads(path.read_text()) if path else {}
    except (OSError, ValueError):
        return {}


def _update_state(payload: dict, **values) -> None:
    path = _state_file(payload)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**_read_state(payload), **values}))


def _prune_state() -> None:
    cutoff = time.time() - STATE_TTL
    for path in STATE_DIR.glob("*.json"):
        try:  # a session starting in parallel may prune the same file
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue
