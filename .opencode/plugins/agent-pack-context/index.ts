// Agent pack: the subagent context warning for OpenCode subagents. Pack-owned; an upgrade replaces it.
// Before every model request of a child session (one with a parentID) it reads the session's context, the tokens of
// its last assistant message (ctx.session.context; the session.step.ended events arrive too late for the next
// request), and asks scripts/context_watch.py --client opencode for the warning, which holds the text and the
// threshold (AGENT_PACK_SUBAGENT_HANDOFF_AT, read in the OpenCode server's environment: with `opencode serve
// --service` that is the service's, not the shell's). A context-hook push affects only that request, so the warning
// is pushed on every request past the threshold. Any failure, or no answer within DEADLINE_MS, leaves the request
// as is; on OpenCode versions before 2.4.4 the plugin does nothing. Live test with OpenCode 2.5.1, 2026-12-14.
import { Plugin } from "@opencode/plugin"
import { spawn } from "node:child_process"
import { existsSync } from "node:fs"
import { fileURLToPath } from "node:url"

const SCRIPT = fileURLToPath(new URL("../../../scripts/context_watch.py", import.meta.url))
const DEADLINE_MS = 5_000  // the hook holds the model request: past this it goes out without the warning
const MIN_VERSION = [2, 4, 4]  // versions before it could report billed tokens above the context (fallback, compaction)

function supported(version: unknown): boolean {  // SemVer precedence: a prerelease of 2.4.4 is older, +build is equal
  const match = /^(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$/.exec(String(version ?? ""))
  if (!match) return false
  const core = match.slice(1, 4).map(Number)
  for (let i = 0; i < 3; i++) if (core[i] !== MIN_VERSION[i]) return core[i] > MIN_VERSION[i]
  return !match[4]
}

function deadline<T>(work: Promise<T>): Promise<T | undefined> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const late = new Promise<undefined>((resolve) => (timer = setTimeout(() => resolve(undefined), DEADLINE_MS)))
  return Promise.race([work, late]).finally(() => clearTimeout(timer))
}

function warning(input: object, until: number): Promise<string | undefined> {
  return new Promise((resolve) => {
    let out = ""
    const child = spawn("python3", ["-B", SCRIPT, "--hook", "--client", "opencode"])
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
    if (!supported(ctx?.app?.version)) return
    const parents = new Map<string, string | null>()
    const check = async (event: any, until: number): Promise<string | undefined> => {
      const sessionID = event?.sessionID
      if (typeof sessionID !== "string" || !existsSync(SCRIPT)) return undefined
      if (!parents.has(sessionID)) {
        const session = await ctx.session.get({ sessionID })
        parents.set(sessionID, typeof session?.parentID === "string" ? session.parentID : null)
      }
      const parent = parents.get(sessionID)
      if (!parent) return undefined  // the main session keeps the /ap-handoff rule
      const messages = await ctx.session.context({ sessionID })
      const last = Array.isArray(messages) ? messages.filter((m: any) => m?.type === "assistant").at(-1) : undefined
      const tokens = used(last)
      if (tokens <= 0 || Date.now() >= until) return undefined  // the request already went out
      return warning({ session_id: parent, agent_id: sessionID, tokens }, until)
    }
    await ctx.session.hook("context", async (event: any) => {
      try {
        const text = await deadline(check(event, Date.now() + DEADLINE_MS))
        if (text) event.system.push({ type: "text", text })
      } catch {}
    })
  },
})
