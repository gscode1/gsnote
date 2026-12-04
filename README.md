# gsnote

[![Tests](https://github.com/gscode1/gsnote/actions/workflows/test.yml/badge.svg)](https://github.com/gscode1/gsnote/actions/workflows/test.yml)

Self-hosted memory for you and your coding agents, over MCP (there is also an HTTP API and a CLI). It runs in two roles, each its own instance:

- **Personal notes:** you tell any agent to remember something; later you or any other agent can search for it.
- **Agent memory:** coding agents save project decisions, conventions and gotchas on their own, one space per git repository, and every agent on every host gets them at the start of a session.

It is for people who want their own memory without handing it to a third party.

- **No LLM, no keys.** Embeddings run locally (fastembed, `bge-large` by default). The only secret is your own `API_TOKEN`.
- **One SQLite file.** [sqlite-vec](https://github.com/asg017/sqlite-vec) for vectors, FTS5 for keywords, fused with Reciprocal Rank Fusion. Easy to back up and export.
- **Time-aware search.** `since` / `until` filters (whole days in your `TIMEZONE`) let the calling agent answer "what did I note last week?".
- **Spaces.** Notes belong to a space (`work`, `personal`, a project name) and have a free-form category.
- **Agent hooks.** With `GSNOTE_PROFILE=agent`, [hooks](#agent-hooks) for Claude Code, Codex, Antigravity CLI, pi and opencode pin the project space, load key memories at session start and remind agents to save after a commit. `save_memory` points out near-duplicates.

Apache-2.0.

![How coding agents connect to gsnote: MCP to the notes and agent-memory instances, hooks to agent memory over HTTP; inside, local embeddings, hybrid search and one SQLite file](assets/flow.svg)

## Quick start

```bash
git clone https://github.com/gscode1/gsnote && cd gsnote
cp .env.example .env
# set NOTES_API_TOKEN and MEMORY_API_TOKEN in .env, e.g.: openssl rand -hex 32
docker compose up -d
curl localhost:8000/health   # notes; agent memory is on :8001
```

This starts two instances from the published image, both bound to localhost: `gsnote` (personal notes, port 8000, `gsnote-data` volume) and `memory` (the [agent memory profile](#agent-memory-profile), port 8001, `memory-data` volume). The first start downloads the embedding model (about 1.3 GB) once into the shared `gsnote-models` volume; `/ready` returns 503 until it is loaded, and `memory` starts after `gsnote` is ready.

Without Docker: `uv sync --extra server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000`. To run your own build with Compose, `docker build -t ghcr.io/gscode1/gsnote:latest .` first.

## Connect your agent

The MCP endpoint is `http://localhost:8000/mcp` (streamable HTTP, same bearer token as the API).

Claude Code:

```bash
claude mcp add --transport http gsnote http://localhost:8000/mcp \
  --header "Authorization: Bearer $API_TOKEN"
```

Add `--scope user` to make it available in every project.

Other MCP clients: add an HTTP/streamable-HTTP server with the URL `http://localhost:8000/mcp` and the header `Authorization: Bearer <your API_TOKEN>`. The exact config format depends on the client; for example:

```json
{
  "mcpServers": {
    "gsnote": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer <your API_TOKEN>" }
    }
  }
}
```

### Tools

| Tool | What it does |
|---|---|
| `save_note` | Save a note (`content`, optional `space`, `category`) |
| `search_notes` | Hybrid search; optional `query`, `space`, `category`, `since`, `until`, `limit`, `broad`. No query lists newest matching notes. `broad=true` skips the relevance gate (see `RETRIEVAL_GATE`) for open-ended questions about preferences, habits or history that span many notes. Returns today's date and timezone so the agent can resolve "last week" |
| `list_spaces` | List spaces with note counts |
| `delete_note` | Permanently delete a note by id |

### Example

> **You:** save that we decided to move the API to Postgres in work
>
> **Agent:** *(calls `save_note` with space `work`, category `decision`)* Saved.
>
> *a week later, in any agent:*
>
> **You:** what did I note last week?
>
> **Agent:** *(calls `search_notes` with `since`/`until` for last week)* On Tuesday you noted that you decided to move the API to Postgres.

### Agent memory profile

A second instance started with `GSNOTE_PROFILE=agent` serves project memory for coding agents instead of personal notes. Run it next to your notes instance, with its own database and token. It serves `save_memory`, `search_memory`, `list_spaces` and `delete_memory`, with instructions telling agents to save decisions, conventions and gotchas on their own. The different tool names keep an agent that has both servers connected from mixing up your notes and its memory. `save_memory` needs an explicit space and refuses `default`. Use one space per project and `global` for preferences that apply everywhere. The HTTP API and CLI work the same on both profiles.

| Tool | What it does |
|---|---|
| `save_memory` | Save a memory (`content`, `space`, optional `category`: `decision`, `convention`, `gotcha`, `todo` or `preference`). Lists close existing memories as `similar` (see `DUPLICATE_MIN_SIMILARITY`) |
| `search_memory` | Same as `search_notes` |
| `list_spaces` | List spaces with note counts |
| `delete_memory` | Permanently delete a memory by id |

Compose already runs it as the `memory` service on `localhost:8001`, with its own database and `MEMORY_API_TOKEN`. In Kubernetes, install a second release in its own namespace (the chart's resource names are fixed) with `config.GSNOTE_PROFILE: agent`. Then connect it as `memory` and add the [agent hooks](#agent-hooks).

## CLI

`gsnote` is a thin client over the HTTP API (a stdlib-only base install: `uv tool install git+https://github.com/gscode1/gsnote`; `uv run gsnote ...` from a checkout). It takes the URL and token from `--url`/`--token`, then `GSNOTE_URL`/`API_TOKEN`, then `~/.config/gsnote/notes.env` (same keys; default URL `http://localhost:8000`). `--agent` uses the agent-memory instance instead: `GSNOTE_AGENT_URL`/`GSNOTE_AGENT_TOKEN` or `~/.config/gsnote/agent.env`, the file the [agent hooks](#agent-hooks) read. `--json` works on every command.

```bash
gsnote health                     # prints the server URL it checked
gsnote add "Decided to move the API to Postgres" --space work --category decision
echo "from a pipe" | gsnote add
gsnote search "postgres" --space work --since 2026-11-01 --until 2026-11-07 --top-k 5
gsnote search --since 2026-11-01          # no query: newest matching notes
gsnote spaces
gsnote stats --days 30 [--space work]   # usage and search quality, see Stats
gsnote delete <id>
gsnote export -o gsnote-export.json
gsnote import gsnote-export.json
```

`gsnote project-space [path]` prints the agent-memory space for a git repository: one space per repository, the same for every clone, worktree, branch and host. It comes from the `origin` path (`git@github.com:gscode1/gsnote.git` → `gscode1-gsnote`; host and credentials ignored; names over 32 characters are shortened with a hash). Override per clone with `git config gsnote.space <name>` or per process with `GSNOTE_SPACE`. Without a usable remote it falls back to `local-<repo dir>`, which is not stable across hosts. `default` and `global` are never derived.

Because the host is ignored, `github.com/o/r` and `gitlab.com/o/r` share a space (mirrors usually should), and so do the rare pairs that differ only in punctuation (`a/b-c` and `a-b/c`). Use `gsnote.space` to separate them.

`search` also takes `--category` and `--broad` (skip the relevance gate). `since`/`until` accept `YYYY-MM-DD` or an ISO-8601 datetime, inclusive.

## Agent hooks

For an instance run with `GSNOTE_PROFILE=agent`, `gsnote hook <event>` gives coding agents automatic project memory. The agent runs the hooks on its own host; the server never contacts the agent. Install the CLI on each host (`uv tool install git+https://github.com/gscode1/gsnote`) and put the agent instance's URL and token in `~/.config/gsnote/agent.env` (mode 600):

```bash
GSNOTE_AGENT_URL=https://memory.example.com
GSNOTE_AGENT_TOKEN=<token>
# GSNOTE_AGENT_MCP_NAME=memory   # the name you connect the MCP server under
```

| Hook | What it does |
|---|---|
| `session-start` | Tells the agent its [project space](#cli) and lists up to 15 memories there and 5 in `global` (conventions, gotchas and preferences first, then the newest) and counts the rest |
| `pre-tool-use` | Sets `space` of `save_memory`/`search_memory` to the project space (`global` is left alone). Needs only git |
| `stop` | Asks the agent to save what the work settled: once after each new commit (any `HEAD` change, so a pull or checkout counts too) unless it saved since, otherwise after 30 minutes without a save or reminder |

Hooks never block the agent: on any error (server down, no config, not a git repository) they print nothing. `GSNOTE_HOOKS=0` turns them off, e.g. for headless runs.

Claude Code: install the plugin, which bundles the MCP server and the three hooks:

```bash
claude plugin marketplace add gscode1/gsnote
claude plugin install gsnote@gsnote
```

Claude Code asks for the instance URL once (same value as `GSNOTE_AGENT_URL`, without `/mcp`). The token is never copied: the plugin's `headersHelper` runs `gsnote mcp-headers`, which reads it from `agent.env`. If the `gsnote` CLI is missing the hooks do nothing. Remove an older manual setup first (`claude mcp remove memory` and the hooks in `~/.claude/settings.json`), otherwise Claude Code ignores the plugin's server as a duplicate and the hooks run twice.

Manual alternative, without the plugin: connect the MCP server as `memory` (or set `GSNOTE_AGENT_MCP_NAME`) and add the hooks to `~/.claude/settings.json`:

```bash
claude mcp add --scope user --transport http memory https://memory.example.com/mcp \
  --header "Authorization: Bearer $GSNOTE_AGENT_TOKEN"
```

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "gsnote hook session-start", "timeout": 10}]}],
    "PreToolUse": [{"matcher": "mcp__memory__(save|search)_memory",
                    "hooks": [{"type": "command", "command": "gsnote hook pre-tool-use", "timeout": 10}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "gsnote hook stop", "timeout": 10}]}]
  }
}
```

In a git repository the `pre-tool-use` hook also approves `save_memory` and `search_memory` of that server (no other), so they run without a permission prompt; `delete_memory` still asks.

Codex: same hooks and JSON. Put the three entries above into `~/.codex/hooks.json` (hooks must be reviewed/trusted in `/hooks` before they run) and add the server to `~/.codex/config.toml`:

```toml
[mcp_servers.memory]
url = "https://memory.example.com/mcp"
bearer_token_env_var = "GSNOTE_AGENT_TOKEN" # or http_headers = { Authorization = "Bearer <token>" } for the desktop app
```

Antigravity CLI (agy): its hooks use their own JSON, so add `--format agy`. In `~/.gemini/config/hooks.json`:

```json
{
  "gsnote-memory": {
    "SessionStart": [{"type": "command", "command": "gsnote hook session-start --format agy", "timeout": 10}],
    "PreToolUse": [{"matcher": "call_mcp_tool|mcp_memory_.*",
                    "hooks": [{"type": "command", "command": "gsnote hook pre-tool-use --format agy", "timeout": 10}]}],
    "Stop": [{"type": "command", "command": "gsnote hook stop --format agy", "timeout": 10}]
  }
}
```

and the server in `~/.gemini/config/mcp_config.json` (`"memory": {"serverUrl": "https://memory.example.com/mcp", "headers": {"Authorization": "Bearer <token>"}}`; keep the file mode 600).

pi (1.7+): connect the server with `direct` exposure (the hooks only see direct tool calls) and install the adapter extension, which runs the same `gsnote hook` commands:

```bash
pi mcp add memory --url https://memory.example.com/mcp --exposure direct \
  --header 'Authorization=!. ~/.config/gsnote/agent.env && echo "Bearer $GSNOTE_AGENT_TOKEN"'
cp integrations/pi/gsnote-memory.ts ~/.pi/agent/extensions/
```

The `!` header runs a command, so the token stays in `agent.env` and out of `mcp.json`. The extension injects the session-start context with the first prompt, pins the space before `save_memory`/`search_memory`, and adds the stop reminder as one extra turn.

opencode (2.x): add both servers to `~/.config/opencode/opencode.json`. `{env:...}` is resolved by opencode's background service from its own environment, so start opencode (and with it the service) from a shell that exports `API_TOKEN` and `GSNOTE_AGENT_TOKEN`, e.g. a wrapper that sources your env files, and keep the tokens out of the config:

```json
{
  "mcp": {
    "servers": {
      "gsnote": {"type": "remote", "url": "https://notes.example.com/mcp",
                 "headers": {"Authorization": "Bearer {env:API_TOKEN}"}},
      "memory": {"type": "remote", "url": "https://memory.example.com/mcp",
                 "headers": {"Authorization": "Bearer {env:GSNOTE_AGENT_TOKEN}"}}
    }
  }
}
```

Then install the adapter plugin, which runs the same `gsnote hook` commands:

```bash
mkdir -p ~/.config/opencode/plugins
cp integrations/opencode/gsnote-memory.ts ~/.config/opencode/plugins/
```

The plugin adds the session-start context to the system prompt, pins the space before `memory_save_memory`/`memory_search_memory` (opencode names MCP tools `<server>_<tool>`, also inside Code Mode), and sends the stop reminder as one extra turn just before the session goes idle. Subagent sessions get no hooks. It uses the opencode 2 plugin API; 1.x does not load it.

## HTTP API

All routes except `/health` and `/ready` need `Authorization: Bearer $API_TOKEN`. If `API_TOKEN` is empty they return 503.

| Route | Purpose |
|---|---|
| `GET /health` | Liveness (no auth) |
| `GET /ready` | Readiness (no auth): 200 once the embedding model is loaded, 503 while it loads |
| `POST /capture` | Save a note: `{content, space?, category?, source?}` |
| `GET /search` | `q`, `space`, `category`, `since`, `until`, `top_k` (1–50), `broad` (`true` skips the relevance gate) |
| `GET /spaces` | Spaces with counts |
| `GET /stats` | Usage and search-quality stats: `days` (1–90, default 30), `space` |
| `DELETE /notes/{id}` | Delete a note |
| `GET /export` | All notes as JSON |
| `POST /import` | Import an export file (skips existing ids) |
| `/mcp` | MCP endpoint |

## Config

Environment variables (or `.env`); full list in [`.env.example`](.env.example).

| Variable | Default | What it does |
|---|---|---|
| `GSNOTE_PROFILE` | `notes` | `notes` or `agent`: which MCP tool set the instance serves (see [Agent memory profile](#agent-memory-profile)) |
| `API_TOKEN` | empty | Bearer token for the API and `/mcp`. Empty disables them (fail closed) |
| `TIMEZONE` | `UTC` | IANA name; date-only `since`/`until` mean whole days here |
| `DB_PATH` | `./data/gsnote.db` | SQLite file (`/data/gsnote.db` in Compose) |
| `EMBEDDING_PROVIDER` | `local` | `local` (in-process) or `api` (OpenAI-compatible `/embeddings` endpoint) |
| `EMBEDDING_MODEL` | `BAAI/bge-large-en-v1.5` | Model name. For Polish or other non-English notes use a multilingual model: `intfloat/multilingual-e5-large` (`EMBEDDING_DIM=1024`, prefixes are automatic; set `RETRIEVAL_RELATIVE_GAP=0.03`, its scores are bunched together). Alternatives: `jinaai/jina-embeddings-v3` (1024; CC-BY-NC license, large, slow) and `sentence-transformers/paraphrase-multilingual-mpnet-base-v2` (768; fast, short input limit). Changing the model on a populated database needs `python -m app.reindex` ([details](#changing-the-embedding-model)) |
| `EMBEDDING_DIM` | `1024` | Must match the model. Changing it on a populated database needs `python -m app.reindex` ([details](#changing-the-embedding-model)) |
| `EMBEDDING_WARMUP` | `true` | Load the local model in the background at startup, so the first request does not wait for the download. `GET /ready` returns 503 until it is loaded (with `false` it reports ready at once). Ignored for `EMBEDDING_PROVIDER=api` |
| `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` | empty | For `EMBEDDING_PROVIDER=api` (key optional) |
| `EMBEDDING_QUERY_PREFIX` | auto | Text prepended to search queries only (so changing it needs no re-embedding). Unset: `Represent this sentence for searching relevant passages: ` for `BAAI/bge-*-en-v1.5`, nothing for other models. `query: ` for `intfloat/*e5*`, nothing for other models. Set it empty to disable |
| `EMBEDDING_DOCUMENT_PREFIX` | auto | Same, for stored notes only (never queries). Unset: `passage: ` for `intfloat/*e5*`, nothing for other models (bge and jina need none). Set it empty to disable. Changing it on a populated database needs `python -m app.reindex` ([details](#changing-the-embedding-model)) |
| `RETRIEVAL_TOP_K` | `8` | Maximum number of results |
| `RETRIEVAL_CANDIDATE_N` | `50` | Candidates per ranker before fusion |
| `RETRIEVAL_GATE` | `true` | Relevance gate for query searches: return only plausibly relevant notes (at most the limit, possibly none). `false` always returns the top results. A search can skip the gate per call with `broad=true` (MCP `search_notes`, `GET /search`, CLI `--broad`). Listing without a query is never gated |
| `RETRIEVAL_MIN_SIMILARITY` | auto | Gate: drop notes below this cosine similarity to the query. Auto: `0.45` for `BAAI/bge-*-en-v1.5`, off for other models (their score scales differ, so set it yourself). `0` = off. Higher is stricter |
| `RETRIEVAL_RELATIVE_GAP` | `0.2` | Gate: drop notes whose similarity is more than this below the best match. `0` = off. Lower is stricter (`0.1` is a good tighter setting for mostly-English notes). The scale depends on the model: `intfloat/multilingual-e5-large` scores cluster between about 0.75 and 0.9, so `0.2` never filters anything there; use about `0.03` |
| `DUPLICATE_MIN_SIMILARITY` | auto | Agent profile: `save_memory` also returns up to 3 existing memories in the same space at least this similar to the new one (`similar`: id, date, content cut to 160 characters), so the agent can delete a duplicate or superseded one. Auto: `0.85` for `BAAI/bge-*-en-v1.5`, `0.92` for `intfloat/*e5*`, off for other models. `0` = off |
| `RRF_K` | `60` | RRF constant |
| `STATS_ENABLED` | `true` | Log search metadata for `gsnote stats` (see [Stats](#stats)). `false` logs nothing; `/stats` still reports the note inventory |
| `LITESTREAM_ENABLED`, `S3_*` | off | Optional backup, see below |

## Stats

`gsnote stats [--days N] [--space S]` (`GET /stats`) shows what is stored and how well search is working, to help tune the relevance gate. Every search and `save_memory` call is logged as metadata only (time, caller, space, category, result count, best similarity, whether it had a query); the query text is not stored.

- **Notes**: totals, notes added in the window (imports included), by category and source.
- **Searches**: queries vs. listings (no query), by caller (`mcp` or `http`; the CLI and hooks both use HTTP). The rates below count queries only.
- **empty**: the gate returned nothing. Can be correct for a question with no answer in the notes.
- **weak**: results whose best similarity is within 0.05 of the gate floor (`RETRIEVAL_MIN_SIMILARITY`), i.e. barely passed. Not shown when the gate has no floor.
- **broad**: searches that skipped the gate.
- **retries**: another query in the same space by the same caller within 2 minutes, often a sign the first one missed (but also counts follow-up questions).
- **missed duplicates**: `save_memory` returned similar memories after a search in the same space within 10 minutes, so the search did not surface what already existed.

Retries and missed duplicates are time-window heuristics. MCP is stateless, so concurrent agents blur them. Logging starts when the feature is first deployed (shown as "logging since"). Entries are pruned after 90 days, are not part of `/export`, and are cleared by `python -m app.reindex` (similarities from another model mean nothing). Set `STATS_ENABLED=false` to turn logging off. The stats tables are added by a one-way migration: an older image refuses a database that has been upgraded.

## Changing the embedding model

The database records the embedding config its vectors were built with (`EMBEDDING_MODEL`, `EMBEDDING_DIM` and the effective `EMBEDDING_DOCUMENT_PREFIX`). If the settings no longer match (say you switch to `intfloat/multilingual-e5-large`), the server still starts but logs an error and refuses `save_note`/`POST /capture`/`POST /import` and query searches (HTTP 503, MCP tool error), because mixing vector spaces gives silently wrong results. Listing without a query, `delete`, `export` and `spaces` keep working. To switch:

```bash
docker compose stop
# edit .env: EMBEDDING_MODEL, EMBEDDING_DIM, ...
# repeat for each service (gsnote = notes, memory = agent memory):
docker compose run --rm gsnote python -m app.reindex --dry-run   # optional: recorded vs new config, note count
docker compose run --rm gsnote python -m app.reindex
docker compose up -d
```

Without Docker: `uv run --extra server python -m app.reindex` (`gsnote-reindex` also needs the `server` extra) with `DB_PATH` and the new `EMBEDDING_*` set. In Kubernetes, scale the Deployment to 0 and run the same command in a one-off pod with the same PVC and env.

The command re-embeds every note with the current settings (progress is printed; the first run with a new model downloads it) into a staging table, then swaps it in with one transaction together with the recorded config. The old vectors stay untouched until that swap, so an interrupted run changes nothing and you can just rerun it. Run it with the server stopped. Changing `EMBEDDING_QUERY_PREFIX` needs no reindex. A database from before this feature has its current settings recorded on first start (assumed to match; if its vector dimension differs from `EMBEDDING_DIM` it counts as a mismatch). To go back instead, restore the old settings.

## Kubernetes (Helm)

```bash
cp charts/gsnote/values.yaml my-secrets.yaml   # set image and secrets.API_TOKEN (gitignored)
helm install gsnote charts/gsnote -n gsnote --create-namespace -f my-secrets.yaml
```

Single replica (SQLite is single-writer) with a PVC for the DB and the model cache.

## Backup (optional)

Off by default. Set `LITESTREAM_ENABLED=true` plus the `S3_*` variables and restart; [Litestream](https://litestream.io) replicates the DB to S3 under `S3_PATH` (default `gsnote`; Compose uses `gsnote` and `gsnote-memory`, so the two instances never share a replica). On container start with Litestream enabled and no local DB, it restores from the replica. `scripts/test_backup_restore.sh` exercises this against a local replica.

## Upgrading from the bot version

The old Telegram/Slack bot is gone; its last version is git tag `v0-bot`. Its database cannot be opened by this version (it refuses with an explanatory error). To keep your notes:

1. With the old version running, export: `curl -H "Authorization: Bearer $API_TOKEN" http://localhost:8000/export -o gsnote-export.json`
2. Start the new version with a new `DB_PATH` (or a fresh volume).
3. `gsnote import gsnote-export.json`

Both export formats (v1 from the bot, v2) are accepted; soft-deleted notes are skipped.

## Privacy

Everything stays on your machine. The only outbound traffic is downloading the embedding model on first start, or calls to your own endpoint if `EMBEDDING_PROVIDER=api`. See [`SECURITY.md`](SECURITY.md).

## Develop

```bash
uv sync --extra dev
uv run pytest
uv run python -m eval.run_eval   # retrieval quality eval
```

See [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

Apache-2.0, see [`LICENSE`](LICENSE).
