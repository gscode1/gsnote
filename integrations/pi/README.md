# pi

Prerequisite: the `gsnote` CLI on this host and `~/.config/gsnote/agent.env`, see [Agent hooks](../../REFERENCE.md#agent-hooks). `https://memory.example.com` below is your agent-memory instance (`http://localhost:8001` for the Compose setup). Run the `cp` commands from a clone of this repository.

Requires pi 1.7+. Connect the server with `direct` exposure (the hooks only see direct tool calls) and install the adapter extension, which runs the same `gsnote hook` commands:

```bash
pi mcp add memory --url https://memory.example.com/mcp --exposure direct \
  --header 'Authorization=!. ~/.config/gsnote/agent.env && echo "Bearer $GSNOTE_AGENT_TOKEN"'
cp integrations/pi/gsnote-memory.ts ~/.pi/agent/extensions/
```

The `!` header runs a command, so the token stays in `agent.env` and out of `mcp.json`. The extension injects the session-start context with the first prompt, pins the space before `save_memory`/`search_memory`, and adds the stop reminder as one extra turn.
