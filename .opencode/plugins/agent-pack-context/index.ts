// Agent Pack context thresholds and explicit one-shot continuation for OpenCode 2.4.4+.
// The context hook injects reminders for the pending model call. The prompt hook expands only
// the exact continuation phrase in a fresh root session, so Resume persists in user history.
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
    const sessions = new Map<string, { parentID?: string | null; directory?: string }>()
    const sessionInfo = async (sessionID: string) => {
      if (!sessions.has(sessionID)) {
        const session = await ctx.session.get({ sessionID })
        if (session?.id === sessionID) sessions.set(sessionID, session)
      }
      return sessions.get(sessionID)
    }

    const check = async (event: any, until: number): Promise<string | undefined> => {
      const sessionID = event?.sessionID
      if (typeof sessionID !== "string" || !existsSync(SCRIPT)) return undefined
      const session = await sessionInfo(sessionID)
      if (!session) return undefined
      const messages = await ctx.session.context({ sessionID })
      const last = Array.isArray(messages) ? messages.findLast((m: any) => m?.type === "assistant") : undefined
      const tokens = used(last)
      if (tokens <= 0 || Date.now() >= until) return undefined
      const parent = session.parentID
      return warning({ session_id: parent || sessionID, agent_id: parent ? sessionID : undefined, tokens }, until)
    }

    const resume = async (sessionID: string, prompt: string, until: number) => {
      const session = await sessionInfo(sessionID)
      if (!session || session.parentID) return undefined
      const messages = await ctx.session.context({ sessionID })
      if (!Array.isArray(messages) || messages.length || Date.now() >= until) return undefined
      return warning({ session_id: sessionID, cwd: session.directory || ctx.location?.directory,
        hook_event_name: "UserPromptSubmit", prompt }, until)
    }

    await ctx.session.hook("prompt", async (event: any) => {
      const prompt = event.prompt?.text
      if (typeof prompt !== "string" || !/^continue ap-[a-f0-9]{12}$/i.test(prompt.trim())
          || event.prompt.files?.length || event.prompt.agents?.length || event.prompt.skills?.length) return
      try {
        const text = await deadline(resume(event.sessionID, prompt, Date.now() + DEADLINE_MS))
        if (text) event.prompt.text = "Continue.\n\n" + text
      } catch {}
    })
    await ctx.session.hook("context", async (event: any) => {
      try {
        const text = await deadline(check(event, Date.now() + DEADLINE_MS))
        if (text) event.system.push({ type: "text", text })
      } catch {}
    })
  },
})
