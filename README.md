# gsnote

[![Tests](https://github.com/gscode1/gsnote/actions/workflows/test.yml/badge.svg)](https://github.com/gscode1/gsnote/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Image](https://img.shields.io/badge/image-ghcr.io%2Fgscode1%2Fgsnote-blue)](https://github.com/gscode1/gsnote/pkgs/container/gsnote)

Shared, self-hosted memory for coding agents. Decisions, conventions and gotchas are saved per git repository and loaded at session start. Works over MCP, with an HTTP API and CLI.

**One memory across agents and machines:** gsnote is a server, so Claude Code, Codex, opencode, pi and Antigravity on your laptop, desktop and remote boxes all read and write the same memory over HTTP ([how](#one-memory-for-all-your-machines)).

**User notes, kept separate:** an optional second instance with its own MCP server, database and token. No agent gets it unless you connect it, so you can keep your notes to one agent you trust, for example one running a local model.

![Claude Code sessions using gsnote agent memory](assets/demo.gif)

*Real Claude Code sessions in this repository: a new session answers from project memory, the agent saves a decision on its own, and `gsnote stats` shows what is stored.*

## Why

- **No LLM, no API keys.** Embeddings run locally (fastembed, `bge-large` by default). The only secrets are your own tokens.
- **One SQLite file.** Vectors ([sqlite-vec](https://github.com/asg017/sqlite-vec)) and keywords (FTS5) in one database that is easy to back up and export.
- **Works across agents and machines.** A gotcha one agent learns on your laptop shows up at the next session start in another agent on your desktop.
- **Why not `CLAUDE.md` or built-in memory?** `CLAUDE.md` is per-repo text you maintain by hand, and one agent reads it. gsnote is searchable, written by the agents themselves, shared across agents and hosts, and warns about near-duplicates when saving.

## Quick start

```bash
git clone https://github.com/gscode1/gsnote && cd gsnote
cp .env.example .env
# set NOTES_API_TOKEN and MEMORY_API_TOKEN in .env, e.g.: openssl rand -hex 32
docker compose up -d
curl localhost:8001/ready   # 503 until the embedding model is loaded
```

This starts two instances on localhost: `gsnote` (user notes, `:8000`) and `memory` (agent memory, `:8001`), each with its own database and token. The first start downloads the embedding model (about 1.3 GB) once.

Without Docker, as a plain program (needs [uv](https://docs.astral.sh/uv/)):

```bash
uv tool install 'gsnote[server] @ git+https://github.com/gscode1/gsnote'
mkdir -p ~/.config/gsnote
printf 'GSNOTE_AGENT_URL=http://localhost:8001\nGSNOTE_AGENT_TOKEN=%s\n' "$(openssl rand -hex 32)" >> ~/.config/gsnote/agent.env && chmod 600 ~/.config/gsnote/agent.env
gsnote serve --profile agent    # agent memory on 127.0.0.1:8001
```

For user notes, put `API_TOKEN=...` in `~/.config/gsnote/notes.env` and run `gsnote serve` (`:8000`). Details in [REFERENCE.md](REFERENCE.md#cli).

### One memory for all your machines

Run it once where every machine can reach it (a home server, a VPS, a Tailscale node) and point each machine at that URL instead of `localhost`. The ports are bound to localhost on purpose, so put a TLS reverse proxy or a private network in front (see [SECURITY.md](SECURITY.md)). The same repository maps to the same space on every machine, because the space comes from the `origin` remote, so a session on your desktop picks up what an agent saved on your laptop.

## Connect Claude Code

Agent memory, via the plugin. It bundles the MCP server and the four hooks.

```bash
uv tool install git+https://github.com/gscode1/gsnote     # the gsnote CLI
# Docker setup only; with gsnote serve, agent.env already holds the URL and token
mkdir -p ~/.config/gsnote && cat > ~/.config/gsnote/agent.env <<EOF
GSNOTE_AGENT_URL=http://localhost:8001
GSNOTE_AGENT_TOKEN=<your MEMORY_API_TOKEN>
EOF
chmod 600 ~/.config/gsnote/agent.env
claude plugin marketplace add gscode1/gsnote
claude plugin install gsnote@gsnote
```

Claude Code asks for the agent URL once (`http://localhost:8001`, without `/mcp`). The token is never copied into Claude Code's config: the plugin reads it from `agent.env` through `gsnote mcp-headers`. Repeat these steps on each machine, with the shared URL if you [run it centrally](#one-memory-for-all-your-machines).

Already set up by hand? Run `claude mcp remove memory` and delete the gsnote hooks from `~/.claude/settings.json` first. Otherwise Claude Code ignores the plugin's server as a duplicate and the hooks run twice.

User notes (optional): connect them only to the agents you want to read them. In Claude Code (`--scope user` makes it available in every project):

```bash
claude mcp add --scope user --transport http gsnote http://localhost:8000/mcp \
  --header "Authorization: Bearer <your NOTES_API_TOKEN>"
```

![An agent using gsnote user notes: listing spaces, a date-filtered search, saving into a space, and recall across notes](assets/demo-notes.gif)

*User notes in spaces (sample data): "last week" becomes a date filter, a note is saved into `travel`, and a later question pulls the open items together.*

## Other agents

Each agent gets the same MCP tools. Hooks (session-start context, project space pinning, save reminders) are included where the agent supports them.

| Agent | Setup |
|---|---|
| Codex | [integrations/codex](integrations/codex/README.md) |
| Antigravity CLI (agy) | [integrations/agy](integrations/agy/README.md) |
| pi | [integrations/pi](integrations/pi/README.md) |
| opencode | [integrations/opencode](integrations/opencode/README.md) |
| Any MCP client | [integrations/generic](integrations/generic/README.md) (URL and bearer header) |

## How it works

![How coding agents connect to gsnote: MCP to the notes and agent-memory instances, hooks to agent memory over HTTP; inside, local embeddings, hybrid search and one SQLite file](assets/flow.svg)

- **Search** is hybrid: vector similarity and FTS5 keywords, fused with Reciprocal Rank Fusion, then a relevance gate drops weak matches. `since` / `until` filters let an agent answer "what did I note last week?".
- **Spaces.** Agent memory has one space per git repository, taken from the `origin` remote, so every clone, worktree and host shares it. `global` holds preferences that apply everywhere. Notes use free-form spaces such as `work` or `personal`.
- **Hooks** run on the agent's host, never from the server: `session-start` loads the key memories of the repository, `user-prompt-submit` adds memories close to each prompt (Claude Code), `pre-tool-use` pins the space on `save_memory` / `search_memory`, `stop` reminds the agent to save after a commit.

## More

[REFERENCE.md](REFERENCE.md) has the rest:

- [Tools](REFERENCE.md#notes-tools) and the [agent memory profile](REFERENCE.md#agent-memory-profile)
- [CLI](REFERENCE.md#cli) and [project-space rules](REFERENCE.md#cli)
- [Agent hooks](REFERENCE.md#agent-hooks), [HTTP API](REFERENCE.md#http-api)
- [Config](REFERENCE.md#config), [stats](REFERENCE.md#stats), [changing the embedding model](REFERENCE.md#changing-the-embedding-model)
- [Kubernetes](REFERENCE.md#kubernetes-helm), [backup](REFERENCE.md#backup-optional), [privacy](REFERENCE.md#privacy), [retrieval eval](REFERENCE.md#retrieval-eval)

Security model and reporting: [SECURITY.md](SECURITY.md).

## Develop

```bash
uv sync --extra dev
uv run pytest
uv run ruff check .
```

Without Docker: `uv run gsnote serve` (see [Quick start](#quick-start)). See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Apache-2.0, see [LICENSE](LICENSE).
