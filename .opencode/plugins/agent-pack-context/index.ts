// Agent pack: the subagent context warning for OpenCode subagents. Pack-owned; an upgrade replaces it.
// Before every model request of a child session (one with a parentID) it reads the session's context, the tokens of
// its last assistant message (ctx.session.context; the session.step.ended events arrive too late for the next
// request), and asks scripts/context_watch.py --client opencode for the warning, which holds the text and the
// threshold (AGENT_PACK_SUBAGENT_HANDOFF_AT, read in the OpenCode server's environment: with `opencode serve
// --service` that is the service's, not the shell's). A context-hook push affects only that request, so the warning
// is pushed on every request past the threshold. Any failure leaves the request as is. Live test with OpenCode
// 2.5.1, 2026-12-14.
import { Plugin } from "@opencode/plugin"
import { spawn } from "node:child_process"
import { existsSync } from "node:fs"
import { fileURLToPath } from "node:url"

const SCRIPT = fileURLToPath(new URL("../../../scripts/context_watch.py", import.meta.url))

function warning(input: object): Promise<string | undefined> {
  return new Promise((resolve) => {
    let out = ""
    const child = spawn("python3", ["-B", SCRIPT, "--hook", "--client", "opencode"], { timeout: 10_000 })
    child.stdout.on("data", (chunk) => (out += chunk))
    child.on("error", () => resolve(undefined))
    child.on("close", () => {
      try {
        const text = JSON.parse(out)?.hookSpecificOutput?.additionalContext
        resolve(typeof text === "string" && text ? text : undefined)
      } catch {
        resolve(undefined)
      }
    })
    child.stdin.on("error", () => {})
    child.stdin.end(JSON.stringify(input))
  })
}

function used(message: any): number {
  const t = message?.tokens
  const sum = (t?.input ?? 0) + (t?.output ?? 0) + (t?.reasoning ?? 0) + (t?.cache?.read ?? 0) + (t?.cache?.write ?? 0)
  return Number.isFinite(sum) ? sum : 0
}

export default Plugin.define({
  id: "agent-pack-context",
  async setup(ctx: any) {
    const parents = new Map<string, string | null>()
    await ctx.session.hook("context", async (event: any) => {
      try {
        const sessionID = event?.sessionID
        if (typeof sessionID !== "string" || !existsSync(SCRIPT)) return
        if (!parents.has(sessionID)) {
          const session = await ctx.session.get({ sessionID })
          parents.set(sessionID, typeof session?.parentID === "string" ? session.parentID : null)
        }
        const parent = parents.get(sessionID)
        if (!parent) return  // the main session keeps the /ap-handoff rule
        const messages = await ctx.session.context({ sessionID })
        const last = Array.isArray(messages) ? messages.filter((m: any) => m?.type === "assistant").at(-1) : undefined
        const tokens = used(last)
        if (tokens <= 0) return
        const text = await warning({ session_id: parent, agent_id: sessionID, tokens })
        if (text) event.system.push({ type: "text", text })
      } catch {}
    })
  },
})
