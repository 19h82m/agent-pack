// Agent pack: the session guard for OpenCode. Pack-owned; an upgrade replaces it.
// Before edit, write, patch and a shell command with git it asks scripts/session_guard.py --hook --client opencode,
// which holds the rules and the texts. A refusal is a thrown error: the tool does not run and the model reads the text.
// A warning is added to the result of the session's next tool that completes, since execute.before cannot add text.
// The holder of a folder is the main session (a subagent counts as its parent), not the process: one server runs many
// sessions. AGENT_PACK_SESSION_GUARD=0 is read in the server's environment. Any failure, or no answer within
// DEADLINE_MS, lets the tool run. Live test with OpenCode 2.5.1, 2026-12-18.
import { Plugin } from "@opencode/plugin"
import { spawn } from "node:child_process"
import { existsSync } from "node:fs"
import { fileURLToPath } from "node:url"

const SCRIPT = fileURLToPath(new URL("../../../scripts/session_guard.py", import.meta.url))
const DEADLINE_MS = 8_000  // above BUDGET in session_guard.py

function deadline<T>(work: Promise<T>): Promise<T | undefined> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const late = new Promise<undefined>((resolve) => (timer = setTimeout(() => resolve(undefined), DEADLINE_MS)))
  return Promise.race([work, late]).finally(() => clearTimeout(timer))
}

function ask(input: object, until: number): Promise<any> {
  return new Promise((resolve) => {
    let out = ""
    const child = spawn("python3", ["-B", SCRIPT, "--hook", "--client", "opencode"], { stdio: ["pipe", "pipe", "ignore"] })
    const kill = setTimeout(() => {
      child.kill("SIGKILL")
      resolve(undefined)
    }, Math.max(0, until - Date.now()))
    child.stdout.on("data", (chunk) => (out += chunk))
    child.on("error", () => {
      clearTimeout(kill)
      resolve(undefined)
    })
    child.on("close", () => {
      clearTimeout(kill)
      try {
        resolve(JSON.parse(out)?.hookSpecificOutput)
      } catch {
        resolve(undefined)
      }
    })
    child.stdin.on("error", () => {})
    child.stdin.end(JSON.stringify(input))
  })
}

export default Plugin.define({
  id: "agent-pack-session-guard",
  async setup(ctx: any) {
    if (typeof ctx?.tool?.hook !== "function") return
    const warnings = new Map<string, string[]>()  // by session, until a tool of it completes
    const answer = async (event: any, until: number): Promise<any> => {
      const { tool, input, sessionID } = event
      if (!["edit", "write", "patch", "shell"].includes(tool) || !existsSync(SCRIPT)) return undefined
      if (tool === "shell" && !String(input?.command).includes("git")) return undefined
      const session = await ctx.session.get({ sessionID })
      let main = session
      while (typeof main?.parentID === "string") main = await ctx.session.get({ sessionID: main.parentID })
      if (Date.now() >= until) return undefined  // the tool already runs
      return ask({ tool, input, sessionID: main?.id ?? sessionID, pid: process.pid, directory: session?.location?.directory }, until)
    }
    await ctx.tool.hook("execute.before", async (event: any) => {
      const said = await deadline(answer(event, Date.now() + DEADLINE_MS)).catch(() => undefined)
      if (said?.permissionDecision === "deny") throw new Error(said.permissionDecisionReason)
      if (said?.additionalContext) {
        warnings.set(event.sessionID, [...(warnings.get(event.sessionID) ?? []), said.additionalContext])
      }
    })
    await ctx.tool.hook("execute.after", async (event: any) => {
      const texts = warnings.get(event.sessionID)
      if (!texts || event.status !== "completed") return
      warnings.delete(event.sessionID)
      const content = event.result?.content
      const text = texts.join("\n\n")
      event.result = {
        ...event.result,
        content: Array.isArray(content) ? [...content, { type: "text", text }] : [content, text].filter(Boolean).join("\n\n"),
      }
    })
  },
})
