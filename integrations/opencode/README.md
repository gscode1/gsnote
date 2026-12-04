# opencode

Prerequisite: the `gsnote` CLI on this host and `~/.config/gsnote/agent.env`, see [Agent hooks](../../REFERENCE.md#agent-hooks). `https://memory.example.com` below is your agent-memory instance (`http://localhost:8001` for the Compose setup). Run the `cp` commands from a clone of this repository.

Requires opencode 2.x. Add both servers to `~/.config/opencode/opencode.json`. `{env:...}` is resolved by opencode's background service from its own environment, so start opencode (and with it the service) from a shell that exports `API_TOKEN` and `GSNOTE_AGENT_TOKEN`, e.g. a wrapper that sources your env files, and keep the tokens out of the config:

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
