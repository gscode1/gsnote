// opencode plugin: agent-memory hooks for gsnote (GSNOTE_PROFILE=agent).
// A thin adapter over `gsnote hook <event>` (app/hooks.py) so opencode and Claude Code share one
// implementation: opencode events are translated to the hook JSON and the replies back to opencode.
// Install: copy or symlink to ~/.config/opencode/plugins/gsnote-memory.ts (see README "Agent hooks").
import { spawn } from "node:child_process";
import type { Plugin } from "@opencode-ai/plugin";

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

export const GsnoteMemory: Plugin = async ({ client, directory }) => {
	const context = new Map<string, Promise<string | undefined>>(); // session-start text per session
	const reminded = new Set<string>(); // the last run was our reminder: don't remind again (stop_hook_active)
	const subagents = new Set<string>(); // child sessions (task tool) get no hooks, like Claude Code subagents

	const sessionStart = (sessionID: string) => {
		if (!context.has(sessionID)) {
			context.set(sessionID, hook("session-start", { cwd: directory, session_id: sessionID })
				.then((reply) => reply?.hookSpecificOutput?.additionalContext));
		}
		return context.get(sessionID)!;
	};

	return {
		event: async ({ event }) => {
			try {
				if (event.type === "session.created") {
					const info = event.properties.info;
					if (info.parentID) subagents.add(info.id);
					else sessionStart(info.id); // start early; the first LLM call awaits it
				} else if (event.type === "session.idle") {
					const sessionID = event.properties.sessionID;
					if (subagents.has(sessionID)) return;
					const reply = await hook("stop", { cwd: directory, session_id: sessionID, stop_hook_active: reminded.has(sessionID) });
					if (reply?.decision !== "block") {
						reminded.delete(sessionID);
						return;
					}
					reminded.add(sessionID);
					await client.session.promptAsync({
						path: { id: sessionID },
						body: { parts: [{ type: "text", text: reply.reason, synthetic: true }] },
					});
				}
			} catch {} // fail open
		},

		// System prompt rather than a message part: present on every call and survives compaction.
		"experimental.chat.system.transform": async (input, output) => {
			const sessionID = input.sessionID;
			if (!sessionID || subagents.has(sessionID)) return;
			const text = await sessionStart(sessionID);
			if (text) output.system.push(text);
		},

		// opencode names MCP tools <server>_<tool>; the hook expects Claude Code's mcp__<server>__<tool>
		// and itself checks that the server is the configured memory server.
		"tool.execute.before": async (input, output) => {
			const m = input.tool.match(/^(.+)_((save|search)_memory)$/);
			if (!m) return;
			const reply = await hook("pre-tool-use", {
				cwd: directory,
				session_id: input.sessionID,
				tool_name: `mcp__${m[1]}__${m[2]}`,
				tool_input: output.args,
			});
			const space = reply?.hookSpecificOutput?.updatedInput?.space;
			if (space) output.args.space = space; // in place: opencode passes this same object to the tool
		},
	};
};
