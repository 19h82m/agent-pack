// Agent pack: the irreversible-action gate for OpenCode. Pack-owned; an upgrade replaces it.
// Before a shell command it asks scripts/irreversible_guard.py --hook --client opencode, which holds the patterns
// (config/guard.json) and the texts. A plugin cannot ask the user from execute.before, so a held command is a thrown
// error: the tool does not run and the model reads the text, which tells it to hand the command to the user.
// AGENT_PACK_IRREVERSIBLE_GUARD=0 is read in the server's environment. Any failure, or no answer within DEADLINE_MS,
// lets the tool run. Modeled on agent-pack-session-guard; not live-tested.
import { Plugin } from "@opencode/plugin"
import { spawn } from "node:child_process"
import { existsSync } from "node:fs"
import { fileURLToPath } from "node:url"

const SCRIPT = fileURLToPath(new URL("../../../scripts/irreversible_guard.py", import.meta.url))
const DEADLINE_MS = 8_000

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
  id: "agent-pack-irreversible-guard",
  async setup(ctx: any) {
    if (typeof ctx?.tool?.hook !== "function") return
    await ctx.tool.hook("execute.before", async (event: any) => {
      const { tool, input, sessionID } = event
      if (tool !== "shell" || !existsSync(SCRIPT)) return
      const until = Date.now() + DEADLINE_MS
      const said = await deadline(
        ctx.session.get({ sessionID }).then((session: any) => ask({ tool, input, directory: session?.location?.directory }, until)),
      ).catch(() => undefined)
      if (said?.permissionDecision === "deny") throw new Error(said.permissionDecisionReason)
    })
  },
})
