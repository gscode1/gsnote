# Codex

Prerequisite: the `gsnote` CLI on this host and `~/.config/gsnote/agent.env`, see [Agent hooks](../../REFERENCE.md#agent-hooks). `https://memory.example.com` below is your agent-memory instance (`http://localhost:8001` for the Compose setup).

Same hooks and JSON as Claude Code. Put the three entries below into `~/.codex/hooks.json` (hooks must be reviewed/trusted in `/hooks` before they run):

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

and add the server to `~/.codex/config.toml`:

```toml
[mcp_servers.memory]
url = "https://memory.example.com/mcp"
bearer_token_env_var = "GSNOTE_AGENT_TOKEN" # or http_headers = { Authorization = "Bearer <token>" } for the desktop app
```
