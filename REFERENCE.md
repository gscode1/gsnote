# Reference

Everything beyond the [quick start](README.md#quick-start). Contents: [Notes tools](#notes-tools), [Agent memory profile](#agent-memory-profile), [CLI](#cli), [Agent hooks](#agent-hooks), [HTTP API](#http-api), [Config](#config), [Stats](#stats), [Changing the embedding model](#changing-the-embedding-model), [Kubernetes (Helm)](#kubernetes-helm), [Backup](#backup-optional), [Privacy](#privacy), [Retrieval eval](#retrieval-eval).

## Notes tools

The notes instance serves MCP at `http://localhost:8000/mcp` (streamable HTTP, same bearer token as the API).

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

## Agent memory profile

A second instance started with `GSNOTE_PROFILE=agent` serves project memory for coding agents instead of user notes. Run it next to your notes instance, with its own database and token. It serves `save_memory`, `search_memory`, `list_spaces` and `delete_memory`, with instructions telling agents to save decisions, conventions and gotchas on their own. The different tool names keep an agent that has both servers connected from mixing up your notes and its memory. `save_memory` needs an explicit space and refuses `default`. Use one space per project and `global` for preferences that apply everywhere. The HTTP API and CLI work the same on both profiles.

| Tool | What it does |
|---|---|
| `save_memory` | Save a memory (`content`, `space`, optional `category`: `decision`, `convention`, `gotcha`, `todo` or `preference`; optional `supersedes`: ids of memories in the same space that it replaces, deleted in the same transaction). Lists close existing memories as `similar` (see `DUPLICATE_MIN_SIMILARITY`) |
| `search_memory` | Same as `search_notes`, except that searching a project space also returns `global` memories (agent profile) |
| `list_spaces` | List spaces with note counts |
| `delete_memory` | Permanently delete a memory by id |

Compose already runs it as the `memory` service on `localhost:8001`, with its own database and `MEMORY_API_TOKEN`. In Kubernetes, install a second release in its own namespace (the chart's resource names are fixed) with `config.GSNOTE_PROFILE: agent`. Then connect it as `memory` and add the [agent hooks](#agent-hooks).

## CLI

`gsnote` is a thin client over the HTTP API (a stdlib-only base install: `uv tool install git+https://github.com/gscode1/gsnote`; `uv run gsnote ...` from a checkout). It takes the URL and token from `--url`/`--token`, then `GSNOTE_URL`/`API_TOKEN`, then `~/.config/gsnote/notes.env` (same keys; default URL `http://localhost:8000`). `--agent` uses the agent-memory instance instead: `GSNOTE_AGENT_URL`/`GSNOTE_AGENT_TOKEN` or `~/.config/gsnote/agent.env`, the file the [agent hooks](#agent-hooks) read. `--json` works on every command.

`gsnote serve` runs the server itself, without Docker (needs the `server` extra: `uv tool install 'gsnote[server] @ git+https://github.com/gscode1/gsnote'`):

```bash
gsnote serve                        # user notes, 127.0.0.1:8000
gsnote serve --profile agent        # agent memory, 127.0.0.1:8001
```

Options: `--profile notes|agent`, `--port`, `--host` (default `127.0.0.1`), `--db PATH`. The token is read like the client does, from `API_TOKEN` / `~/.config/gsnote/notes.env` (notes) or `GSNOTE_AGENT_TOKEN` / `~/.config/gsnote/agent.env` (agent), and never from a flag, so it does not show up in `ps`; without one it exits and prints how to create it. Other settings keep their usual environment variables, which win over the defaults: `DB_PATH` (default `${XDG_DATA_HOME:-~/.local/share}/gsnote/<profile>.db`, `--db` overrides it), `TIMEZONE`, `EMBEDDING_*`. `FASTEMBED_CACHE_PATH` defaults to `${XDG_CACHE_HOME:-~/.cache}/gsnote/fastembed`, shared by both profiles, so the model (about 1.3 GB) is downloaded once and not into a temp dir the OS may wipe. One worker; run it under your own service manager if you want it at login.

```bash
gsnote health                     # prints the server URL it checked
gsnote add "Decided to move the API to Postgres" --space work --category decision
echo "from a pipe" | gsnote add
gsnote search "postgres" --space work --since 2026-11-01 --until 2026-11-07 --top-k 5
gsnote search --since 2026-11-01          # no query: newest matching notes
gsnote spaces
gsnote stats --days 30 [--space work]   # usage and search quality, see Stats
gsnote delete <id>
gsnote delete-space <space> [--yes]   # all notes in a space; irreversible
gsnote export -o gsnote-export.json
gsnote import gsnote-export.json
```

`gsnote project-space [path]` prints the agent-memory space for a git repository: one space per repository, the same for every clone, worktree, branch and host. It comes from the `origin` path (`git@github.com:gscode1/gsnote.git` → `gscode1-gsnote`; host and credentials ignored; names over 32 characters are shortened with a hash). Override per clone with `git config gsnote.space <name>` or per process with `GSNOTE_SPACE`. Without a usable remote it falls back to `local-<repo dir>`, which is not stable across hosts. `default` and `global` are never derived.

Because the host is ignored, `github.com/o/r` and `gitlab.com/o/r` share a space (mirrors usually should), and so do the rare pairs that differ only in punctuation (`a/b-c` and `a-b/c`). Use `gsnote.space` to separate them.

`delete-space` shows the note count and asks `[y/N]` first; `--yes` skips that. It exits non-zero and deletes nothing for an unknown space or a declined prompt. The `global` space (preferences for every project) is never skipped by `--yes`: you must type `global` at the prompt.

`search` also takes `--category` and `--broad` (skip the relevance gate). `since`/`until` accept `YYYY-MM-DD` or an ISO-8601 datetime, inclusive.

## Agent hooks

For an instance run with `GSNOTE_PROFILE=agent`, `gsnote hook <event>` gives coding agents automatic project memory. The agent runs the hooks on its own host; the server never contacts the agent. Install the CLI on each host (`uv tool install git+https://github.com/gscode1/gsnote`) and put the agent instance's URL and token in `~/.config/gsnote/agent.env` (mode 600):

```bash
GSNOTE_AGENT_URL=https://memory.example.com
GSNOTE_AGENT_TOKEN=<token>
# The name you connect the MCP server under (no comment after a value: it would be read as part of it)
# GSNOTE_AGENT_MCP_NAME=memory
# user-prompt-submit hook, see below
# GSNOTE_AGENT_PROMPT_MIN_SIMILARITY=0.6
```

| Hook | What it does |
|---|---|
| `session-start` | Tells the agent its [project space](#cli) and lists up to 15 memories there and 5 in `global` (conventions, gotchas and preferences first, however old, then the newest) and counts the rest |
| `user-prompt-submit` | Searches the project space and `global` with the prompt and adds those of the 3 closest memories that the session has not been shown yet and that reach a cosine similarity of `GSNOTE_AGENT_PROMPT_MIN_SIMILARITY` (default `0.6`, set for `bge-large-en-v1.5`; stricter than the search gate, because the agent did not ask). Skips prompts under 12 characters and slash commands. The prompt goes to your agent memory server in a request body; it is not stored or logged there. Claude Code only for now |
| `pre-tool-use` | Sets `space` of `save_memory`/`search_memory` to the project space (`global` is left alone). Needs only git |
| `stop` | Asks the agent to save what the work settled: once after each new commit (any `HEAD` change, so a pull or checkout counts too) unless it saved since, otherwise after 30 minutes without a save or reminder, if files changed since (so an idle session woken for background tasks is not reminded) |

Hooks never block the agent: on any error (server down, no config, not a git repository) they print nothing. `GSNOTE_HOOKS=0` turns them off, e.g. for headless runs.

Claude Code without the plugin: connect the MCP server as `memory` (or set `GSNOTE_AGENT_MCP_NAME`) and add the hooks to `~/.claude/settings.json`:

```bash
claude mcp add --scope user --transport http memory https://memory.example.com/mcp \
  --header "Authorization: Bearer $GSNOTE_AGENT_TOKEN"
```

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "gsnote hook session-start", "timeout": 10}]}],
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "gsnote hook user-prompt-submit", "timeout": 10}]}],
    "PreToolUse": [{"matcher": "mcp__memory__(save|search)_memory",
                    "hooks": [{"type": "command", "command": "gsnote hook pre-tool-use", "timeout": 10}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "gsnote hook stop", "timeout": 10}]}]
  }
}
```

In a git repository the `pre-tool-use` hook also approves `save_memory` and `search_memory` of that server (no other), so they run without a permission prompt; `delete_memory` still asks.

Setup for other agents: [Codex](integrations/codex/README.md), [Antigravity CLI](integrations/agy/README.md), [pi](integrations/pi/README.md), [opencode](integrations/opencode/README.md), [any MCP client](integrations/generic/README.md).

## HTTP API

All routes except `/health` and `/ready` need `Authorization: Bearer $API_TOKEN`. If `API_TOKEN` is empty they return 503.

| Route | Purpose |
|---|---|
| `GET /health` | Liveness (no auth) |
| `GET /ready` | Readiness (no auth): 200 once the embedding model is loaded, 503 while it loads |
| `POST /capture` | Save a note: `{content, space?, category?, source?}` |
| `GET /search` | `q`, `space`, `category`, `since`, `until`, `top_k` (1–50), `broad` (`true` skips the relevance gate). Repeat `space` or `category` to match any of several |
| `POST /search` | Same as `GET /search`, with a JSON body (`space` and `category` as lists), so the query stays out of URLs and access logs. The `user-prompt-submit` hook uses it |
| `GET /spaces` | Spaces with counts |
| `DELETE /spaces/{space}` | Delete a space and all its notes in one transaction (404 if it has none) |
| `GET /stats` | Usage and search-quality stats: `days` (1–90, default 30), `space` |
| `DELETE /notes/{id}` | Delete a note |
| `GET /export` | All notes as JSON |
| `POST /import` | Import an export file (skips existing ids) |
| `/mcp` | MCP endpoint |

## Config

Environment variables (or `.env`); full list in [`.env.example`](.env.example). Compose maps `NOTES_API_TOKEN` / `MEMORY_API_TOKEN` to `API_TOKEN` per instance.

| Variable | Default | What it does |
|---|---|---|
| `GSNOTE_PROFILE` | `notes` | `notes` or `agent`: which MCP tool set the instance serves (see [Agent memory profile](#agent-memory-profile)) |
| `API_TOKEN` | empty | Bearer token for the API and `/mcp`. Empty disables them (fail closed) |
| `TIMEZONE` | `UTC` | IANA name; date-only `since`/`until` mean whole days here |
| `DB_PATH` | `./data/gsnote.db` | SQLite file (`/data/gsnote.db` in Compose) |
| `EMBEDDING_PROVIDER` | `local` | `local` (in-process) or `api` (OpenAI-compatible `/embeddings` endpoint) |
| `EMBEDDING_MODEL` | `BAAI/bge-large-en-v1.5` | Model name. For Polish or other non-English notes use a multilingual model: `intfloat/multilingual-e5-large` (`EMBEDDING_DIM=1024`, prefixes are automatic; set `RETRIEVAL_RELATIVE_GAP=0.03`, its scores are bunched together). Alternatives: `jinaai/jina-embeddings-v3` (1024; CC-BY-NC license, large, slow) and `sentence-transformers/paraphrase-multilingual-mpnet-base-v2` (768; fast, short input limit). Changing the model on a populated database needs `python -m app.reindex` ([details](#changing-the-embedding-model)) |
| `EMBEDDING_DIM` | `1024` | Must match the model. Changing it on a populated database needs `python -m app.reindex` ([details](#changing-the-embedding-model)) |
| `EMBEDDING_WARMUP` | `true` | Load the local model in the background at startup, so the first request does not wait for the download. `GET /ready` returns 503 until it is loaded; a failed load is retried with backoff (with `false` it reports ready at once). Ignored for `EMBEDDING_PROVIDER=api` |
| `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` | empty | For `EMBEDDING_PROVIDER=api` (key optional) |
| `EMBEDDING_QUERY_PREFIX` | auto | Text prepended to search queries only (so changing it needs no re-embedding). Unset: `Represent this sentence for searching relevant passages: ` for `BAAI/bge-*-en-v1.5`, nothing for other models. `query: ` for `intfloat/*e5*`, nothing for other models. Set it empty to disable |
| `EMBEDDING_DOCUMENT_PREFIX` | auto | Same, for stored notes only (never queries). Unset: `passage: ` for `intfloat/*e5*`, nothing for other models (bge and jina need none). Set it empty to disable. Changing it on a populated database needs `python -m app.reindex` ([details](#changing-the-embedding-model)) |
| `RETRIEVAL_TOP_K` | `8` | Number of results when the HTTP API or CLI caller sets no limit. MCP search tools take `limit` (default 10) instead |
| `RETRIEVAL_CANDIDATE_N` | `50` | Candidates per ranker before fusion |
| `RETRIEVAL_GATE` | `true` | Relevance gate for query searches: return only plausibly relevant notes (at most the limit, possibly none). `false` always returns the top results. A search can skip the gate per call with `broad=true` (MCP `search_notes`, `GET /search`, CLI `--broad`). Listing without a query is never gated |
| `RETRIEVAL_MIN_SIMILARITY` | auto | Gate: drop notes below this cosine similarity to the query. Auto: `0.45` for `BAAI/bge-*-en-v1.5`, off for other models (their score scales differ, so set it yourself). `0` = off. Higher is stricter |
| `RETRIEVAL_RELATIVE_GAP` | `0.2` | Gate: drop notes whose similarity is more than this below the best match. `0` = off. Lower is stricter (`0.1` is a good tighter setting for mostly-English notes). The scale depends on the model: `intfloat/multilingual-e5-large` scores cluster between about 0.75 and 0.9, so `0.2` never filters anything there; use about `0.03` |
| `DUPLICATE_MIN_SIMILARITY` | auto | Agent profile: `save_memory` also returns up to 3 existing memories in the same space at least this similar to the new one (`similar`: id, date, content cut to 160 characters), so the agent can delete a duplicate or superseded one. Auto: `0.80` for `BAAI/bge-*-en-v1.5`, `0.92` for `intfloat/*e5*`, off for other models. `0` = off |
| `RRF_K` | `60` | RRF constant |
| `STATS_ENABLED` | `true` | Log search metadata for `gsnote stats` (see [Stats](#stats)). `false` logs nothing; `/stats` still reports the note inventory |
| `LITESTREAM_ENABLED`, `S3_*` | off | Optional backup, see [Backup](#backup-optional) |

## Stats

`gsnote stats [--days N] [--space S]` (`GET /stats`) shows what is stored and how well search is working, to help tune the relevance gate. Every search and `save_memory` call is logged as metadata only (time, caller, space, category, result count, best similarity, whether it had a query); the query text is not stored.

- **Notes**: totals, notes added in the window (by creation date, so imported notes count only if they were created in the window), by category and source.
- **Searches**: queries vs. listings (no query), by caller (`mcp` or `http`; the CLI and hooks both use HTTP). The rates below count queries only.
- **empty**: the gate returned nothing. Can be correct for a question with no answer in the notes.
- **weak**: results whose best similarity is within 0.05 of the gate floor (`RETRIEVAL_MIN_SIMILARITY`), i.e. barely passed. Broad searches are not counted. Not shown when the gate is off or has no floor.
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

Off by default. Set `LITESTREAM_ENABLED=true` plus the `S3_*` variables and restart; [Litestream](https://litestream.io) replicates the DB to S3 under `S3_PATH` (default `gsnote`; Compose uses `gsnote` and `gsnote-memory`, so the two instances never share a replica; with two Helm releases on one bucket, set `config.S3_PATH` on one of them). On container start with Litestream enabled and no local DB, it restores from the replica. `scripts/test_backup_restore.sh` exercises this against a local replica.

## Privacy

Everything stays on your machine. The only outbound traffic is downloading the embedding model on first start, or calls to your own endpoint if `EMBEDDING_PROVIDER=api`. See [`SECURITY.md`](SECURITY.md).

## Retrieval eval

`uv run --extra dev python -m eval.run_eval [set] [--model small|large] [--sweep]` seeds a hand-made set into a temporary database and reports precision@5 of hybrid, keyword-only and vector-only ranking, recall@5 with the relevance gate on and off, MRR, and how many no-answer queries return nothing. It is a regression check on small sets, not a benchmark. The sets, all invented:

- `eval/eval_set.json` (default): 12 generic notes, 8 queries.
- `eval/eval_set_mixed.json`: 48 Polish and English notes, 52 queries, 10 of them without an answer.
- `eval/eval_set_agent.json`: 40 English agent memories, 35 queries (7 without an answer, some hard negatives) and 71 labelled pairs for the `save_memory` duplicate check, scored at a range of thresholds.

`--model` defaults to `bge-small-en-v1.5` (a few seconds); `--model large` is the default server model, the one the bge thresholds are set for. `--sweep` grids `RRF_K`, `RETRIEVAL_MIN_SIMILARITY` and `RETRIEVAL_RELATIVE_GAP`. A set with `"expect_hybrid_best": false` gets a warning instead of the check that hybrid is never worse than keyword-only or vector-only (the agent set uses it). A private set in the same JSON format works too; keep it out of the repository.

Results on 2026-12-05:
- `eval_set.json`, small: recall@5 0.94, MRR 0.85.
- `eval_set_mixed.json`, small: recall@5 0.94, MRR 0.88.
- `eval_set_agent.json`, large: recall@5 0.96, MRR 0.90.
  - The gate never empties a no-answer query (0/7) at the default 0.45 floor. A floor of 0.55 empties 3/7 without losing recall, and a gap of 0.1 instead of 0.2 raises the precision of returned results from 0.38 to 0.71. `RRF_K` makes no difference.
  - Duplicate pairs (bge-large-en, 32 same fact, 39 different): same-fact scores 0.78-0.98 (median 0.89), different-fact 0.55-0.89 (median 0.69), so they overlap and the hardest negatives (sibling decisions with the same date or topic) score above some rewordings. Precision/recall at 0.75: 0.70/1.00, 0.78: 0.78/1.00, 0.80: 0.89/0.97, 0.82: 0.91/0.91, 0.85: 0.96/0.84. 0.80 has the best F1 and is kept: a false alarm only shows the agent a related memory, a miss leaves a duplicate.
  - Hybrid precision@5 is 0.17 against 0.18 for vector-only, so the agent set opts out of the check that hybrid is never worse: on two queries with two expected memories, keyword fusion pushed one of them out of the top 5.
