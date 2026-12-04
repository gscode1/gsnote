# Antigravity CLI (agy)

Prerequisite: the `gsnote` CLI on this host and `~/.config/gsnote/agent.env`, see [Agent hooks](../../REFERENCE.md#agent-hooks). `https://memory.example.com` below is your agent-memory instance (`http://localhost:8001` for the Compose setup).

Its hooks use their own JSON, so add `--format agy`. In `~/.gemini/config/hooks.json`:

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
