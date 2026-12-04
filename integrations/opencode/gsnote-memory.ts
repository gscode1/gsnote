// opencode 2.x plugin: agent-memory hooks for gsnote (GSNOTE_PROFILE=agent).
// A thin adapter over `gsnote hook <event>` (app/hooks.py) so opencode and Claude Code share one
// implementation: opencode hooks are translated to the hook JSON and the replies back to opencode.
// Install: copy or symlink to ~/.config/opencode/plugins/gsnote-memory.ts (see integrations/opencode/README.md).
import { spawn } from "node:child_process";
import { Plugin } from "@opencode/plugin";

const TIMEOUT_MS = 10_000;

// Runs `gsnote hook <event>` with the payload on stdin; null on any failure (fail open).
function hook(event: string, payload: object): Promise<any> {
	return new Promise((resolve) => {
		const child = spawn("gsnote", ["hook", event], { stdio: ["pipe", "pipe", "ignore"] });
		let out = "";
		const timer = setTimeout(() => child.kill(), TIMEOUT_MS);
		child.stdout.on("data", (d) => (out += d));
		child.on("error", () => resolve(null));
		child.on("close", () => {
			clearTimeout(timer);
			try {
				resolve(out.trim() ? JSON.parse(out) : null);
			} catch {
				resolve(null);
			}
		});
		child.stdin.on("error", () => {});
		child.stdin.end(JSON.stringify(payload));
	});
}

export default Plugin.define({
	id: "gsnote-memory",
	async setup(ctx) {
		type Info = { cwd: string; subagent: boolean };
		const sessions = new Map<string, Promise<Info | null>>();
		const context = new Map<string, Promise<string | undefined>>(); // session-start text per session
		const reminded = new Set<string>(); // the last run was our reminder: don't remind again (stop_hook_active)

		// A session's own directory (a plugin instance may observe sessions of other locations).
		// Subagent sessions get no hooks, like Claude Code subagents.
		const session = (sessionID: string) => {
			if (!sessions.has(sessionID)) {
				sessions.set(sessionID, ctx.session.get({ sessionID })
					.then((s) => ({ cwd: s.location.directory, subagent: s.parentID !== undefined }))
					.catch(() => null));
			}
			return sessions.get(sessionID)!;
		};

		await ctx.session.hook("context", async (event) => {
			const s = await session(event.sessionID);
			if (!s || s.subagent) return;
			if (!context.has(event.sessionID)) {
				context.set(event.sessionID, hook("session-start", { cwd: s.cwd, session_id: event.sessionID })
					.then((reply) => reply?.hookSpecificOutput?.additionalContext));
			}
			const text = await context.get(event.sessionID);
			if (text) event.system.push({ type: "text", text });
		});

		// opencode names MCP tools <server>_<tool> (also inside Code Mode); the hook expects Claude
		// Code's mcp__<server>__<tool> and itself checks that the server is the memory server.
		await ctx.tool.hook("execute.before", async (event) => {
			const m = event.tool.match(/^(.+)_((save|search)_memory)$/);
			if (!m || typeof event.input !== "object" || event.input === null) return;
			const s = await session(event.sessionID);
			if (!s) return;
			const reply = await hook("pre-tool-use", {
				cwd: s.cwd,
				session_id: event.sessionID,
				tool_name: `mcp__${m[1]}__${m[2]}`,
				tool_input: event.input,
			});
			const space = reply?.hookSpecificOutput?.updatedInput?.space;
			if (space) event.input = { ...event.input, space };
		});

		// Runs just before the session goes idle; a synthetic message admitted here runs as one more
		// turn instead, and the next idle tells the hook it was ours.
		await ctx.session.hook("experimental.idle", async (event) => {
			const s = await session(event.sessionID);
			if (!s || s.subagent) return;
			const reply = await hook("stop", { cwd: s.cwd, session_id: event.sessionID, stop_hook_active: reminded.has(event.sessionID) });
			if (reply?.decision !== "block") {
				reminded.delete(event.sessionID);
				return;
			}
			try {
				await ctx.session.synthetic({ sessionID: event.sessionID, text: reply.reason });
				reminded.add(event.sessionID);
			} catch {} // fail open
		});
	},
});
