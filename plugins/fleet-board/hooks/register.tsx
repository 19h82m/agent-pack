import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'
import { fromProgress, isProgressOver, progressBand, progressRows, progressText } from './progress'
import { parseColors, projectColor, subagentCounts } from './layout'
import { resolveLang, S, setLang } from './strings'
import {
  failureLine,
  groupHeading,
  inGroups,
  isHidden,
  look,
  reopenArgs,
  reopenLine,
  staleNote,
  subagentBand,
  subagentLines,
  subagentStepsTitle,
  totalsLine,
} from './cards'
import {
  historyNote,
  isHeldNow,
  isPerson,
  refusalText,
  refusalToast,
  refused,
  sentText,
  shown,
  writesControl,
  WRITING,
} from './decisions'
import type { Decision, Refusal } from './decisions'
import { collisionBand, collisionRows, gitLine, scanGit } from './git'
import { action, clock, safe, short, span, started, text } from './text'
import type { Raw } from './text'
import { AGENT, fromRun, fromSession, fromState, isRecord, KEEP_MS, SUBAGENT_STEPS, toSubagents } from './workers'

import type {
  Board,
  Category,
  GitBoard,
  ProgressRun,
  Subagent,
  Worker,
} from '../types'

// The Fleet panel: every Claude Code session on this machine (Claude Code's own session records in
// ~/.claude/sessions/ and `claude agents --json`), the state that the plugin's
// hook (scripts/fleet_state.py) keeps per session in ~/.claude-fleet/sessions/, and the Codex and Antigravity runs
// that cross_check.py copies to ~/.claude-fleet/runs/, with the /ap-parallel and /ap-one-by-one runs that
// scripts/run_progress.py writes there (the Runs block). A session in panel mode takes the person's decisions from
// here through ~/.claude-fleet/decisions/. This session's mod also writes its own tool steps into its state file and
// its subagents into ~/.claude-fleet/subagents/.

const PANE = 'fleet-board'
const TITLE = 'Fleet'
const POLL_MS = 5000
// `claude agents --json` (about 0.15 s and 140 MB per call) runs this often while Claude Code's session records can be
// read, which give every live session's busy/idle/waiting state at the cost of a file read; on every poll otherwise.
const AGENTS_MS = 30_000
// The git scan (git.ts) runs this often, never on every poll.
const GIT_MS = 90_000
// A session's subagent records: the last this many (a finished one stays SUBAGENT_KEEP_MS, workers.ts).
const SUBAGENTS = 20
// A subagent's current step is written at most this often per subagent; a later one waits for the next write or poll.
const SUBAGENT_STEP_MS = 2500
// How a session tells the person that its subagent finished or wants a decision (userConfig `subagentNotify`, or
// FLEET_SUBAGENT_NOTIFY in its environment, which wins).
const NOTIFY_MODES = ['off', 'toast', 'push'] as const
type NotifyMode = (typeof NOTIFY_MODES)[number]
// As scripts/fleet_state.py writes them: the last steps kept (the length of one is TEXT, text.ts).
const STEPS = 8

const EMPTY: Board = { workers: [], progress: [], refreshedAt: 0, error: null, staleSince: null }

// Change the tag when Board's fields change: it declines what an earlier version stored.
const board = atom({ plugin: 'fleet-board', key: 'board' } as const, EMPTY, { shape: 'board-8' })
const expanded = atom({ plugin: 'fleet-board', key: 'expanded' } as const, [])
const categories = atom({ plugin: 'fleet-board', key: 'categories' } as const, {})
const sent = atom({ plugin: 'fleet-board', key: 'sent' } as const, {})
const logs = atom({ plugin: 'fleet-board', key: 'logs' } as const, {})
const hiddenForever = atom({ plugin: 'fleet-board', key: 'hiddenForever' } as const, {})
const showHidden = atom({ plugin: 'fleet-board', key: 'showHidden' } as const, false)
// The person closed the panel in this session: it is not opened again by itself.
const closedByPerson = atom({ plugin: 'fleet-board', key: 'closedByPerson' } as const, false)
const EMPTY_GIT: GitBoard = { byWorker: {}, count: 0, scannedAt: 0 }
const gitBoard = atom({ plugin: 'fleet-board', key: 'git' } as const, EMPTY_GIT, { shape: 'git-1' })
const selected = atom({ plugin: 'fleet-board', key: 'selected' } as const, null)
const confirming = atom({ plugin: 'fleet-board', key: 'confirming' } as const, null)
const closing = atom({ plugin: 'fleet-board', key: 'closing' } as const, null)

// The person's project colours (userConfig `projectColors`, FLEET_PROJECT_COLORS wins per project), set at start.
let projectColors: Record<string, string> = {}

const CATEGORY_NEXT: Record<Category, Category> = { task: 'rule', rule: 'decision', decision: 'task' }

// Module variables start over on reload; a refresh fills them again.
let fleetHome = ''
// Where Claude Code keeps its jobs, as the card names it: CLAUDE_CONFIG_DIR when set, `~` for the home folder.
let jobsDir = '~/.claude/jobs'
// Claude Code's own folder (CLAUDE_CONFIG_DIR, else ~/.claude), where it keeps a record per live session.
let configDir = ''
// The machine's last boot in ms, from the `btime` line of /proc/stat; null where it cannot be read (macOS).
let bootAt: number | null | undefined

async function bootTime($: EngineInterface) {
  if (bootAt === undefined) {
    try {
      const seconds = Number(/^btime\s+(\d+)$/m.exec(await $.fs.read('/proc/stat'))?.[1])
      bootAt = seconds > 0 ? seconds * 1000 : null
    } catch {
      bootAt = null
    }
  }

  return bootAt
}

async function home($: EngineInterface) {
  if (!fleetHome) {
    // `$.env`, not `$.process.hookEnv()`: that one carries only the CLAUDE_* variables, so HOME was never there.
    const user = (await $.env.get('HOME')) ?? ''
    fleetHome = (await $.env.get('FLEET_HOME')) || `${user}/.claude-fleet`
    const config = (await $.env.get('CLAUDE_CONFIG_DIR')) || `${user}/.claude`
    configDir = config
    jobsDir = `${user && config.startsWith(`${user}/`) ? `~${config.slice(user.length)}` : config}/jobs`
  }

  return fleetHome
}

async function readJsonDir($: EngineInterface, dir: string): Promise<Raw[]> {
  if (!(await $.fs.exists(dir))) return []
  const rows: Raw[] = []
  for (const entry of await $.fs.list(dir)) {
    if (entry.kind !== 'file' || !entry.name.endsWith('.json')) continue
    try {
      rows.push(JSON.parse(await $.fs.read(`${dir}/${entry.name}`)) as Raw)
    } catch {
      // A file being replaced or broken is read again on the next refresh.
    }
  }

  return rows
}

// Whether /proc can be read here (Linux); elsewhere a record's process is not checked.
let hasProc: boolean | undefined

async function procReadable($: EngineInterface) {
  if (hasProc === undefined) hasProc = await $.fs.exists('/proc/self/stat').catch(() => false)

  return hasProc
}

// A record left by a session that crashed names a pid that is gone, or one the system gave to another process since:
// the record's procStart must match the process's start time in /proc/PID/stat.
async function isAlive($: EngineInterface, pid: number, procStart: unknown) {
  if (!(await procReadable($))) return true
  if (!(await $.fs.exists(`/proc/${pid}`).catch(() => false))) return false
  const expected =
    typeof procStart === 'number' && Number.isInteger(procStart)
      ? String(procStart)
      : typeof procStart === 'string'
        ? procStart
        : ''
  if (expected === '') return true
  try {
    const stat = await $.fs.read(`/proc/${pid}/stat`)
    const fields = stat.slice(stat.lastIndexOf(')') + 2).trim().split(/\s+/)

    return fields.length < 20 || fields[19] === expected
  } catch {
    return true
  }
}

// The live sessions Claude Code records, by session id; null where its folder cannot be read (an older Claude Code,
// another layout), so the caller falls back to `claude agents --json` on every poll.
async function readRegistry($: EngineInterface): Promise<Map<string, Raw> | null> {
  const dir = `${configDir}/sessions`
  try {
    if (!configDir || !(await $.fs.exists(dir))) return null
    const live = new Map<string, Raw>()
    for (const entry of await $.fs.list(dir)) {
      if (entry.kind !== 'file' || !/^\d+\.json$/.test(entry.name)) continue
      let row: unknown
      try {
        row = JSON.parse(await $.fs.read(`${dir}/${entry.name}`))
      } catch {
        continue
      }
      if (!isRecord(row) || !(await isAlive($, row.pid as number, row.procStart))) continue
      live.set(row.sessionId as string, row)
    }

    return live
  } catch {
    return null
  }
}

// What a lost session's card says: its process ended with the reboot, and how to deal with what is left.
const lostLines = (ref: string) => [S().lostLine1, S().lostLine2(ref, jobsDir)]

// The panel as text, for a client that cannot show it (Claude Desktop over Remote Control shows the conversation
// but not a remote session's plugin panels): per session the facts its card gives, what it waits for, and the
// commands that answer it. `done` holds the decisions already sent, by request id.
const asText = (
  workers: Worker[],
  hiddenCount: number,
  now: number,
  done: Record<string, string> = {},
  stale = '',
  gits: GitBoard = EMPTY_GIT,
  progress: ProgressRun[] = [],
) => {
  const s = S()
  const groups = inGroups(workers, now)
  const lines = [`Fleet: ${totalsLine(groups)}${collisionBand(gits.count)} (${stale || s.updatedAt(clock(now))})`]
  const runs = progressText(progress, now)
  if (runs.length > 0) lines.push('', ...runs)
  for (const [group, members] of groups) {
    lines.push('', groupHeading(group))
    members.forEach((worker, index) => {
      if (index > 0) lines.push('')
      lines.push(...cardText(worker, now, done, gits))
    })
  }
  if (hiddenCount > 0) lines.push('', s.hiddenCount(hiddenCount))

  return lines.join('\n')
}

// One card of /fleet text: all an opened card in the pane shows but its buttons, with the command that answers its
// request.
const cardText = (worker: Worker, now: number, done: Record<string, string>, gits: GitBoard) => {
  const s = S()
  const lines: string[] = []
  const status = look(worker, now)
  const when = [
    worker.waitingSince === null ? '' : s.waitingForDuration(span(now - worker.waitingSince)),
    worker.lastActivityAt === null ? '' : s.activityAgo(span(now - worker.lastActivityAt)),
  ].filter(Boolean)
  const counts = subagentCounts(worker.subagents)
  lines.push(
    `${status.label}  [${worker.project}] ${worker.name}${when.length ? ` · ${when.join(' · ')}` : ''}${counts ? `  ${counts}` : ''}`,
  )
  const found = gits.byWorker[worker.id]
  if (found?.git) lines.push(`  ${gitLine(found.git)}`)
  lines.push(...collisionRows(found?.collisions ?? []).map(line => `  ${line}`))
  if (worker.reason && worker.waitingFor === 'process') lines.push(`  ${s.waitingPrefix(worker.reason)}`)
  if (worker.failure) lines.push(`  ${failureLine(worker.failure)}`)
  if (worker.lastStep) lines.push(`  ${s.lastStepPrefix(worker.lastStep)}`)
  lines.push(...subagentLines(worker.subagents, now).map(row => `${'  '.repeat(row.depth + 1)}${row.text}`))
  if (worker.status === 'lost') lines.push(...lostLines(worker.ref).map(line => `  ${line}`))
  const request = worker.request
  if (!request) return lines
  if (request.kind === 'approval') {
    lines.push(`  ${s.asksPrefix(request.action || s.permissionWord)}`)
    if (request.why) lines.push(`  ${s.whyPrefix(request.why)}`)
  }
  for (const one of request.kind === 'question' ? request.questions : []) {
    lines.push(`  ${one.question}`, ...one.options.map((option, index) => `    ${index + 1}) ${option}`))
  }
  if (request.kind === 'plan') lines.push(`  ${s.planWaitingText}`)
  if (request.kind === 'blocked') lines.push(`  ${s.blockedWaitingText(worker.ref)}`)
  if (request.kind === 'input') lines.push(`  ${s.inputWaiting(request.action)}`)
  const decided = claimOf(done, request.id)
  if (decided) lines.push(`  ${sentText(decided)}`)
  const command =
    request.kind === 'approval'
      ? s.denyCmd(request.id ?? '')
      : request.kind === 'question'
        ? s.answerCmd(request.id ?? '')
        : ''
  const isHeld = isHeldNow(worker, now)
  if (isHeld && request.id && command && !decided) lines.push(`  ${s.requestCmd(request.id, command)}`)
  if (!isHeld && command) {
    lines.push(`  ${s.decideInSessionText(worker.kind === 'background' ? worker.ref : '')}`)
  }

  return lines
}

let lastKey = ''

// The last `claude agents --json` list and when it was read.
let agentsRead: { at: number; list: Raw[] } | null = null

// `claude agents --json`, run on every poll, or every AGENTS_MS while Claude Code's records can be read; between its
// calls the kept list stands in, without the sessions whose process has ended. A failed call throws, so the board keeps
// its last good cards, and the next poll runs it again.
async function listAgents($: EngineInterface, now: number, hasRegistry: boolean): Promise<Raw[]> {
  if (hasRegistry && agentsRead && now >= agentsRead.at && now - agentsRead.at < AGENTS_MS) {
    const kept: Raw[] = []
    for (const agent of agentsRead.list) {
      const pid = agent.pid
      // A background session stays listed from its job record after its process ended (lost): only a fresh list says so.
      if (agent.kind !== 'background' && typeof pid === 'number' && Number.isInteger(pid) && pid > 0 && !(await isAlive($, pid, undefined))) continue
      kept.push(agent)
    }

    return kept
  }
  const listed = await $.process.run(['claude', 'agents', '--json'], { timeoutMs: 10_000 })
  if (listed.exitCode !== 0) throw new Error(`claude agents --json: ${listed.stderr.trim() || listed.exitCode}`)
  const list = JSON.parse(listed.stdout || '[]') as Raw[]
  agentsRead = { at: now, list }

  return list
}

// A subagent record whose session has no state file (it ended without its SessionEnd hook, or crashed) leaves once
// it is KEEP_MS old.
async function dropOrphanSubagents($: EngineInterface, dir: string, sessions: Set<string>, now: number) {
  if (!(await $.fs.exists(`${dir}/subagents`))) return
  for (const entry of await $.fs.list(`${dir}/subagents`)) {
    const id = entry.name.replace(/\.json$/, '')
    if (entry.kind !== 'file' || id === entry.name || sessions.has(id) || now - entry.mtimeMs <= KEEP_MS) continue
    await $.fs.remove(`${dir}/subagents/${entry.name}`).catch(() => undefined)
  }
}

// The sessions hidden for good. (hidden.json, of the Hide of fleet-board 0.10 and earlier, is no longer read.)
const FOREVER_FILE = 'hidden-forever.json'

async function readHidden($: EngineInterface, dir: string, file = FOREVER_FILE): Promise<Record<string, number>> {
  try {
    const raw = (await $.fs.exists(`${dir}/${file}`)) ? JSON.parse(await $.fs.read(`${dir}/${file}`)) : {}

    return Object.fromEntries(Object.entries(raw as Raw).filter(([, at]) => typeof at === 'number')) as Record<string, number>
  } catch {
    return {}
  }
}

async function load($: EngineInterface) {
  const now = await $.clock.now()
  let next: Board | null = null
  let failed = ''
  try {
    const dir = await home($)
    const self = await $.session.id()
    const registry = await readRegistry($)
    // Without /proc (macOS) records cannot add sessions, so the list is read on every poll, as without records.
    const isProcReadable = await procReadable($)
    const agents = await listAgents($, now, registry !== null && isProcReadable)
    const states = new Map((await readJsonDir($, `${dir}/sessions`)).map(one => [text(one.session_id), one]))
    const subagents = new Map(
      (await readJsonDir($, `${dir}/subagents`)).map(one => [text(one.session_id), toSubagents(one.agents, now)]),
    )
    await dropOrphanSubagents($, dir, new Set(states.keys()), now)
    const boot = await bootTime($)
    const workers: Worker[] = agents.map(agent => {
      const id = text(agent.sessionId)

      return fromSession(agent, states.get(id), self, boot, subagents.get(id), registry?.get(id))
    })
    const known = new Set(workers.map(one => one.id))
    // A live session Claude Code records that the `claude agents` list does not have (yet: it is read less often).
    // Only where /proc tells a live record from one a crashed session left (Linux); elsewhere records only add to the
    // sessions the list has, so a dead record never makes a card.
    const records = isProcReadable ? (registry ?? []) : []
    for (const [id, record] of records) {
      if (known.has(id)) continue
      const agent = {
        sessionId: id,
        cwd: record.cwd,
        name: record.name,
        kind: record.kind,
        status: record.status,
        startedAt: record.startedAt,
      }
      workers.push(fromSession(agent, states.get(id), self, boot, subagents.get(id), record))
      known.add(id)
    }
    for (const [id, state] of states) {
      const extra = known.has(id) ? null : fromState(state, now, self, subagents.get(id))
      if (extra) workers.push(extra)
    }
    const progress: ProgressRun[] = []
    for (const run of await readJsonDir($, `${dir}/runs`)) {
      // A file with a kind is an /ap-parallel or /ap-one-by-one run (run_progress.py); cross-check runs have none.
      if (run.kind !== undefined) {
        const one = fromProgress(run, now)
        if (one) progress.push(one)
        continue
      }
      let processAlive = true
      if (
        (run.status === 'starting' || run.status === 'running') &&
        typeof run.pid === 'number' &&
        Number.isInteger(run.pid) &&
        run.pid > 0
      ) {
        processAlive = await isAlive($, run.pid, run.pid_started)
      }
      const worker = fromRun(run, now, processAlive)
      if (worker) workers.push(worker)
    }
    // Runs still going first, then the newest.
    progress.sort(
      (a, b) => Number(isProgressOver(a)) - Number(isProgressOver(b)) || (b.createdAt ?? 0) - (a.createdAt ?? 0),
    )
    // Hidden cards are shared by the panel in every session, and stay listed after their session is gone: the id is
    // the session's own, never a new session's.
    const forever = await readHidden($, dir)
    if (JSON.stringify(forever) !== JSON.stringify(await read($, hiddenForever))) await update($, hiddenForever, () => forever)
    next = { workers, progress, refreshedAt: now, error: null, staleSince: null }
  } catch (error) {
    failed = error instanceof Error ? error.message : String(error)
  }
  // A failed read never empties the board: it keeps the last good workers, marked stale since that read, so the
  // panel and the band never show fewer sessions waiting than there are.
  const before = await read($, board)
  const fresh =
    next ?? { ...before, refreshedAt: now, error: failed, staleSince: before.staleSince ?? (before.refreshedAt || now) }

  // Times move every minute, so the key keeps the minute; a request whose hold ended since changes it too, so the
  // views, which judge the hold by `refreshedAt`, drop its controls on this refresh.
  const held = fresh.workers.map(one => isHeldNow(one, now))
  const key = JSON.stringify({ ...fresh, refreshedAt: Math.floor(now / 60_000), held })
  if (key !== lastKey) {
    lastKey = key
    // A read that started earlier than the one stored (one left running by a reload) does not replace it.
    await update($, board, current => (current.refreshedAt > now ? current : fresh))
  }
}

// While this session shows the Fleet pane, its poll touches `pane-alive` in the fleet folder every PANE_BEAT_MS: a hook
// in panel mode (scripts/fleet_state.py) waits for a decision only when some pane touched it in the last 60 s, and
// otherwise lets the session ask in its own dialog at once.
const PANE_BEAT_MS = 20_000
let lastBeat = 0

async function beat($: EngineInterface) {
  const now = await $.clock.now()
  if (now >= lastBeat && now - lastBeat < PANE_BEAT_MS) return
  if (!(await $.ui.panes()).some(pane => pane.id === PANE)) return
  lastBeat = now
  await $.fs.write(`${await home($)}/pane-alive`, `${now}\n`)
}

// One refresh at a time: the poll skips a tick while one runs (`claude agents` may take up to its 10 s timeout, and
// the poll comes every 5 s), and a refresh asked for meanwhile (after a write of the panel's own) runs once more
// after it, shared by everyone who asked, so its read comes after their change and no older read lands last.
let loading: Promise<void> | null = null
let queued: Promise<void> | null = null

function refresh($: EngineInterface): Promise<void> {
  if (!loading) {
    loading = load($).finally(() => {
      loading = null
    })

    return loading
  }
  if (!queued) {
    const again = () => {
      queued = null

      return refresh($)
    }
    queued = loading.then(again, again)
  }

  return queued
}

// The tool call's step in this session's state file, with the fields fleet_state.py writes for PostToolUse: the session
// works again, and what it waited for is over. The hook writes that file under its own lock, which the mod cannot take:
// the mod writes only at the version it read (`ifVersion`), so a change of the hook's in between is read again, not
// lost. A file the hook has not made yet (the session's start) is left to it.
const RESERVED = new Set(['tool', 'tool_use_id', 'agentId', 'requestMeta', 'consent'])

const stepOf = (call: Raw) =>
  action(text(call.tool), Object.fromEntries(Object.entries(call).filter(([key]) => !RESERVED.has(key))))

async function recordStep($: EngineInterface, call: Raw, step: string) {
  const dir = await home($)
  const session = await $.session.id()
  const path = `${dir}/sessions/${session}.json`
  // `agentId` is set on every loop but the main one.
  const isMainLoop = !text(call.agentId)
  // As fleet_state.py's panel_mode: the panel's switch wins; without one, FLEET_APPROVALS=panel.
  let panelMode = (await $.env.get('FLEET_APPROVALS')) === 'panel'
  if (await $.fs.exists(`${dir}/panel/${session}`)) {
    panelMode = (await $.fs.read(`${dir}/panel/${session}`)).trim() !== 'off'
  }
  for (let attempt = 0; attempt < 3; attempt++) {
    const found = await $.fs.stat(path).catch(() => null)
    if (!found || found.kind !== 'file' || !found.version) return
    const state = JSON.parse(await $.fs.read(path)) as Raw
    // Only the main conversation's own calls: a subagent's go to its own record, so the opened card can say whose
    // step is whose.
    const steps = [...(Array.isArray(state.steps) ? (state.steps as unknown[]).map(text) : []), step].slice(-STEPS)
    const active = { ...state, panel_mode: panelMode, last_activity_at: new Date(await $.clock.now()).toISOString() }
    // A call of another loop (a subagent, a teammate, the engine's own fork for compaction or memory) says nothing of
    // the main conversation: what it waits for, or the error its turn ended on, stays.
    const changed = isMainLoop
      ? {
          ...active,
          status: 'working',
          waiting_for: null,
          reason: null,
          waiting_since: null,
          request: null,
          failure: null,
          last_step: step,
          steps,
        }
      : active
    const written = await $.fs.write(path, JSON.stringify(changed, null, 1), { ifVersion: found.version })
    if (written.isSet) return
  }
}

// A report that hands a decision back: NEEDS_DECISION at the start of a line, as `STATUS: NEEDS_DECISION`. Each report
// of a subagent sets it anew, so a later report without it clears it.
const NEEDS_DECISION = /^\s*(STATUS:\s*)?NEEDS_DECISION\b/m

// This session's subagents in the fleet folder, written by its mod alone; one change at a time.
let subagentWrites: Promise<void> = Promise.resolve()

function changeSubagents($: EngineInterface, change: (list: Subagent[], now: number) => Subagent[]) {
  const write = async () => {
    const dir = await home($)
    const session = await $.session.id()
    const path = `${dir}/subagents/${session}.json`
    // Only a session the hook records: the panel shows subagents on its card, and nothing would clean up after one
    // without it.
    if (!(await $.fs.exists(`${dir}/sessions/${session}.json`))) return
    const now = await $.clock.now()
    let list: Subagent[] = []
    try {
      if (await $.fs.exists(path)) list = toSubagents((JSON.parse(await $.fs.read(path)) as Raw).agents, now)
    } catch {
      // A broken record starts over.
    }
    const kept = change(list, now).slice(-SUBAGENTS)
    // A change that changes nothing (a step of a loop that is no recorded subagent) writes nothing.
    if (JSON.stringify(kept) === JSON.stringify(list) && (await $.fs.exists(path))) return
    await $.fs.write(path, JSON.stringify({ session_id: session, agents: kept }))
  }
  subagentWrites = subagentWrites.then(write).catch(() => undefined)

  return subagentWrites
}

// A subagent's steps: its tool calls (`tool.call` with its `agentId`) are held in memory and written at most every
// SUBAGENT_STEP_MS per subagent; those held back are written with the next write or on the next poll. The record keeps
// the newest as the current step, the last SUBAGENT_STEPS of them and the count. A loop that is no recorded subagent (a
// teammate, the engine's fork for compaction or memory) matches no record and writes nothing.
const pendingSteps = new Map<string, { steps: string[]; count: number; at: number }>()

// A subagent record with the held steps added: `isDone` keeps its current step empty.
const withSteps = (one: Subagent, held: { steps: string[]; count: number; at: number }, isDone = false): Subagent => ({
  ...one,
  steps: [...one.steps, ...held.steps].slice(-SUBAGENT_STEPS),
  stepCount: one.stepCount + held.count,
  lastStep: isDone ? '' : (held.steps.at(-1) ?? one.lastStep),
  lastStepAt: isDone ? null : held.at,
})
const stepWrittenAt = new Map<string, number>()

function flushSubagentSteps($: EngineInterface) {
  if (pendingSteps.size === 0) return subagentWrites
  const due = new Map(pendingSteps)
  pendingSteps.clear()

  return changeSubagents($, (list, now) => {
    for (const id of due.keys()) stepWrittenAt.set(id, now)

    return list.map(one => {
      const found = due.get(one.id)

      return found && one.doneAt === null ? withSteps(one, found) : one
    })
  })
}

async function recordSubagentStep($: EngineInterface, agentId: string, step: string) {
  const now = await $.clock.now()
  const held = pendingSteps.get(agentId)
  pendingSteps.set(agentId, { steps: [...(held?.steps ?? []), step].slice(-SUBAGENT_STEPS), count: (held?.count ?? 0) + 1, at: now })
  const last = stepWrittenAt.get(agentId)
  if (last !== undefined && now - last < SUBAGENT_STEP_MS) return
  await flushSubagentSteps($)
}

// The person hears of a finished subagent, or one that wants a decision, from the session that spawned it (its own
// `agent.report`), so no other session's panel repeats it. `push` raises a notification through the person's own
// channel (`$.ui.notify`), and falls back to a toast where none was sent.
async function notifySubagent($: EngineInterface, mode: NotifyMode, agentId: string, line: string) {
  if (mode === 'off') return
  if (mode === 'push') {
    const sent = await $.ui.notify(line, { title: 'Fleet', key: `subagent-${agentId}` }).catch(() => null)
    if (sent?.isSent) return
  }
  $.ui.toast(line)
}

async function notifyMode($: EngineInterface, configured: NotifyMode): Promise<NotifyMode> {
  const fromEnv = ((await $.env.get('FLEET_SUBAGENT_NOTIFY')) ?? '').trim()

  return NOTIFY_MODES.find(mode => mode === fromEnv) ?? configured
}

const subagentNotice = (description: string, status: string, needsDecision: boolean) => {
  const s = S().subagentNotifyWhat
  const what = needsDecision ? s.needsDecision : status === 'failed' ? s.failed : status === 'stopped' ? s.stopped : s.done

  return `Subagent ${what}: ${description}`
}

// The git scan (git.ts) over the board's sessions, into its own atom; one at a time.
let scanning: Promise<void> | null = null

async function scanBoard($: EngineInterface, now: number) {
  const dir = await home($)
  const found = await scanGit($, now, dir, (await read($, board)).workers)
  await update($, gitBoard, () => found)
}

// Starts a git scan when one is due and none runs; FLEET_GIT=off turns the scan off.
async function maybeScanGit($: EngineInterface) {
  // Turned off after a scan: its results leave the cards and the band.
  if ((await $.env.get('FLEET_GIT')) === 'off') {
    if ((await read($, gitBoard)).scannedAt !== 0) await update($, gitBoard, () => EMPTY_GIT)
    return
  }
  if (scanning) return scanning
  const now = await $.clock.now()
  const last = (await read($, gitBoard)).scannedAt
  if (last > 0 && now >= last && now - last < GIT_MS) return
  scanning = scanBoard($, now)
    .catch(async () => {
      // A scan that failed as a whole waits for its next turn like a good one.
      await update($, gitBoard, current => ({ ...current, scannedAt: now }))
    })
    .finally(() => {
      scanning = null
    })

  return scanning
}

// The decisions this mod wrote, by request: a claim left at WRITING because the update after the write failed still
// counts as written for the views and for a second decision.
const written = new Map<string, string>()

// A request's claim in `sent` as the views show it: the written decision's kind, WRITING while it is written, or none.
const claimOf = (done: Record<string, string>, id: string | null | undefined) => {
  const claim = id ? done[id] : undefined

  return claim === WRITING && id ? (written.get(id) ?? WRITING) : claim
}

// The person's decision for a request, for the hook that waits on it, and a line in the panel's history. Every path
// (card buttons, keys, slash commands) comes here, and nothing is written unless a hook may still wait on the request
// (notWaited); the request is claimed in `sent` before the write, so a second decision for it from this panel is
// refused, and then in the fleet folder (decisions/REQUEST.claim, created only while absent), which the hook also
// claims as its wait ends (fleet_state.py take()): of the hook and every panel only the first gets it, so a decision is
// written only while its hook still waits. Only the write itself can fail after the claim (it then gives both claims
// back). Returns why nothing was written, '' once it was, or 'noHistory' once it was but its history line could not be
// written.
async function decide($: EngineInterface, worker: Worker, decision: Decision): Promise<Refusal | '' | 'noHistory'> {
  const id = worker.request?.id
  if (!id) return 'changed'
  const { why, now } = await notWaited($, worker)
  if (why) return why
  const dir = await home($)
  const row = { id, by: 'fleet-board', ts: new Date(now).toISOString(), session: worker.id, name: worker.name, ...decision }
  let isClaimed = false
  let isPending = false
  await update($, sent, all => {
    isClaimed = !all[id]
    isPending = all[id] === WRITING && !written.has(id)
    return isClaimed ? { ...all, [id]: WRITING } : all
  })
  if (!isClaimed) return isPending ? 'pending' : 'decided'
  const claim = `${dir}/decisions/${id}.claim`
  let claimed: { isSet?: boolean; version?: number }
  try {
    claimed = await $.fs.write(claim, JSON.stringify({ id, by: 'fleet-board', session: await $.session.id(), ts: row.ts }), {
      ifVersion: 0,
    })
  } catch (error) {
    await update($, sent, ({ [id]: _, ...rest }) => rest)
    throw error
  }
  if (!claimed?.isSet) {
    // The hook's wait ended, or a panel in another session decided first: give this panel's claim back.
    await update($, sent, ({ [id]: _, ...rest }) => rest)
    const owner = await $.fs.read(claim).then(body => (JSON.parse(body) as Raw).by, () => undefined)

    return owner === 'hook' ? 'timeout' : 'decided'
  }
  // The card the person decided on: the hook ignores a decision whose card differs from the request it recorded, so a
  // process that rewrote the card in the state file gets nothing approved (fleet_state.py decision()).
  const card = worker.request
  const shown = { action: card?.action ?? '', why: card?.why ?? '', questions: card?.questions ?? [] }
  try {
    await $.fs.write(`${dir}/decisions/${id}.json`, JSON.stringify({ ...row, shown }))
  } catch (error) {
    // No condition: the file exists, so nobody else can have created it since this panel's claim.
    await $.fs.remove(claim).catch(() => undefined)
    await update($, sent, ({ [id]: _, ...rest }) => rest)
    throw error
  }
  written.set(id, decision.kind)
  // The decision file is written: a failed update leaves WRITING in `sent`, which `written` overrides.
  await update($, sent, all => ({ ...all, [id]: decision.kind })).catch(() => undefined)
  // The decision is written and stays claimed; a missing history line only adds a warning.
  let isHistoryMissing = false
  try {
    const history = `${dir}/history.jsonl`
    const before = (await $.fs.exists(history)) ? await $.fs.read(history) : ''
    const action = worker.request?.action || worker.request?.questions[0]?.question || ''
    await $.fs.write(history, `${before}${JSON.stringify({ ...row, action })}\n`)
  } catch {
    isHistoryMissing = true
  }
  const label = S().sentLabel[decision.kind] ?? decision.kind
  const what = `${worker.name} · ${label}${decision.text ? `: ${decision.text}` : ''}`
  $.ui.toast(isHistoryMissing ? `${what} · ${S().decisionWritten}${historyNote(true)}` : what)

  return isHistoryMissing ? 'noHistory' : ''
}

async function setPanelMode($: EngineInterface, worker: Worker, isOn: boolean) {
  const dir = await home($)
  await $.fs.write(`${dir}/panel/${worker.id}`, isOn ? 'on\n' : 'off\n')
  $.ui.toast(isOn ? S().toastPanelOn(worker.name) : S().toastPanelOff(worker.name))
  await refresh($)
}

async function control($: EngineInterface, worker: Worker, verb: 'stop' | 'respawn') {
  const done = await $.process.run(['claude', verb, worker.ref], { timeoutMs: 30_000 })
  $.ui.toast(
    done.exitCode === 0
      ? S().toastControlOk(worker.name, verb)
      : S().toastControlFail(worker.name, verb, done.stderr.trim() || done.exitCode),
  )
  await refresh($)
}

// Ends another interactive or headless session's process with SIGTERM, as closing its terminal would; its
// conversation stays and `claude --resume` opens it again. Only when the pid is still that session's: its start time
// matches the record's, or, without one, the process is a claude one.
async function closeSession($: EngineInterface, worker: Worker) {
  await update($, closing, () => null)
  const pid = worker.pid
  let isSame = pid !== null && !worker.isSelf && (await isAlive($, pid, worker.procStart))
  if (isSame && pid !== null && !worker.procStart) {
    const command = await $.fs.read(`/proc/${pid}/cmdline`).catch(() => '')
    isSame = /claude/i.test(command)
  }
  if (!isSame || pid === null) {
    $.ui.toast(S().toastProcessGone(worker.name))
    await refresh($)
    return
  }
  const done = await $.process.run(['kill', '-TERM', String(pid)], { timeoutMs: 10_000 })
  $.ui.toast(
    done.exitCode === 0
      ? S().toastClosed(worker.name, worker.id)
      : S().toastKillFail(worker.name, done.stderr.trim() || done.exitCode),
  )
  await refresh($)
}

// Hide forever, or Show again.
async function setHidden($: EngineInterface, worker: Worker, how: 'forever' | 'show') {
  const dir = await home($)
  const now = await $.clock.now()
  // The file's new list, or null when it does not change.
  const change = async (file: string, isOn: boolean) => {
    const path = `${dir}/${file}`
    // A file that does not parse is left as it is: writing over it would lose every id in it.
    if (await $.fs.exists(path)) {
      try {
        JSON.parse(await $.fs.read(path))
      } catch {
        $.ui.toast(S().toastHiddenBroken(path))
        return null
      }
    }
    const all = await readHidden($, dir, file)
    if (!isOn && all[worker.id] === undefined) return null
    if (isOn) all[worker.id] = now
    else delete all[worker.id]
    await $.fs.write(`${dir}/${file}`, JSON.stringify(all))

    return all
  }
  const forever = await change(FOREVER_FILE, how === 'forever')
  if (forever) await update($, hiddenForever, () => forever)
  if (how === 'forever') $.ui.toast(S().toastHiddenForever(worker.name))
}

// The panel opens by itself only where it is a sidebar beside the conversation, never inline over it: where
// Claude Code Desktop is attached, or for a remote client that said its layout docks a pane (`docks`). What that
// rests on: a client's `viewport.isFullscreen` (on `session.attach`, or on a later render once the client reports
// its size) is the engine's word for "this surface docks a pane", and the mobile app reports `false`; a client that
// has not said is left alone. `$.ui.open` may still answer `isPlaced: false` (an unasked pane waits for room); the
// person then opens it with /fleet. Once per session unless the person closed it; FLEET_PANEL_AUTO=off turns it off.
async function openBeside($: EngineInterface, docks = false) {
  if ((await $.env.get('FLEET_PANEL_AUTO')) === 'off' || (await read($, closedByPerson))) return
  if (!docks && !(await $.session.surfaces()).includes('desktop')) return
  if ((await $.ui.panes()).some(pane => pane.id === PANE)) return
  await refresh($)
  await $.ui.open({ id: PANE, title: TITLE })
}

// A remote client that reports a docking layout only after it attached is seen on its first render of the band.
let isDockSeen = false

async function copyReopen($: EngineInterface, worker: Worker, args: string[], surface: Parameters<EngineInterface['ui']['copy']>[0]['surface']) {
  const line = reopenLine(worker, args)
  const copied = await $.ui.copy({ text: line, surface })
  $.ui.toast(copied.isCopied ? S().toastCopied(line) : S().toastCopyManual(line))
}

// Opens the conversation in a new terminal window on this machine: a tmux window inside tmux, a Ghostty window
// (setsid -f: the engine waits for what it starts, and the window must outlive the call), Terminal on macOS.
async function openReopen($: EngineInterface, worker: Worker, args: string[]) {
  let argv: string[] | null = null
  if (await $.env.get('TMUX')) argv = ['tmux', 'new-window', '-c', worker.cwd, '-n', worker.name, ...args]
  else if ((await $.env.get('TERM_PROGRAM')) === 'ghostty' && (await $.process.run(['uname', '-s'])).stdout.trim() === 'Linux') {
    argv = ['setsid', '-f', 'ghostty', `--working-directory=${worker.cwd}`, '-e', ...args]
  } else if ((await $.process.run(['uname', '-s'])).stdout.trim() === 'Darwin') {
    const script = reopenLine(worker, args).replaceAll('\\', '\\\\').replaceAll('"', '\\"')
    argv = ['osascript', '-e', `tell application "Terminal" to do script "${script}"`, '-e', 'tell application "Terminal" to activate']
  }
  if (!argv) {
    $.ui.toast(S().toastCannotOpenWindow(reopenLine(worker, args)))
    return
  }
  const done = await $.process.run(argv, { timeoutMs: 10_000 })
  $.ui.toast(
    done.exitCode === 0
      ? S().toastOpenedWindow(worker.name)
      : S().toastOpenWindowFail(worker.name, done.stderr.trim() || done.exitCode, reopenLine(worker, args)),
  )
}

async function showLog($: EngineInterface, worker: Worker) {
  const done = await $.process.run(['claude', 'logs', worker.ref], { timeoutMs: 15_000 })
  const lines = (done.exitCode === 0 ? done.stdout : done.stderr).split('\n').filter(line => line.trim() !== '')
  await update($, logs, all => ({ ...all, [worker.id]: lines.slice(-15) }))
}

async function findRequest($: EngineInterface, id: string) {
  const state = await read($, board)

  return state.workers.find(one => one.request?.id === id)
}

// Why no hook waits for a decision on a worker's request ('' when one may), and the time of the check, from the
// session's state as the hook left it now, not as the board's last refresh saw it: the hook may have recorded a timeout
// (fleet_state.py settle()) or a new request since. Only a request the hook holds carries `held_until`, and the hold
// ends then even when the hook could not record its timeout.
async function notWaited($: EngineInterface, worker: Worker): Promise<{ why: Refusal | ''; now: number }> {
  const now = await $.clock.now()
  const id = worker.request?.id ?? ''
  let state: Raw = {}
  try {
    const parsed: unknown = JSON.parse(await $.fs.read(`${await home($)}/sessions/${worker.id}.json`))
    if (parsed && typeof parsed === 'object') state = parsed as Raw
  } catch {
    // A state file gone or half written: the request cannot be confirmed, so nothing is written.
  }
  const request = state.request as Raw | null | undefined
  const heldUntil = request?.held_until
  if (!id || text(request?.id) !== id) return { why: 'changed', now }
  if (text(state.panel_timeout) === id || (typeof heldUntil === 'number' && heldUntil <= now)) return { why: 'timeout', now }
  if (typeof heldUntil !== 'number') return { why: 'mode', now }

  return { why: '', now }
}

export const register: Register = (on, options) => {
  const configured = NOTIFY_MODES.find(mode => mode === options?.subagentNotify) ?? 'off'
  const configuredLang = options?.lang

  on('session.start', async ($, e, next) => {
    setLang(resolveLang(await $.env.get('FLEET_LANG'), configuredLang))
    projectColors = {
      ...parseColors(typeof options?.projectColors === 'string' ? options.projectColors : ''),
      ...parseColors((await $.env.get('FLEET_PROJECT_COLORS')) ?? ''),
    }
    await $.command.register({
      name: 'fleet',
      description: 'Open the Fleet panel: every session and what waits for you (/fleet text: the same as text)',
    })
    await $.command.register({
      name: 'fleet-answer',
      description: 'Answer a question from the Fleet panel: /fleet-answer <request id> <answer>',
    })
    await $.command.register({
      name: 'fleet-deny',
      description: 'Deny a request from the Fleet panel: /fleet-deny <request id> [instruction]',
    })
    await refresh($)
    $.clock.every(POLL_MS, () => {
      void beat($).catch(() => undefined)
      const flushed = flushSubagentSteps($)
      // The git scan comes after the board's own state, when due (every GIT_MS), and never holds a refresh or the
      // tick: it is started, not awaited.
      const scan = () => {
        void maybeScanGit($).catch(() => undefined)
      }

      return loading ? flushed : flushed.then(() => refresh($)).then(scan)
    })
    const started = await next(e)
    await openBeside($).catch(() => undefined)

    return started
  })

  // Any remote client: Claude Code Desktop unless it says it does not dock (as before), another client only when it
  // says it docks. The terminal raises no attach.
  on('session.attach', async ($, e, next) => {
    const attached = await next(e)
    const docks = e.viewport?.isFullscreen
    if (docks === true || (e.surface === 'desktop' && docks !== false)) {
      await openBeside($, true).catch(() => undefined)
    }

    return attached
  })

  on('ui.close', async ($, e, next) => {
    if (e.id === PANE && e.origin.kind === 'person') await update($, closedByPerson, () => true)

    return next(e)
  })

  // Each tool call's step, written by the mod in place of a hook process per call (PostToolUse): observed only.
  on('tool.call', async ($, e, next) => {
    const result = await next(e)
    if (typeof result.deny !== 'string') {
      const call = e as unknown as Raw
      const step = stepOf(call)
      await recordStep($, call, step).catch(() => undefined)
      const agentId = text(call.agentId)
      if (agentId) await recordSubagentStep($, agentId, step).catch(() => undefined)
    }

    return result
  })

  // This session's subagents, for its card in every panel: observed only, the spawn and the report pass unchanged.
  on('agent.spawn', async ($, e, next) => {
    const spawned = await next(e)
    const id = spawned.agentId
    if (id) {
      await changeSubagents($, (list, now) => [
        ...list.filter(one => one.id !== id),
        {
          id,
          description: safe(e.description || e.subagentType, 120),
          type: e.subagentType,
          startedAt: now,
          doneAt: null,
          status: '',
          needsDecision: false,
          lastStep: '',
          lastStepAt: null,
          model: safe(e.model ?? '', 60),
          background: e.background === true,
          steps: [],
          stepCount: 0,
        },
      ])
    }

    return spawned
  })

  on('agent.report', async ($, e, next) => {
    const reported = await next(e)
    const needsDecision = NEEDS_DECISION.test(e.text)
    const held = pendingSteps.get(e.agentId)
    pendingSteps.delete(e.agentId)
    stepWrittenAt.delete(e.agentId)
    let description = ''
    await changeSubagents($, (list, now) =>
      list.map(one => {
        if (one.id !== e.agentId) return one
        description = one.description
        const counted = held && one.doneAt === null ? withSteps(one, held, true) : one

        return { ...counted, doneAt: now, status: e.status, needsDecision, lastStep: '', lastStepAt: null }
      }),
    )
    const line = subagentNotice(description || safe(e.subagentType, 120), e.status, needsDecision)
    await notifySubagent($, await notifyMode($, configured), e.agentId, line).catch(() => undefined)

    return reported
  })

  // The model may not write the panel's control files: decisions must come from the person.
  on('tool.check', async ($, e, next) => {
    if (e.tool_use_id && !e.isReadOnly && writesControl(e.input)) {
      return {
        decision: 'deny',
        reason: 'The Fleet control files (decisions/ and panel/ in the fleet folder) are written only by the person through the Fleet panel.',
      }
    }

    return next(e)
  })

  // `/fleet` opens the panel; where no client places it, or with `text`, it answers with the panel as text, shown to
  // the person and kept out of the model's requests. Over Remote Control too: a client that places the pane gets
  // the pane and a short answer.
  on('command.run', { command: 'fleet' }, async ($, e) => {
    await refresh($)
    await update($, closedByPerson, () => false)
    const opened = await $.ui.open({ id: PANE, title: TITLE })
    if (opened.isPlaced && e.args.trim() !== 'text') return { text: 'Fleet panel opened.' }
    const state = await read($, board)
    const hiddenAt = await read($, hiddenForever)
    const now = state.refreshedAt || (await $.clock.now())
    const visible = state.workers.filter(one => !isHidden(one, hiddenAt, now))

    const gits = await read($, gitBoard)

    return shown(
      asText(visible, state.workers.length - visible.length, now, await read($, sent), staleNote(state), gits, state.progress ?? []),
    )
  })

  on('command.run', { command: 'fleet-answer' }, async ($, e) => {
    if (!isPerson(e.origin.kind)) return refused(e.origin.kind)
    const [, id = '', reply = ''] = /^(\S+)\s+([\s\S]+)$/.exec(e.args.trim()) ?? []
    const worker = id ? await findRequest($, id) : undefined
    if (!worker || worker.request?.kind !== 'question' || !reply.trim()) {
      return shown('Usage: /fleet-answer <request id> <answer>, for an open question of a session in panel mode.')
    }
    const category = (await read($, categories))[id] ?? 'task'
    const why = await decide($, worker, { kind: 'answer', text: reply.trim(), category })
    if (why && why !== 'noHistory') return shown(refusalText(why, worker))

    return shown(`Answer for ${worker.name} written; its hook takes it while it waits.${historyNote(why === 'noHistory')}`)
  })

  on('command.run', { command: 'fleet-deny' }, async ($, e) => {
    if (!isPerson(e.origin.kind)) return refused(e.origin.kind)
    const [, id = '', rest = ''] = /^(\S+)\s*([\s\S]*)$/.exec(e.args.trim()) ?? []
    const worker = id ? await findRequest($, id) : undefined
    if (!worker || worker.request?.kind !== 'approval') {
      return shown('Usage: /fleet-deny <request id> [instruction], for an open request of a session in panel mode.')
    }
    const reason = rest.trim()
    const why = await decide($, worker, { kind: 'deny', text: reason || undefined })
    if (why && why !== 'noHistory') return shown(refusalText(why, worker))

    return shown(
      (reason
        ? `${worker.name}: denial with instruction written; its hook takes it while it waits.`
        : `${worker.name}: denial written; its hook takes it while it waits.`) + historyNote(why === 'noHistory'),
    )
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Button, Text } = $.ui.resolve(e)
    const state = await read($, board)
    const open = await read($, expanded)
    const chosen = await read($, categories)
    const done = await read($, sent)
    const logLines = await read($, logs)
    const hiddenAt = await read($, hiddenForever)
    const isShowingHidden = await read($, showHidden)
    const gits = await read($, gitBoard)
    const picked = await read($, selected)
    const pending = await read($, confirming)
    const toClose = await read($, closing)
    const now = state.refreshedAt || (await $.clock.now())
    const visible = state.workers.filter(one => !isHidden(one, hiddenAt, now))
    // The terminal and Claude Code Desktop draw a card's border; other clients (the mobile app, claude.ai over
    // Remote Control) may not, so there a coloured rule opens each card instead.
    const isFramed = e.surface === 'terminal' || e.surface === 'desktop'
    const rule = '─'.repeat(Math.max(10, Math.min(48, (e.props.bodyColumns || 40) - 2)))
    const hiddenCount = state.workers.length - visible.length
    // A subagent row: inside the card's border and padding (4 columns where drawn), after its 2-space indent.
    const rowWidth = Math.max(20, (e.props.bodyColumns || 40) - (isFramed ? 6 : 2))

    const toggle = (id: string) =>
      update($, expanded, list => (list.includes(id) ? list.filter(one => one !== id) : [...list, id]))

    // Keys while the pane has the focus (ctrl+x tab): a waiting card's number picks it (again: opens it), `o` opens the
    // picked card, `a` / `d` ask to approve or deny its request and only `y` then sends it (`n` drops it): no decision
    // is ever sent by one key.
    const pick = async (id: string) => {
      if (picked === id) await toggle(id)
      else await update($, selected, () => id)
      await update($, confirming, () => null)
    }
    // `y` sends for the request that was shown when `a` / `d` was pressed, never for one that replaced it since:
    // the request is looked up again by its id, still an approval, and decide() checks that a hook still waits on it.
    // A button or key whose decision is not written says why in a toast.
    const send = async (worker: Worker, decision: Decision) => {
      const why = await decide($, worker, decision)
      if (why && why !== 'noHistory') $.ui.toast(refusalToast(why, worker))
    }
    const confirm = async (requestId: string, kind: 'approve' | 'deny') => {
      await update($, confirming, () => null)
      const worker = await findRequest($, requestId)
      if (!worker || worker.request?.kind !== 'approval') {
        $.ui.toast(S().toastRequestChanged)
        return
      }
      await send(worker, { kind })
    }

    const s = S()
    const card = (worker: Worker) => {
      const status = look(worker, now)
      const color = projectColor(worker.project, projectColors)
      const isOpen = open.includes(worker.id)
      const request = worker.request
      const requestId = request?.id ?? ''
      const decided = claimOf(done, requestId)
      const isHeld = isHeldNow(worker, now)
      const canDecide = isHeld && Boolean(requestId) && !decided && request?.kind !== 'plan'
      const category = chosen[requestId] ?? 'task'
      const single = request?.kind === 'question' && request.questions.length === 1 ? request.questions[0] : undefined
      const meta = [AGENT[worker.agent] ?? worker.agent, s.kind[worker.kind], worker.isSelf ? s.thisSession : '']
        .filter(Boolean)
        .join(' · ')
      const times = [
        worker.startedAt === null ? '' : s.startedAgo(started(worker.startedAt, now), span(now - worker.startedAt)),
        worker.lastActivityAt === null ? '' : s.activityAgo(span(now - worker.lastActivityAt)),
        worker.waitingSince === null ? '' : s.waitingForDuration(span(now - worker.waitingSince)),
      ].filter(Boolean)
      const isBackground = worker.kind === 'background'
      const isCardHidden = isHidden(worker, hiddenAt, now)
      const isOver = ['done', 'stopped', 'failed', 'lost'].includes(worker.status)
      // A lost session has no process: stop, respawn and logs would only fail.
      const isControllable = isBackground && worker.status !== 'lost'
      // Another interactive or headless session with a live process: the panel can end it (SIGTERM), after a second
      // press. Offered on an opened card.
      const canClose = !worker.isSelf && !isBackground && worker.kind !== 'run' && worker.pid !== null && !isOver
      const reopen = reopenArgs(worker)
      const number = numbers.get(worker.id)
      const isPicked = picked === worker.id
      // y / n only while the session still shows the request they were asked for, and it can still be decided.
      const asked = pending?.id === worker.id && pending.requestId === requestId && canDecide ? pending.kind : null
      const found = gits.byWorker[worker.id]
      const counts = subagentCounts(worker.subagents)
      // The header's time: how long it waits, else since its last activity, else since its start (an inactive card's
      // label already says how long).
      const since = worker.waitingSince ?? worker.lastActivityAt ?? worker.startedAt
      const when = status.group === 'inactive' || since === null ? '' : span(now - since)
      const isForever = hiddenAt[worker.id] !== undefined
      // A collapsed card: its header, its running subagents and, while it asks the person, the request with its
      // buttons; an opened one (⋯) shows all the rest.
      const running = worker.subagents.filter(one => one.doneAt === null && !one.needsDecision)
      const canPanelOn = worker.hasHooks && !worker.panelMode && request !== null && !['plan', 'input'].includes(request.kind)

      return (
        <Box
          key={worker.id}
          flexDirection="column"
          {...(isFramed ? { borderStyle: 'round' as const, borderColor: color, paddingX: 1 } : {})}
          marginBottom={1}
        >
          {!isFramed && <Text color={color}>{rule}</Text>}
          <Box justifyContent="space-between">
            <Box gap={1}>
              {number !== undefined && (
                <Button key={`${worker.id}:pick`} plain hotkey={String(number)} label={isPicked ? '▶' : String(number)} onPress={() => pick(worker.id)} />
              )}
              <Text>
                <Text color={color}>[{worker.project}]</Text> <Text bold>{worker.name}</Text>
                {counts ? <Text dimColor> {counts}</Text> : null}
                {isCardHidden ? <Text dimColor> · {s.hiddenForeverTag}</Text> : null}
              </Text>
            </Box>
            <Box gap={1}>
              <Text color={status.color}>{status.label}</Text>
              {when ? <Text dimColor>{when}</Text> : null}
            </Box>
          </Box>
          {!isOpen &&
            running.map(one => (
              <Text dimColor>
                {short(`  ▸ ${[one.description, one.lastStep || s.subagentRunningWord, span(now - one.startedAt)].join(' · ')}`, rowWidth)}
              </Text>
            ))}
          {isOpen && <Text dimColor>{meta}</Text>}
          {toClose === worker.id && canClose && (
            <Text color="warning">{s.closingConfirm(worker.pid, worker.id)}</Text>
          )}
          {isOpen && (
            <Box flexDirection="column">
              {times.length > 0 && <Text dimColor>{times.join(' · ')}</Text>}
              {found?.git && <Text dimColor>{gitLine(found.git)}</Text>}
              {collisionRows(found?.collisions ?? []).map(line => (
                <Text color="warning">{line}</Text>
              ))}
              {status.isStuck && worker.lastActivityAt !== null && (
                <Text color="error">{s.noActivityFor(span(now - worker.lastActivityAt))}</Text>
              )}
              {worker.reason && worker.waitingFor === 'process' && <Text dimColor>{s.waitingPrefix(worker.reason)}</Text>}
              {worker.failure && <Text color="error">{failureLine(worker.failure)}</Text>}
              {worker.lastStep && <Text dimColor>{s.lastStepPrefix(worker.lastStep)}</Text>}
              {subagentLines(worker.subagents, now, rowWidth).map(row =>
                row.depth === 0 ? (
                  <Text dimColor>{row.text}</Text>
                ) : row.depth === 1 ? (
                  <Text color={row.color}>  {row.text}</Text>
                ) : (
                  <Text dimColor>    {row.text}</Text>
                ),
              )}
            </Box>
          )}

          {request?.kind === 'approval' && (
            <Box flexDirection="column" marginTop={1}>
              <Text color="permission">{s.asksPrefix(request.action || s.permissionWord)}</Text>
              {request.why && <Text>{s.whyPrefix(request.why)}</Text>}
            </Box>
          )}
          {request?.kind === 'question' &&
            request.questions.map(one => (
              <Box flexDirection="column" marginTop={1}>
                <Text color="warning">{one.question}</Text>
                {request.questions.length > 1 &&
                  one.options.map((option, index) => <Text dimColor>  {index + 1}) {option}</Text>)}
              </Box>
            ))}
          {request?.kind === 'plan' && <Text color="warning">{s.planWaitingPane}</Text>}
          {request?.kind === 'input' && <Text color="warning">{s.inputWaiting(request.action)}</Text>}
          {request?.kind === 'blocked' && <Text color="warning">{s.blockedWaitingPane(worker.ref)}</Text>}
          {isOpen && worker.status === 'lost' && lostLines(worker.ref).map(line => <Text color="warning">{line}</Text>)}
          {decided && <Text color={decided === WRITING ? 'warning' : 'success'}>{sentText(decided)}</Text>}
          {request && !['plan', 'blocked', 'input'].includes(request.kind) && !isHeld && (
            <Text dimColor>{s.decideInSessionPane(isBackground ? worker.ref : '')}</Text>
          )}

          {isOpen && (
            <Box flexDirection="column" marginTop={1}>
              <Text dimColor>id: {worker.id}</Text>
              {worker.cwd && <Text dimColor>{s.folderPrefix(worker.cwd)}</Text>}
              {worker.hasHooks && <Text dimColor>{s.panelModeLine(worker.panelMode)}</Text>}
              {worker.steps.length > 0 && <Text dimColor>{s.mainStepsHeader}</Text>}
              {worker.steps.map(step => (
                <Text dimColor>  – {step}</Text>
              ))}
              {worker.subagents
                .filter(one => one.steps.length > 0)
                .map(one => (
                  <Box key={`${worker.id}:steps:${one.id}`} flexDirection="column">
                    <Text dimColor>{subagentStepsTitle(one)}</Text>
                    {one.steps.map(step => (
                      <Text dimColor>  – {step}</Text>
                    ))}
                  </Box>
                ))}
              {(logLines[worker.id] ?? []).map(line => (
                <Text dimColor>  {line}</Text>
              ))}
            </Box>
          )}

          {asked && (
            <Box gap={1} marginTop={1}>
              <Text color="permission">{s.confirmPrompt(asked, worker.name, request?.action || s.permissionWord)}</Text>
              <Button key={`${worker.id}:yes`} plain hotkey="y" label={s.btnYes} onPress={() => confirm(requestId, asked)} />
              <Button key={`${worker.id}:no`} plain hotkey="n" label={s.btnNo} onPress={() => update($, confirming, () => null)} />
            </Box>
          )}
          {isPicked && !asked && (
            <Box gap={1} marginTop={1}>
              <Button key={`${worker.id}:key-open`} plain hotkey="o" label={isOpen ? s.btnCollapse : s.btnExpand} onPress={() => toggle(worker.id)} />
              {canDecide && request?.kind === 'approval' && (
                <Button
                  key={`${worker.id}:key-approve`}
                  plain
                  hotkey="a"
                  label={s.btnApproveKey}
                  onPress={() => update($, confirming, () => ({ id: worker.id, requestId, kind: 'approve' as const }))}
                />
              )}
              {canDecide && request?.kind === 'approval' && (
                <Button
                  key={`${worker.id}:key-deny`}
                  plain
                  hotkey="d"
                  label={s.btnDenyKey}
                  onPress={() => update($, confirming, () => ({ id: worker.id, requestId, kind: 'deny' as const }))}
                />
              )}
            </Box>
          )}

          <Box gap={1} marginTop={1} flexWrap="wrap">
            {canDecide && request?.kind === 'approval' && (
              <Button
                key={`${worker.id}:approve`}
                label={s.btnApprove}
                variant="primary"
                onPress={() => send(worker, { kind: 'approve' })}
              />
            )}
            {canDecide && request?.kind === 'approval' && (
              <Button
                key={`${worker.id}:deny`}
                label={s.btnDeny}
                onPress={() => $.prompt.fill({ text: `/fleet-deny ${requestId} ` })}
              />
            )}
            {canDecide &&
              single?.options.map((option, index) => (
                <Button
                  key={`${worker.id}:option-${index}`}
                  label={`${index + 1}) ${option}`}
                  variant={index === 0 ? 'primary' : undefined}
                  onPress={() => send(worker, { kind: 'answer', text: option, category })}
                />
              ))}
            {canDecide && request?.kind === 'question' && (
              <Button
                key={`${worker.id}:other`}
                label={s.btnOther}
                onPress={() => $.prompt.fill({ text: `/fleet-answer ${requestId} ` })}
              />
            )}
            {canDecide && request?.kind === 'question' && (
              <Button
                key={`${worker.id}:self`}
                label={s.btnDecideSelf}
                onPress={() => send(worker, { kind: 'decide_self' })}
              />
            )}
            {canDecide && (
              <Button
                key={`${worker.id}:skip`}
                label={s.btnSkipTask}
                onPress={() => send(worker, { kind: 'skip_task' })}
              />
            )}
            {canDecide && (
              <Button key={`${worker.id}:pause`} label={s.btnPause} onPress={() => send(worker, { kind: 'pause' })} />
            )}
            {canDecide && request?.kind === 'question' && (
              <Button
                key={`${worker.id}:category`}
                label={s.categoryLabel[category]}
                onPress={() =>
                  update($, categories, all => ({ ...all, [requestId]: CATEGORY_NEXT[all[requestId] ?? 'task'] }))
                }
              />
            )}
            {canPanelOn && (
              <Button
                key={`${worker.id}:panel-on`}
                label={s.btnPanelModeOn}
                onPress={() => setPanelMode($, worker, true)}
              />
            )}
            {isControllable && status.isStuck && (
              <Button key={`${worker.id}:respawn`} label={s.btnRespawn} onPress={() => control($, worker, 'respawn')} />
            )}
            {worker.hasHooks && !canPanelOn && (
              <Button
                key={`${worker.id}:panel-toggle`}
                label={worker.panelMode ? s.btnPanelModeOff : s.btnPanelModeOn}
                onPress={() => setPanelMode($, worker, !worker.panelMode)}
              />
            )}
            {isControllable && (
              <Button key={`${worker.id}:log`} label={s.btnViewLog} onPress={() => showLog($, worker)} />
            )}
            {isControllable && (
              <Button key={`${worker.id}:stop`} label={s.btnStopAgent} onPress={() => control($, worker, 'stop')} />
            )}
            {canClose && toClose !== worker.id && (
              <Button key={`${worker.id}:close`} label={s.btnCloseSession} onPress={() => update($, closing, () => worker.id)} />
            )}
            {canClose && toClose === worker.id && (
              <Button key={`${worker.id}:close-yes`} label={s.btnCloseYes} onPress={() => closeSession($, worker)} />
            )}
            {canClose && toClose === worker.id && (
              <Button key={`${worker.id}:close-no`} label={s.btnCloseNo} onPress={() => update($, closing, () => null)} />
            )}
            {reopen && (
              <Button key={`${worker.id}:copy`} label={s.btnCopyCmd} onPress={press => copyReopen($, worker, reopen, press.surface)} />
            )}
            {reopen && e.surface === 'terminal' && (
              <Button key={`${worker.id}:open`} label={s.btnOpenWindow} onPress={() => openReopen($, worker, reopen)} />
            )}
            {isCardHidden && (
              <Button key={`${worker.id}:unhide`} label={s.btnUnhide} onPress={() => setHidden($, worker, 'show')} />
            )}
            {!isForever && status.rank !== 0 && (
              <Button key={`${worker.id}:hide-forever`} label={s.btnHideForever} onPress={() => setHidden($, worker, 'forever')} />
            )}
            <Button key={`${worker.id}:more`} label={isOpen ? s.btnDetailsLess : s.btnDetails} onPress={() => toggle(worker.id)} />
          </Box>
        </Box>
      )
    }

    const groups = inGroups(isShowingHidden ? state.workers : visible, now)
    // The cards that wait for the person get the keys 1–9, in their order.
    const numbers = new Map(
      groups
        .flatMap(([, members]) => members)
        .filter(one => look(one, now).rank === 0)
        .slice(0, 9)
        .map((one, index) => [one.id, index + 1] as const),
    )

    return (
      <Box flexDirection="column" width={e.props.bodyColumns}>
        <Text bold>
          {totalsLine(inGroups(visible, now))}
          {collisionBand(gits.count)}
        </Text>
        <Text dimColor>{s.updatedAt(state.refreshedAt ? clock(state.staleSince ?? state.refreshedAt) : '—')}</Text>
        {(hiddenCount > 0 || isShowingHidden) && (
          <Box gap={1}>
            <Text dimColor>{s.hiddenCount(hiddenCount)}</Text>
            <Button
              key="show-hidden"
              label={isShowingHidden ? s.btnHideHidden : s.btnShowHidden}
              onPress={() => update($, showHidden, isOn => !isOn)}
            />
          </Box>
        )}
        {state.error && <Text color="error">{staleNote(state) || state.error}</Text>}
        {(state.progress ?? []).length > 0 && (
          <Box flexDirection="column" marginTop={1}>
            <Text bold>{s.runsHeading}</Text>
            {(state.progress ?? []).map(run => (
              <Box key={`progress:${run.id}`} flexDirection="column" marginBottom={1}>
                {progressRows(run, now, Math.max(20, e.props.bodyColumns || 40)).map(row =>
                  row.isHeader ? (
                    <Box justifyContent="space-between">
                      <Text color={row.color} bold>
                        {row.text}
                      </Text>
                      {row.right ? <Text dimColor>{row.right}</Text> : null}
                    </Box>
                  ) : (
                    <Text color={row.color || undefined}>{row.text}</Text>
                  ),
                )}
              </Box>
            ))}
          </Box>
        )}
        <Box flexDirection="column" marginTop={1}>
          {groups.map(([group, members]) => (
            <Box key={`group:${group}`} flexDirection="column">
              <Text bold>{groupHeading(group)}</Text>
              {members.map(card)}
            </Box>
          ))}
        </Box>
        {e.surface === 'terminal' && <Text dimColor>{s.hotkeysHint}</Text>}
        <Text dimColor>{s.clientPrefix(e.surface)}</Text>
      </Box>
    )
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const state = await read($, board)
    const hiddenAt = await read($, hiddenForever)
    const now = state.refreshedAt || (await $.clock.now())
    const workers = state.workers.filter(one => !isHidden(one, hiddenAt, now))
    if (!isDockSeen && e.surface !== 'terminal' && e.viewport?.isFullscreen === true) {
      isDockSeen = true
      void openBeside($, true).catch(() => undefined)
    }
    const stale = staleNote(state)
    const gits = await read($, gitBoard)
    const runs = progressBand(state.progress ?? [])
    if (e.props.hasSurvey || (workers.length === 0 && !stale && !runs)) {
      return next(e)
    }
    const { Box, Button, Text } = $.ui.resolve(e)
    const asking = workers.filter(one => look(one, now).rank === 0).length
    const isLoud = asking > 0 || Boolean(stale) || gits.count > 0

    return (
      <Box gap={1}>
        <Text color={isLoud ? 'warning' : undefined} dimColor={!isLoud}>
          Fleet: {totalsLine(inGroups(workers, now))}
          {subagentBand(workers)}
          {runs}
          {collisionBand(gits.count)}
          {stale ? ` · ${short(stale, 80)}` : ''}
        </Text>
        <Button key="open" label={S().btnPanel} onPress={() => $.ui.open({ id: PANE, title: TITLE })} />
      </Box>
    )
  })
}
