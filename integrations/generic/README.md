# Any MCP client

Add an HTTP/streamable-HTTP server with the bearer token in the `Authorization` header. Notes: `http://localhost:8000/mcp` with `NOTES_API_TOKEN`; agent memory: `http://localhost:8001/mcp` with `MEMORY_API_TOKEN` (Compose setup; use your own URLs and tokens otherwise). The exact config format depends on the client; for example:

```json
{
  "mcpServers": {
    "gsnote": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer <NOTES_API_TOKEN>" }
    },
    "memory": {
      "url": "http://localhost:8001/mcp",
      "headers": { "Authorization": "Bearer <MEMORY_API_TOKEN>" }
    }
  }
}
```

Name the agent-memory server `memory` (or set `GSNOTE_AGENT_MCP_NAME`) so the [hooks](../../REFERENCE.md#agent-hooks) can recognise it. Without hooks the agent still has the tools, but nothing pins the project space or loads memories at session start.
