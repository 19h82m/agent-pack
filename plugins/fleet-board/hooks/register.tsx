import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'
import { GROUP_MARK, grouped, parseColors, projectColor, subagentCounts, totals } from './layout'
import type { Group } from './layout'
import { STRINGS, resolveLang } from './strings'
import type { Lang } from './strings'

import type {
  Board,
  Category,
  Failure,
  GitBoard,
  GitState,
  Kind,
  Pr,
  ProgressRun,
  ProgressTask,
  Request,
  Subagent,
  Worker,
  WorkerStatus,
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
// The git scan (each card's branch line and the collisions between worktrees) runs this often, never on every poll;
// a pull request's state is looked up again after PR_MS. Each git call may take GIT_TIMEOUT_MS, `gh` GH_TIMEOUT_MS.
const GIT_MS = 90_000
const PR_MS = 180_000
const GIT_TIMEOUT_MS = 5000
const GH_TIMEOUT_MS = 10_000
// A card shows this many collision lines and counts the rest.
const COLLISIONS_SHOWN = 3
// A working session with no activity for this long is shown as stuck.
const STUCK_MS = 15 * 60_000
// A state file without a live session, or a finished run, stays this long.
const KEEP_MS = 30 * 60_000
// A session's subagent records: the last this many, and a finished one for this long.
const SUBAGENTS = 20
const SUBAGENT_KEEP_MS = 3 * 60 * 60_000
// A subagent's current step is written at most this often per subagent; a later one waits for the next write or poll.
const SUBAGENT_STEP_MS = 2500
// A subagent record keeps its last this many tool calls, for the steps of an opened card.
const SUBAGENT_STEPS = 5
// An idle session with no activity for this long is shown as inactive, with a way to close it.
const IDLE_OLD_MS = 2 * 60 * 60_000
// How a session tells the person that its subagent finished or wants a decision (userConfig `subagentNotify`, or
// FLEET_SUBAGENT_NOTIFY in its environment, which wins).
const NOTIFY_MODES = ['off', 'toast', 'push'] as const
type NotifyMode = (typeof NOTIFY_MODES)[number]
// As scripts/fleet_state.py writes them: the last steps kept, and the length of one.
const STEPS = 8
// /ap-parallel and /ap-one-by-one runs (scripts/run_progress.py): a finished one shrinks to one line after
// PROGRESS_FULL_MS and leaves after PROGRESS_KEEP_MS; an unfinished one whose file has not changed for PROGRESS_STALE_MS
// (its session ended without `finish`) leaves too. At most PROGRESS_LINES line rows per run.
const PROGRESS_KINDS = ['parallel', 'parallel-queue', 'one-by-one'] as const
const PROGRESS_FULL_MS = 30 * 60_000
const PROGRESS_KEEP_MS = 4 * 60 * 60_000
const PROGRESS_STALE_MS = 24 * 60 * 60_000
const PROGRESS_QUIET_MS = 60 * 60_000
const PROGRESS_LINES = 8
const TEXT = 300

const EMPTY: Board = { workers: [], progress: [], refreshedAt: 0, error: null, staleSince: null }

// Change the tag when Board's fields change: it declines what an earlier version stored.
const board = atom({ plugin: 'fleet-board', key: 'board' } as const, EMPTY, { shape: 'board-8' })
const expanded = atom({ plugin: 'fleet-board', key: 'expanded' } as const, [])
const categories = atom({ plugin: 'fleet-board', key: 'categories' } as const, {})
const sent = atom({ plugin: 'fleet-board', key: 'sent' } as const, {})
const logs = atom({ plugin: 'fleet-board', key: 'logs' } as const, {})
const hidden = atom({ plugin: 'fleet-board', key: 'hidden' } as const, {})
const hiddenForever = atom({ plugin: 'fleet-board', key: 'hiddenForever' } as const, {})
const showHidden = atom({ plugin: 'fleet-board', key: 'showHidden' } as const, false)
// The person closed the panel in this session: it is not opened again by itself.
const closedByPerson = atom({ plugin: 'fleet-board', key: 'closedByPerson' } as const, false)
const EMPTY_GIT: GitBoard = { byWorker: {}, count: 0, scannedAt: 0 }
const gitBoard = atom({ plugin: 'fleet-board', key: 'git' } as const, EMPTY_GIT, { shape: 'git-1' })
const selected = atom({ plugin: 'fleet-board', key: 'selected' } as const, null)
const confirming = atom({ plugin: 'fleet-board', key: 'confirming' } as const, null)
const closing = atom({ plugin: 'fleet-board', key: 'closing' } as const, null)

let lang: Lang = 'en'
const S = () => STRINGS[lang]

const AGENT: Record<string, string> = { claude: 'Claude', codex: 'Codex', antigravity: 'Antigravity', agy: 'Antigravity' }
// The person's project colours (userConfig `projectColors`, FLEET_PROJECT_COLORS wins per project), set at start.
let projectColors: Record<string, string> = {}

const CATEGORY_NEXT: Record<Category, Category> = { task: 'rule', rule: 'decision', decision: 'task' }

type Raw = Record<string, unknown>

const text = (value: unknown): string => (typeof value === 'string' ? value : '')
const time = (value: unknown): number | null => {
  if (typeof value === 'number') return value
  const parsed = Date.parse(text(value))

  return Number.isNaN(parsed) ? null : parsed
}
const base = (path: string) => path.replace(/\/+$/, '').split('/').pop() ?? path

// Values that look like secrets, masked before a step reaches a state file: the same list as SECRETS in
// scripts/fleet_state.py. Best effort.
const SECRETS: [RegExp, string][] = [
  [/(Authorization:\s*(?:Bearer|Basic|Token)\s+)[^\s"']+/gi, '$1***'],
  [/\b(Bearer\s+)(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{8,}/g, '$1***'],
  [/\b(Basic\s+)(?=[A-Za-z0-9+/]*[0-9+/])[A-Za-z0-9+/]{8,}={0,2}/g, '$1***'],
  [/(\b[A-Za-z][A-Za-z0-9+.-]*:\/\/[^\s/:@]+:)[^\s/@]+@/g, '$1***@'],
  [/(\bcurl\b[^|;&\n]*?\s(?:-u|--user)(?:\s+|=)['"]?[^\s:'"]+:)[^\s'"]+/g, '$1***'],
  [/(\b(?:mysql|mysqldump|mysqladmin|mariadb)\b[^|;&\n]*?\s-p)(?=\S)\S+/g, '$1***'],
  [/(--?(?:password|passwd|token|secret|api[-_]?key)(?:=|\s+))("[^"]*"|'[^']*'|\S+)/gi, '$1***'],
  [
    /(\b[\w.-]*(?:password|passwd|token(?![a-z])|secret|api[-_]?key|access[-_]?key)[\w.-]*\s*=\s*)("[^"]*"|'[^']*'|[^\s"'&,;]+)/gi,
    '$1***',
  ],
  [/("[\w.-]*(?:password|passwd|token(?![a-z])|secret|api[-_]?key|access[-_]?key)[\w.-]*"\s*:\s*)("[^"]*"|[^\s,}]+)/gi, '$1"***"'],
  [
    /\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{20,}|xox[abposr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})/g,
    '***',
  ],
  [/=(?![/.~])(?=[A-Za-z0-9+/_-]*\d)[A-Za-z0-9+/_-]{32,}={0,2}/g, '=***'],
]
const oneLine = (value: string) => value.split(/\s+/).filter(Boolean).join(' ')
const short = (value: string, limit = TEXT) => (value.length <= limit ? value : `${value.slice(0, limit - 1)}…`)
// Text for a state file: one line, secrets masked, then cut to the limit.
const safe = (value: string, limit = TEXT) =>
  short(SECRETS.reduce((one, [pattern, mask]) => one.replace(pattern, mask), oneLine(value)), limit)

// One line that says what a tool call does, as action() in fleet_state.py writes it.
const STEP_KEYS = ['command', 'file_path', 'notebook_path', 'url', 'pattern', 'query', 'prompt', 'description']
const action = (tool: string, data: Raw) => {
  for (const key of STEP_KEYS) {
    const value = data[key]
    if (value) return safe(`${tool}: ${typeof value === 'string' ? value : JSON.stringify(value)}`)
  }

  return safe(Object.keys(data).length > 0 ? `${tool} ${JSON.stringify(data)}` : tool)
}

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

// Claude Code's record of a live session, ~/.claude/sessions/PID.json (Claude Code 2.1.221 and later; not a
// documented format). Seen on 2.1.330 and 2.1.333: pid, sessionId, cwd, startedAt, procStart (field 22 of
// /proc/PID/stat), version, kind, entrypoint, name, status (busy, idle, waiting), waitingFor (while waiting:
// "permission prompt", "input needed", "dialog open"), updatedAt, statusUpdatedAt. A file of another shape is left out.
const isRecord = (raw: unknown): raw is Raw => {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return false
  const row = raw as Raw
  const pid = row.pid

  return (
    typeof pid === 'number' &&
    Number.isInteger(pid) &&
    pid > 0 &&
    typeof row.sessionId === 'string' &&
    row.sessionId !== '' &&
    ['undefined', 'string'].includes(typeof row.status) &&
    ['undefined', 'string'].includes(typeof row.cwd) &&
    ['undefined', 'string'].includes(typeof row.waitingFor)
  )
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

// What a record's `waitingFor` asks of the person: a permission prompt is an approval; anything else is input the
// session itself shows (a question, a dialog).
const recordWait = (waitingFor: string): { reason: string; request: Request } =>
  /permission/i.test(waitingFor)
    ? { reason: 'approval', request: { id: null, kind: 'approval', action: '', why: '', questions: [] } }
    : {
        reason: /dialog/i.test(waitingFor) ? 'dialog' : 'input',
        request: { id: null, kind: 'input', action: waitingFor || S().inputFallback, why: '', questions: [] },
      }

const toRequest = (raw: unknown): Request | null => {
  if (!raw || typeof raw !== 'object') return null
  const row = raw as Raw
  const kind = text(row.kind)
  const questions = Array.isArray(row.questions)
    ? (row.questions as Raw[]).map(one => ({
        question: text(one.question),
        options: Array.isArray(one.options) ? one.options.map(text) : [],
      }))
    : []

  return {
    id: text(row.id) || null,
    kind: kind === 'question' || kind === 'plan' ? kind : 'approval',
    action: text(row.action),
    why: text(row.why),
    questions,
  }
}

// One Claude Code session from `claude agents --json`, with the hook's state when the session has the plugin.
// `bootAt` is the machine's last boot (ms), or null where it is unknown.
const toFailure = (raw: unknown): Failure | null => {
  if (!raw || typeof raw !== 'object') return null
  const row = raw as Raw
  const kind = text(row.kind)

  return {
    kind: kind === 'auth' || kind === 'limit' ? kind : 'api',
    error: text(row.error),
    until: text(row.until),
    text: text(row.text),
  }
}

const pidOf = (value: unknown) => (typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : null)

// A session's subagents as its mod records them; a finished one leaves after SUBAGENT_KEEP_MS.
const toSubagents = (raw: unknown, now: number): Subagent[] =>
  (Array.isArray(raw) ? (raw as Raw[]) : [])
    .filter(one => one && typeof one === 'object' && typeof one.startedAt === 'number')
    .map(one => ({
      id: text(one.id),
      description: text(one.description) || text(one.type),
      type: text(one.type),
      startedAt: one.startedAt as number,
      doneAt: typeof one.doneAt === 'number' ? one.doneAt : null,
      status: text(one.status),
      needsDecision: one.needsDecision === true,
      lastStep: text(one.lastStep),
      lastStepAt: typeof one.lastStepAt === 'number' ? one.lastStepAt : null,
      model: text(one.model),
      background: one.background === true,
      steps: Array.isArray(one.steps) ? (one.steps as unknown[]).map(text).filter(Boolean).slice(-SUBAGENT_STEPS) : [],
      stepCount: typeof one.stepCount === 'number' && one.stepCount > 0 ? Math.floor(one.stepCount) : 0,
    }))
    .filter(one => one.doneAt === null || now - one.doneAt < SUBAGENT_KEEP_MS)

const fromSession = (
  agent: Raw,
  state: Raw | undefined,
  self: string,
  bootAt: number | null = null,
  subagents: Subagent[] = [],
  record?: Raw,
): Worker => {
  const id = text(agent.sessionId)
  const kind: Kind = agent.kind === 'background' ? 'background' : 'interactive'
  const startedAt = time(agent.startedAt) ?? time(state?.started_at)
  // Claude Code's own record is newer than a `claude agents` list kept between its calls.
  const recorded = text(record?.status)
  const listed = text(agent.status) || text(agent.state)
  // A background session's job state (blocked, done, failed) is not the record's busy / idle: the record wins there
  // only over a list that says busy or idle too.
  const isRecordNewer = (recorded === 'busy' || recorded === 'idle') && (kind !== 'background' || ['busy', 'idle'].includes(listed))
  const live = isRecordNewer ? recorded : listed
  let request = toRequest(state?.request)
  const heldUntil = ((state?.request ?? {}) as Raw).held_until
  const hookStatus = text(state?.status)
  const failure = hookStatus === 'error' ? toFailure(state?.failure) : null
  let status: WorkerStatus = live === 'busy' || live === 'working' || live === 'running' ? 'running' : 'idle'
  let waitingFor: Worker['waitingFor'] = null
  let reason = ''
  let since = time(state?.waiting_since)
  // A background session's process does not survive a reboot, but its job record keeps it in `claude agents`
  // with its last state (often "blocked"), so one that started before the boot is lost, not waiting.
  if (kind === 'background' && bootAt !== null && startedAt !== null && startedAt < bootAt) {
    status = 'lost'
  } else if (hookStatus === 'waiting' && request) {
    status = 'waiting'
    waitingFor = 'user'
    reason = request.kind
  } else if (recorded === 'waiting') {
    // Claude Code says the session waits for the person, and the hook has no request of it (no plugin there, or a
    // dialog no hook sees): the reason comes from the record.
    const wait = recordWait(text(record?.waitingFor))
    status = 'waiting'
    waitingFor = 'user'
    reason = wait.reason
    request = wait.request
    since = time(record?.statusUpdatedAt) ?? since
  } else if (failure) {
    // The turn ended on an API error (StopFailure); the session waits for a new prompt.
    status = 'failed'
  } else if (live === 'blocked') {
    status = 'waiting'
    waitingFor = 'user'
    reason = 'blocked'
  } else if (['done', 'completed', 'finished'].includes(live)) {
    status = 'done'
  } else if (['failed', 'error'].includes(live)) {
    status = 'failed'
  } else if (['stopped', 'killed'].includes(live)) {
    status = 'stopped'
  }

  return {
    id,
    ref: text(agent.id) || id.slice(0, 8),
    name: text(agent.name) || id.slice(0, 8),
    kind,
    agent: 'claude',
    project: text(state?.project) || base(text(agent.cwd)),
    cwd: text(agent.cwd),
    isSelf: id === self,
    status,
    waitingFor,
    reason,
    startedAt,
    lastActivityAt: time(state?.last_activity_at),
    waitingSince: status === 'waiting' ? since : null,
    lastStep: text(state?.last_step),
    steps: Array.isArray(state?.steps) ? (state.steps as unknown[]).map(text) : [],
    request:
      status === 'waiting'
        ? (request ?? { id: null, kind: 'blocked', action: '', why: '', questions: [] })
        : null,
    hasHooks: state !== undefined,
    panelMode: state?.panel_mode === true,
    // fleet_state.py's settle() records the request whose wait ended without a decision.
    panelTimedOut: Boolean(request?.id) && text(state?.panel_timeout) === request?.id,
    // Set by the hook only on a request it waits on (fleet_state.py record()): when its wait ends.
    heldUntil: typeof heldUntil === 'number' ? heldUntil : null,
    failure: status === 'failed' ? failure : null,
    subagents,
    pid: pidOf(record?.pid) ?? pidOf(agent.pid),
    procStart: text(record?.procStart),
  }
}

// A session the hook knows but `claude agents` does not list: a headless `claude -p` run, recently active.
const fromState = (state: Raw, now: number, self: string, subagents: Subagent[] = []): Worker | null => {
  const last = time(state.last_activity_at)
  if (last === null || now - last > KEEP_MS) return null
  const worker = fromSession(
    { sessionId: state.session_id, cwd: state.cwd, status: state.status === 'working' ? 'busy' : 'idle' },
    state,
    self,
    null,
    subagents,
  )

  return { ...worker, kind: 'headless' }
}

// A cross-check run, as cross_check.py copies it to ~/.claude-fleet/runs/.
const fromRun = (run: Raw, now: number, processAlive = true): Worker | null => {
  const raw = text(run.status)
  const updated = time(run.updated)
  const isLive = (raw === 'starting' || raw === 'running') && processAlive
  if (!isLive && (updated === null || now - updated > KEEP_MS)) return null
  const waiting = (run.waiting ?? {}) as Record<string, string>
  const limited = Object.entries(waiting)
  let status: WorkerStatus = raw === 'done' ? 'done' : raw === 'failed' ? 'failed' : isLive ? 'running' : 'stopped'
  if (isLive && limited.length > 0) status = 'waiting'
  const agents = Array.isArray(run.agents) ? run.agents.map(text) : []
  const round = typeof run.current_round === 'number' ? S().round(run.current_round, String(run.rounds ?? '?')) : ''
  const pid = typeof run.pid === 'number' && Number.isInteger(run.pid) && run.pid > 0 ? run.pid : null
  const procStart =
    typeof run.pid_started === 'number' && Number.isInteger(run.pid_started)
      ? String(run.pid_started)
      : text(run.pid_started)

  return {
    id: `run:${text(run.project)}:${text(run.run)}`,
    ref: '',
    name: text(run.run),
    kind: 'run',
    agent: agents.map(one => AGENT[one] ?? one).join(' + '),
    project: text(run.project),
    cwd: text(run.folder),
    isSelf: false,
    status,
    waitingFor: status === 'waiting' ? 'process' : null,
    reason: limited.map(([agent, until]) => S().usageLimitUntil(AGENT[agent] ?? agent, until)).join(', '),
    startedAt: time(run.created),
    lastActivityAt: updated,
    waitingSince: null,
    lastStep: [text(run.task), round, text(run.error)].filter(Boolean).join(' · '),
    steps: [],
    request: null,
    hasHooks: false,
    panelMode: false,
    panelTimedOut: false,
    heldUntil: null,
    failure: null,
    subagents: [],
    pid,
    procStart,
  }
}

// An /ap-parallel or /ap-one-by-one run, as scripts/run_progress.py writes it to ~/.claude-fleet/runs/: told from a
// cross-check run by its `kind`. Any field may be missing or of another type; such a field is left empty.
const fromProgress = (raw: Raw, now: number): ProgressRun | null => {
  const kind = PROGRESS_KINDS.find(one => one === raw.kind)
  if (!kind) return null
  const status = text(raw.status) || 'running'
  const updatedAt = time(raw.updated)
  const finishedAt = time(raw.finished)
  const isOver = status === 'done' || status === 'stopped'
  if (isOver && now - (finishedAt ?? updatedAt ?? 0) > PROGRESS_KEEP_MS) return null
  if (!isOver && (updatedAt === null || now - updatedAt > PROGRESS_STALE_MS)) return null
  const list = (value: unknown) => (Array.isArray(value) ? value.filter(isObject) : [])
  const tasks: ProgressTask[] = list(raw.tasks)
    .filter(one => text(one.id))
    .map(one => ({
      id: safe(text(one.id), 40),
      line: safe(text(one.line), 40),
      title: safe(text(one.title), 120),
      status: text(one.status) || 'queued',
      since: time(one.since),
    }))
  const total = typeof raw.total === 'number' && Number.isFinite(raw.total) ? Math.max(0, Math.floor(raw.total)) : 0

  return {
    id: text(raw.run) || `${text(raw.project)}-${kind}-${text(raw.created)}`,
    kind,
    project: safe(text(raw.project), 40),
    session: text(raw.session),
    title: safe(text(raw.title), 240),
    status,
    total: Math.max(total, tasks.length),
    current: safe(text(raw.current), 40),
    createdAt: time(raw.created),
    updatedAt,
    finishedAt,
    tasks,
    lines: list(raw.lines)
      .filter(one => text(one.name))
      .map(one => ({ name: safe(text(one.name), 40), title: safe(text(one.title), 60) })),
    reviews: list(raw.reviews)
      .filter(one => text(one.task))
      .map(one => ({
        task: text(one.task),
        status: text(one.status),
        findings: typeof one.findings === 'number' && one.findings > 0 ? one.findings : 0,
      })),
  }
}

const isObject = (value: unknown): value is Raw => Boolean(value) && typeof value === 'object' && !Array.isArray(value)

// What each task status counts as: 📋 all, ✅ done, 🔄 running, ⏳ queued (with the tasks not reported yet), ✋ waits
// for the person's decision, ⏸️ held for the person's cross-check, ❌ failed; /ap-one-by-one also has later (⏳),
// skipped (⏭️) and closed (☑️).
const PROGRESS_GROUPS = {
  done: ['done'],
  running: ['running', 'fixup'],
  queued: ['queued'],
  asking: ['needs_decision', 'blocked', 'external'],
  held: ['held'],
  failed: ['failed'],
  later: ['later'],
  skipped: ['skipped'],
  closed: ['closed'],
} as const
type ProgressGroup = keyof typeof PROGRESS_GROUPS

const progressCounts = (run: ProgressRun) => {
  const counts = Object.fromEntries(Object.keys(PROGRESS_GROUPS).map(key => [key, 0])) as Record<ProgressGroup, number>
  for (const task of run.tasks) {
    const group = (Object.keys(PROGRESS_GROUPS) as ProgressGroup[]).find(key =>
      (PROGRESS_GROUPS[key] as readonly string[]).includes(task.status),
    )
    if (group) counts[group] += 1
  }
  counts.queued += Math.max(0, run.total - run.tasks.length)

  return counts
}

const progressLabel = (kind: ProgressRun['kind']): string =>
  kind === 'parallel-queue' ? S().parallelQueueMode : kind === 'parallel' ? 'ap-parallel' : 'ap-one-by-one'
const isProgressOver = (run: ProgressRun) => run.status === 'done' || run.status === 'stopped'

// isWhole: a row that is never cut (a title), so the client wraps it.
type ProgressRow = { text: string; color: string; right?: string; isHeader?: boolean; isWhole?: boolean }

// Whether anything works on a run now, told apart at a glance: its mark (the header's), a label and a colour.
const progressState = (run: ProgressRun, counts: Record<ProgressGroup, number>, now: number) => {
  const s = S()
  if (run.status === 'stopped') return { mark: '■', label: s.runStopped, color: 'inactive' }
  if (isProgressOver(run)) return { mark: '✓', label: s.runDone, color: 'success' }
  if (run.kind === 'one-by-one' && run.current) return { mark: '▶', label: s.runOneByOneNow(run.current, run.total), color: 'suggestion' }
  if (counts.running > 0) {
    return { mark: '▶', label: s.runTasksNow(counts.running), color: 'suggestion' }
  }
  if (counts.asking > 0) return { mark: '✋', label: s.runWaitingYou(counts.asking), color: 'warning' }
  if (run.updatedAt !== null && now - run.updatedAt > PROGRESS_QUIET_MS) {
    return { mark: '⏸', label: s.runQuiet(span(now - run.updatedAt)), color: 'inactive' }
  }

  return { mark: '⏳', label: s.runBetweenTasks, color: 'subtle' }
}

// The rows of one run in the Runs block, each cut to `width`: a header (the right part: since when), the counts,
// the reviews, one row per line; a finished run is one row after PROGRESS_FULL_MS.
const progressRows = (run: ProgressRun, now: number, width: number): ProgressRow[] => {
  const s = S()
  const counts = progressCounts(run)
  const isOver = isProgressOver(run)
  const state = progressState(run, counts, now)
  const { color } = state
  const name = [`${state.mark} ${progressLabel(run.kind)}`, run.project].filter(Boolean).join(' · ')
  const isOneByOne = run.kind === 'one-by-one'
  const decided = counts.done + counts.later + counts.skipped + counts.closed
  const tally = isOneByOne ? `${decided}/${run.total}` : `${counts.done}/${run.total}`
  const ended = run.finishedAt ?? run.updatedAt
  if (isOver && ended !== null && now - ended > PROGRESS_FULL_MS) {
    const right = `${run.status === 'stopped' ? s.runStopped : s.runDone} ${started(ended, now)}`

    return [
      { text: `${name} · ${tally}`, color, right, isHeader: true, isWhole: true },
      ...(run.title ? [{ text: `  ${run.title}`, color: '', isWhole: true }] : []),
    ]
  }
  let right = run.createdAt === null ? '' : s.since(started(run.createdAt, now))
  if (isOver && ended !== null) right = `${run.status === 'stopped' ? s.runStopped : s.runDone} ${started(ended, now)}`
  const rows: ProgressRow[] = [{ text: name, color, right, isHeader: true, isWhole: true }]
  const row = (line: string, tone = '') => rows.push({ text: short(`  ${line}`, width), color: tone })
  if (run.title) rows.push({ text: `  ${run.title}`, color: '', isWhole: true })
  if (!isOver) rows.push({ text: `  ${state.label}`, color, isWhole: true })

  if (isOneByOne) {
    const current = run.tasks.find(one => one.id === run.current)
    const turn = run.current && !isOver ? `  🔄 ${run.current}/${run.total}${current?.title ? ` «${current.title}»` : ''}` : ''
    row(`📋 ${run.total}${turn}`)
    const parts = [
      s.oneByOneDone(counts.done),
      s.oneByOneLater(counts.later),
      s.oneByOneSkipped(counts.skipped),
      s.oneByOneClosed(counts.closed),
      counts.failed > 0 ? s.oneByOneFailed(counts.failed) : '',
    ]
    row(parts.filter(Boolean).join(' · '))

    return rows
  }

  row(
    [
      `📋 ${run.total}`,
      `✅ ${counts.done}`,
      `🔄 ${counts.running}`,
      `⏳ ${counts.queued}`,
      `✋ ${counts.asking}`,
      `⏸️ ${counts.held}`,
      `❌ ${counts.failed}`,
    ].join('  '),
  )
  if (run.reviews.length > 0) {
    const running = run.reviews.filter(one => one.status === 'running').length
    const done = run.reviews.filter(one => one.status === 'done')
    const found = done.filter(one => one.findings > 0).length
    row(s.reviewsSummary(running, done.length, found), found > 0 ? 'warning' : '')
  }
  const names = [...new Set([...run.lines.map(one => one.name), ...run.tasks.map(one => one.line).filter(Boolean)])]
  for (const lineName of names.slice(0, PROGRESS_LINES)) {
    const title = run.lines.find(one => one.name === lineName)?.title ?? ''
    const tasks = run.tasks.filter(one => one.line === lineName)
    const finished = tasks.filter(one => ['done', 'held', 'skipped', 'closed'].includes(one.status)).length
    const active = tasks.find(one => one.status === 'running' || one.status === 'fixup')
    const asking = tasks.find(one => (PROGRESS_GROUPS.asking as readonly string[]).includes(one.status))
    const failed = tasks.find(one => one.status === 'failed')
    let state = '⏳'
    if (active) state = `🔄 ${active.id}${active.since === null ? '' : `  ${span(now - active.since)}`}`
    else if (asking) state = `✋ ${asking.id}`
    else if (failed) state = `❌ ${failed.id}`
    else if (tasks.length > 0 && finished === tasks.length) state = s.lineDone
    row(`▸ ${[lineName, title].filter(Boolean).join(' ')}  ${finished}/${tasks.length}  ${state}`, failed && !active ? 'error' : '')
  }
  if (names.length > PROGRESS_LINES) row(s.moreLines(names.length - PROGRESS_LINES), 'subtle')

  return rows
}

// The band's part for the runs still going: ` · parallel 17/31 🔄3 ✋2 · one-by-one 5/12`; empty without one.
const progressBand = (runs: ProgressRun[]) => {
  const active = runs.filter(one => !isProgressOver(one))
  const parts = active.slice(0, 2).map(run => {
    const counts = progressCounts(run)
    if (run.kind === 'one-by-one') return `one-by-one ${run.current || counts.done + counts.later + counts.skipped + counts.closed}/${run.total}`
    const extra = [counts.running > 0 ? `🔄${counts.running}` : '', counts.asking > 0 ? `✋${counts.asking}` : ''].filter(Boolean)

    return [`parallel ${counts.done}/${run.total}`, ...extra].join(' ')
  })
  if (active.length > 2) parts.push(`+${active.length - 2}`)

  return parts.length > 0 ? ` · ${parts.join(' · ')}` : ''
}

// The Runs block as text lines (for /fleet text): a heading, then each run's rows, a blank line between runs.
const progressText = (runs: ProgressRun[], now: number, width = 100) => {
  if (runs.length === 0) return []
  const lines = [S().runsHeading]
  runs.forEach((run, index) => {
    if (index > 0) lines.push('')
    for (const row of progressRows(run, now, width)) lines.push(row.right ? `${row.text}  ${row.right}` : row.text)
  })

  return lines
}

// rank: 0 waits for the person (not this session), the rest as before for the band's counts; group: where the card
// is listed (stuck and failed sessions with the waiting ones, where they are seen first).
type Look = { label: string; color: string; rank: number; isStuck: boolean; group: Group }

// How long an idle session (not this one) has had no activity, once that is IDLE_OLD_MS or more; null otherwise. A
// session without a hook record counts from its start.
const idleFor = (worker: Worker, now: number) => {
  const last = worker.lastActivityAt ?? worker.startedAt
  if (worker.status !== 'idle' || worker.isSelf || last === null || now - last < IDLE_OLD_MS) return null

  return now - last
}

const look = (worker: Worker, now: number): Look => {
  const s = S()
  const idle = worker.lastActivityAt === null ? 0 : now - worker.lastActivityAt
  if (worker.status === 'running' && worker.lastActivityAt !== null && idle > STUCK_MS) {
    return { label: s.stuck, color: 'error', rank: 1, isStuck: true, group: 'waiting' }
  }
  if (worker.status === 'failed' && worker.failure) {
    const { kind, until } = worker.failure
    const label = kind === 'limit' ? s.usageLimitLabel(until) : kind === 'auth' ? s.loggedOut : s.apiError

    return { label, color: kind === 'limit' ? 'warning' : 'error', rank: 1, isStuck: false, group: 'waiting' }
  }
  if (worker.status === 'waiting' && worker.waitingFor === 'user') {
    return {
      label: s.waitingForYou(s.waitReasons[worker.reason] ?? worker.reason),
      color: worker.reason === 'approval' ? 'permission' : 'warning',
      rank: worker.isSelf ? 3 : 0,
      isStuck: false,
      // This session asks in its own dialog, in front of the person: not counted as waiting, as in the band.
      group: worker.isSelf ? 'running' : 'waiting',
    }
  }
  const inactive = idleFor(worker, now)
  if (inactive !== null) {
    return { label: s.inactive(span(inactive)), color: 'inactive', rank: 5, isStuck: false, group: 'inactive' }
  }
  // A session idle for less than IDLE_OLD_MS stays with the running ones: it does not change group at every turn.
  const fixed: Record<WorkerStatus, Look> = {
    running: { label: s.status.running, color: 'suggestion', rank: 2, isStuck: false, group: 'running' },
    waiting: { label: s.status.waiting, color: 'subtle', rank: 4, isStuck: false, group: 'running' },
    idle: { label: s.status.idle, color: 'subtle', rank: 5, isStuck: false, group: 'running' },
    failed: { label: s.status.failed, color: 'error', rank: 1, isStuck: false, group: 'waiting' },
    done: { label: s.status.done, color: 'success', rank: 6, isStuck: false, group: 'finished' },
    stopped: { label: s.status.stopped, color: 'inactive', rank: 7, isStuck: false, group: 'finished' },
    // Nothing runs and nothing waits; the card only says how to clean up.
    lost: { label: s.status.lost, color: 'inactive', rank: 8, isStuck: false, group: 'finished' },
  }

  return fixed[worker.status]
}

// The cards in their groups (layout.ts): a card moves only when its group changes, never on activity alone.
const inGroups = (workers: Worker[], now: number) => grouped(workers, one => look(one, now).group)

// The hidden cards by session id: `temporary` (Hide) and `forever` (Hide forever). Every hidden card comes back while
// its session asks the person something; one hidden by Hide also when it is active after the hiding.
type HiddenSets = { temporary: Record<string, number>; forever: Record<string, number> }

const isHidden = (worker: Worker, all: HiddenSets, now: number) => {
  const isForever = all.forever[worker.id] !== undefined
  const at = all.temporary[worker.id]
  if ((!isForever && at === undefined) || look(worker, now).rank === 0) return false
  if (isForever) return true

  return worker.lastActivityAt === null || worker.lastActivityAt <= (at ?? 0)
}

async function readHiddenSets($: EngineInterface): Promise<HiddenSets> {
  return { temporary: await read($, hidden), forever: await read($, hiddenForever) }
}

// What a lost session's card says: its process ended with the reboot, and how to deal with what is left.
const lostLines = (ref: string) => [S().lostLine1, S().lostLine2(ref, jobsDir)]

// The shell line that opens a session's conversation in its own folder: `claude attach` for a background session,
// `claude --resume` for one that has ended. None for this session, a run, or an id or folder a shell could misread.
const quoted = (value: string) => `'${value.replaceAll("'", `'\\''`)}'`
const reopenArgs = (worker: Worker): string[] | null => {
  if (worker.isSelf || worker.kind === 'run' || !worker.cwd || /[\x00-\x1f]/.test(worker.cwd)) return null
  if (worker.kind === 'background') return /^[\w.-]+$/.test(worker.ref) ? ['claude', 'attach', worker.ref] : null
  // A session stopped on an API error still runs: there is nothing to resume.
  const isOver = ['done', 'stopped', 'failed', 'lost'].includes(worker.status) && !worker.failure

  return isOver && /^[\w-]+$/.test(worker.id) ? ['claude', '--resume', worker.id] : null
}
const reopenLine = (worker: Worker, args: string[]) => `cd ${quoted(worker.cwd)} && ${args.join(' ')}`

const clock = (ms: number) => new Date(ms).toTimeString().slice(0, 5)
// A start more than a day ago also gets its date.
const started = (ms: number, now: number) => {
  if (now - ms < 86_400_000) return clock(ms)
  const day = new Date(ms)

  return `${String(day.getDate()).padStart(2, '0')}.${String(day.getMonth() + 1).padStart(2, '0')} ${clock(ms)}`
}

const span = (ms: number) => {
  const s = S()
  const minutes = Math.max(0, Math.round(ms / 60_000))
  if (minutes < 60) return s.minutes(minutes)
  if (minutes < 48 * 60) return s.hoursMinutes(Math.floor(minutes / 60), minutes % 60)

  return s.days(Math.floor(minutes / 1440))
}

const summary = (workers: Worker[], now: number) => {
  const s = S()
  const looks = workers.map(one => look(one, now))
  const counts: [string, number][] = [
    [s.summaryWaiting, looks.filter(one => one.rank === 0).length],
    [s.summaryStuck, looks.filter(one => one.isStuck).length],
    [s.summaryFailed, workers.filter(one => one.status === 'failed').length],
    [s.summaryRunning, looks.filter(one => one.rank === 2).length],
    [s.summaryProcess, looks.filter(one => one.rank === 4).length],
    [s.summaryIdle, workers.filter(one => one.status === 'idle' && idleFor(one, now) === null).length],
    [s.summaryInactive, workers.filter(one => idleFor(one, now) !== null).length],
  ]
  const parts = counts.filter(([, n]) => n > 0).map(([label, n]) => `${n} ${label}`)

  return parts.length > 0 ? parts.join(' · ') : s.noSessions
}

// While refreshes fail, the board keeps the last good workers and says since when they are old, and why.
const staleNote = (state: Board) =>
  state.staleSince === null ? '' : S().staleSince(clock(state.staleSince), state.error ?? '')

// What a session stopped on an API error says beside its label.
const failureLine = (failure: Failure) => S().errorLine([failure.error, failure.text].filter(Boolean).join(' · '))

// What a card says of one subagent beside its line: type, model, background, how long it ran, when it ended and how
// many tool calls it made.
const subagentFacts = (one: Subagent, now: number) => {
  const s = S()
  const parts = [one.type === one.description ? '' : one.type, one.model, one.background ? s.backgroundTag : '']
  if (one.doneAt === null) {
    parts.push(...s.subagentRunning(clock(one.startedAt), span(now - one.startedAt)))
  } else {
    const verb = one.status === 'failed' ? s.subagentVerb.failed : one.status === 'stopped' ? s.subagentVerb.stopped : s.subagentVerb.done
    parts.push(...s.subagentFinished(span(one.doneAt - one.startedAt), verb, clock(one.doneAt), span(now - one.doneAt)))
  }
  if (one.stepCount > 0) parts.push(s.stepsCount(one.stepCount))

  return parts.filter(Boolean).join(' · ')
}

// A row of a session's subagents: depth 0 the count, 1 a subagent's line, 2 its facts and current step.
type SubagentRow = { text: string; color: string; depth: 0 | 1 | 2 }

// A session's subagents, all of them: a count line, then the running ones, those waiting for a decision and the
// finished ones, newest first. Each has its line (the description, never cut), its facts and, while it runs, its
// current step, cut to `width` less the facts' indent.
const subagentLines = (list: Subagent[], now: number, width = 100): SubagentRow[] => {
  if (list.length === 0) return []
  const s = S()
  const newest = (a: Subagent, b: Subagent) => (b.doneAt ?? b.startedAt) - (a.doneAt ?? a.startedAt)
  const running = list.filter(one => one.doneAt === null && !one.needsDecision).sort(newest)
  const asking = list.filter(one => one.needsDecision).sort(newest)
  const done = list.filter(one => one.doneAt !== null && !one.needsDecision).sort(newest)
  const rows: SubagentRow[] = []
  const add = (one: Subagent, line: string, color: string) => {
    rows.push({ text: line, color, depth: 1 }, { text: subagentFacts(one, now), color: '', depth: 2 })
    if (one.doneAt === null && one.lastStep) rows.push({ text: short(s.nowStep(one.lastStep), Math.max(10, width - 2)), color: '', depth: 2 })
  }
  for (const one of running) add(one, `● ${one.description}`, 'suggestion')
  for (const one of asking) add(one, s.subagentNeedsDecision(one.description), 'warning')
  for (const one of done) {
    const isBad = one.status === 'failed' || one.status === 'stopped'
    add(one, `${isBad ? '✗' : '✓'} ${one.description}`, isBad ? 'error' : 'success')
  }
  const live = list.filter(one => one.doneAt === null).length

  return [{ text: s.subagentsHeader(live, list.length - live), color: '', depth: 0 }, ...rows]
}

// The heading of a subagent's steps on an opened card: whose they are, and how many of all its calls they are.
const subagentStepsTitle = (one: Subagent) => S().subagentStepsHeader(one.description, one.steps.length, one.stepCount)

// The band's subagent count over the sessions it counts: running (●) and waiting for a decision (◐); empty without.
const subagentBand = (workers: Worker[]) => {
  const all = workers.flatMap(one => one.subagents)
  const running = all.filter(one => one.doneAt === null && !one.needsDecision).length
  const asking = all.filter(one => one.needsDecision).length
  const parts = [running > 0 ? `${running}●` : '', asking > 0 ? `${asking}◐` : ''].filter(Boolean)

  return parts.length > 0 ? ` · subagents ${parts.join(' ')}` : ''
}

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

// The panel's first line: `⏳1 ▶3 💤4 ✓2`, or that there are no sessions.
const totalsLine = (groups: [Group, Worker[]][]) => totals(groups) || S().noSessions

const groupHeading = (group: Group) => `${GROUP_MARK[group]} ${S().groupHeading[group]}`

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

// hidden.json: the cards hidden until their session is active again; hidden-forever.json: those hidden for good.
const HIDDEN_FILE = 'hidden.json'
const FOREVER_FILE = 'hidden-forever.json'

async function readHidden($: EngineInterface, dir: string, file = HIDDEN_FILE): Promise<Record<string, number>> {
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
    // Hidden cards are shared by the panel in every session; a session that is gone leaves the list.
    const stored = await readHidden($, dir)
    const ids = new Set(workers.map(one => one.id))
    const kept = Object.fromEntries(Object.entries(stored).filter(([id]) => ids.has(id)))
    if (Object.keys(kept).length !== Object.keys(stored).length) {
      await $.fs.write(`${dir}/hidden.json`, JSON.stringify(kept))
    }
    if (JSON.stringify(kept) !== JSON.stringify(await read($, hidden))) await update($, hidden, () => kept)
    // Hidden for good stays listed after its session is gone: the id is the session's own, never a new session's.
    const forever = await readHidden($, dir, FOREVER_FILE)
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

// The git scan: each card's branch line and the collisions between worktrees of one repository. It runs every GIT_MS
// beside the poll, after the board's own state, and writes its own atom, so a slow git or gh call never holds the
// board. Read-only commands only (`--no-optional-locks`: `git status` does not even refresh the index); each one
// time-boxed, and a repository whose command fails is left out of that scan.

// One rule of the collision config (FLEET_HOME/collisions.json, a JSON array): `repo` is the main worktree's folder
// name; `base` the ref a worktree's changes are counted from (default: the remote HEAD, such as origin/main);
// `decision_file` with `decision_pattern` (its group 1 is the entry's number) flags one new number added in two
// worktrees; `alembic_versions` flags two new Alembic revisions with one `down_revision`.
type CollisionRule = {
  repo: string
  base?: string
  decision_file?: string
  decision_pattern?: string
  alembic_versions?: string
}

type Repo = { top: string; common: string }

// A worktree in one scan: its git state, the paths it changed against the base, and what the rules found in them.
type Tree = {
  top: string
  label: string
  workers: string[]
  git: GitState
  files: Set<string>
  numbers: Set<string>
  downs: Set<string>
}

const repos = new Map<string, Repo>()
const bases = new Map<string, string | null>()
const githubRepos = new Map<string, boolean>()
const prs = new Map<string, { at: number; pr: Pr | null | undefined }>()
let hasGh = true
let scanning: Promise<void> | null = null

async function git($: EngineInterface, cwd: string, args: string[]): Promise<string | null> {
  try {
    const done = await $.process.run(['git', '--no-optional-locks', '-C', cwd, ...args], { timeoutMs: GIT_TIMEOUT_MS })

    return done.exitCode === 0 ? done.stdout : null
  } catch {
    return null
  }
}

// The worktree's top and the repository's common git folder, kept per folder; a folder outside git is asked again
// on the next scan.
async function repoOf($: EngineInterface, cwd: string): Promise<Repo | null> {
  const known = repos.get(cwd)
  if (known) return known
  const out = await git($, cwd, ['rev-parse', '--path-format=absolute', '--show-toplevel', '--git-common-dir'])
  const [top = '', common = ''] = (out ?? '').split('\n').map(one => one.trim())
  if (!top.startsWith('/') || !common.startsWith('/')) return null
  const repo = { top, common: common.replace(/\/+$/, '') }
  repos.set(cwd, repo)

  return repo
}

// The repository's name for the rules: the main worktree's folder (the common folder's parent for `.git`).
const repoName = (common: string) => base(common.endsWith('/.git') ? common.slice(0, -5) : common)

// `git status --porcelain=v2 --branch -z`: the branch, ahead and behind, and the changed paths (new ones apart).
const parseStatus = (out: string) => {
  const state: GitState = { branch: '', dirty: 0, ahead: null, behind: null }
  const paths: string[] = []
  const olds: string[] = []
  const added: string[] = []
  const records = out.split('\0')
  for (let i = 0; i < records.length; i++) {
    const row = records[i] ?? ''
    if (row.startsWith('# branch.head ')) state.branch = row.slice(14)
    else if (row.startsWith('# branch.ab ')) {
      const [, ahead, behind] = /^# branch\.ab \+(\d+) -(\d+)/.exec(row) ?? []
      state.ahead = Number(ahead ?? 0)
      state.behind = Number(behind ?? 0)
    } else if (/^[12u?] /.test(row)) {
      const fields = row.split(' ')
      const skip = { '1': 8, '2': 9, u: 10, '?': 1 }[row[0] as '1' | '2' | 'u' | '?']
      const path = fields.slice(skip).join(' ')
      paths.push(path)
      if (row[0] === '?' || (row[0] !== 'u' && fields[1]?.[0] === 'A')) added.push(path)
      // A rename's record is followed by its old path, which the rename changes too.
      if (row[0] === '2') {
        i += 1
        if (records[i]) olds.push(records[i] ?? '')
      }
    }
  }
  state.dirty = paths.length
  paths.push(...olds)

  return { state, paths, added }
}

// `git diff --name-status -z`: the changed paths and the added ones.
const parseNameStatus = (out: string) => {
  const records = out.split('\0').filter(Boolean)
  const paths: string[] = []
  const added: string[] = []
  for (let i = 0; i < records.length; ) {
    const code = records[i] ?? ''
    const isPair = code.startsWith('R') || code.startsWith('C')
    const path = records[i + (isPair ? 2 : 1)] ?? ''
    if (path) paths.push(path)
    // A rename or copy changes its old path too (a rename removes it).
    const old = isPair ? (records[i + 1] ?? '') : ''
    if (old) paths.push(old)
    if (code === 'A' && path) added.push(path)
    i += isPair ? 3 : 2
  }

  return { paths, added }
}

// A pull request's checks: a failure wins, then one still running, then success.
const ciOf = (rollup: unknown): Pr['ci'] => {
  const checks = Array.isArray(rollup) ? (rollup as Raw[]) : []
  if (checks.length === 0) return ''
  const value = (one: Raw) => (text(one.conclusion) || text(one.state)).toUpperCase()
  if (checks.some(one => ['FAILURE', 'ERROR', 'TIMED_OUT', 'CANCELLED', 'ACTION_REQUIRED', 'STARTUP_FAILURE'].includes(value(one)))) {
    return 'failure'
  }
  const isRunning = (one: Raw) =>
    (text(one.status) !== '' && text(one.status).toUpperCase() !== 'COMPLETED') || ['PENDING', 'EXPECTED'].includes(value(one))

  return checks.some(isRunning) ? 'pending' : 'success'
}

// The branch's pull request through `gh`, kept PR_MS per branch: null for none, undefined where it cannot be known
// (no gh, not logged in, no network). Only for a repository with a GitHub remote.
async function prOf($: EngineInterface, repo: Repo, branch: string, now: number): Promise<Pr | null | undefined> {
  if (!hasGh) return undefined
  let isGithub = githubRepos.get(repo.common)
  if (isGithub === undefined) {
    const remotes = await git($, repo.top, ['remote', '-v'])
    if (remotes === null) return undefined
    isGithub = /github\.com[:/]/.test(remotes)
    githubRepos.set(repo.common, isGithub)
  }
  if (!isGithub) return undefined
  const key = `${repo.common}\0${branch}`
  const kept = prs.get(key)
  if (kept && now >= kept.at && now - kept.at < PR_MS) return kept.pr
  let pr: Pr | null | undefined
  try {
    const done = await $.process.run(['gh', 'pr', 'view', branch, '--json', 'number,state,statusCheckRollup'], {
      cwd: repo.top,
      timeoutMs: GH_TIMEOUT_MS,
    })
    if (done.exitCode === 0) {
      const row = JSON.parse(done.stdout) as Raw
      pr = typeof row.number === 'number' ? { number: row.number, state: text(row.state), ci: ciOf(row.statusCheckRollup) } : undefined
    } else {
      pr = /no pull requests found/i.test(done.stderr) ? null : undefined
    }
  } catch (error) {
    // gh is not installed: never asked again in this session.
    if (/ENOENT|not found|cannot start|spawn/i.test(error instanceof Error ? error.message : String(error))) hasGh = false
    pr = undefined
  }
  prs.set(key, { at: now, pr })

  return pr
}

// The base a worktree's changes count from: the rule's `base`, else the remote HEAD (origin/main), kept per repository.
async function baseOf($: EngineInterface, repo: Repo, rule: CollisionRule | undefined) {
  if (rule?.base) return rule.base
  if (!bases.has(repo.common)) {
    const out = await git($, repo.top, ['symbolic-ref', '--short', 'refs/remotes/origin/HEAD'])
    bases.set(repo.common, out?.trim() || null)
  }

  return bases.get(repo.common) ?? null
}

async function readRules($: EngineInterface, dir: string): Promise<CollisionRule[]> {
  try {
    if (!(await $.fs.exists(`${dir}/collisions.json`))) return []
    const raw = JSON.parse(await $.fs.read(`${dir}/collisions.json`)) as unknown
    const list = Array.isArray(raw) ? raw : []

    return list.filter((one): one is CollisionRule => Boolean(one) && typeof one === 'object' && typeof (one as Raw).repo === 'string')
  } catch {
    return []
  }
}

const DOWN_REVISION = /^down_revision\b[^=\n]*=\s*['"]([^'"]+)['"]/m

// What a worktree changed against the base, for the collision checks: every path (committed since the merge base,
// uncommitted and new), the new numbers in the decision file and the down_revision of each new Alembic revision.
async function changesOf($: EngineInterface, tree: Tree, from: string | null, rule: CollisionRule | undefined, uncommitted: string[], untracked: string[]) {
  for (const path of uncommitted) tree.files.add(path)
  const mergeBase = from ? (await git($, tree.top, ['merge-base', from, 'HEAD']))?.trim() : undefined
  // The base is not here (never fetched, or a rule names a branch this clone lacks): only uncommitted paths count.
  if (from && !mergeBase) tree.git.noBase = true
  const added = new Set(untracked)
  if (mergeBase) {
    const out = await git($, tree.top, ['diff', '--no-ext-diff', '--name-status', '-z', mergeBase])
    if (out === null) throw new Error('git diff failed')
    const changed = parseNameStatus(out)
    for (const path of changed.paths) tree.files.add(path)
    for (const path of changed.added) added.add(path)
  }
  if (rule?.decision_file && rule.decision_pattern && tree.files.has(rule.decision_file)) {
    let pattern: RegExp | null = null
    try {
      pattern = new RegExp(rule.decision_pattern)
    } catch {
      pattern = null
    }
    let lines: string[] = []
    if (added.has(rule.decision_file)) {
      lines = (await $.fs.read(`${tree.top}/${rule.decision_file}`).catch(() => '')).split('\n')
    } else {
      const diff = await git($, tree.top, ['diff', '--no-color', '--no-ext-diff', '--no-textconv', '-U0', mergeBase || 'HEAD', '--', rule.decision_file])
      lines = (diff ?? '')
        .split('\n')
        .filter(line => line.startsWith('+') && !line.startsWith('+++'))
        .map(line => line.slice(1))
    }
    for (const line of lines) {
      const found = pattern?.exec(line)
      if (found) tree.numbers.add(found[1] ?? found[0])
    }
  }
  const versions = rule?.alembic_versions?.replace(/\/+$/, '')
  if (versions) {
    for (const path of added) {
      if (!path.startsWith(`${versions}/`) || !path.endsWith('.py')) continue
      const body = await $.fs.read(`${tree.top}/${path}`).catch(() => '')
      const down = DOWN_REVISION.exec(body)?.[1]
      if (down) tree.downs.add(down)
    }
  }
}

// The collision lines of each worktree of one repository: a path changed in both, one new decision number in both,
// two new Alembic revisions on one down_revision.
const collide = (trees: Tree[], rule: CollisionRule | undefined) => {
  const lines = new Map<string, string[]>(trees.map(one => [one.top, []]))
  let count = 0
  for (const [index, one] of trees.entries()) {
    for (const other of trees.slice(index + 1)) {
      // The rules' findings first: a shared path is often only a merge to do.
      const s = S()
      const found: string[] = [
        ...[...one.numbers].filter(n => other.numbers.has(n)).map(n => s.decisionNewNumber(rule?.decision_file ?? '', n)),
        ...[...one.downs].filter(rev => other.downs.has(rev)).map(rev => `Alembic down_revision ${rev}`),
        ...[...one.files].filter(path => other.files.has(path)).sort(),
      ]
      count += found.length
      for (const what of found) {
        lines.get(one.top)?.push(s.collisionLine(what, other.label))
        lines.get(other.top)?.push(s.collisionLine(what, one.label))
      }
    }
  }

  return { lines, count }
}

async function scanGit($: EngineInterface, now: number) {
  const dir = await home($)
  const rules = await readRules($, dir)
  const workers = (await read($, board)).workers.filter(
    one => one.kind !== 'run' && one.cwd && !['done', 'stopped', 'lost'].includes(one.status),
  )
  // Worktrees with a live session, by repository.
  const byRepo = new Map<string, { repo: Repo; trees: Map<string, Worker[]> }>()
  for (const worker of workers) {
    const repo = await repoOf($, worker.cwd)
    if (!repo) continue
    const group = byRepo.get(repo.common) ?? { repo, trees: new Map<string, Worker[]>() }
    group.trees.set(repo.top, [...(group.trees.get(repo.top) ?? []), worker])
    byRepo.set(repo.common, group)
  }
  const byWorker: GitBoard['byWorker'] = {}
  let count = 0
  for (const { repo, trees: listed } of byRepo.values()) {
    const rule = rules.find(one => one.repo === repoName(repo.common))
    const trees: Tree[] = []
    const changed = new Map<string, { paths: string[]; added: string[] }>()
    for (const [top, inTree] of listed) {
      const out = await git($, top, ['status', '--porcelain=v2', '--branch', '-z', '--untracked-files=all'])
      if (out === null) continue
      const status = parseStatus(out)
      const label = `${inTree.map(one => one.name).join(', ')} (${base(top)})`
      trees.push({ top, label, workers: inTree.map(one => one.id), git: status.state, files: new Set(), numbers: new Set(), downs: new Set() })
      changed.set(top, { paths: status.paths, added: status.added })
    }
    const branchBase = await baseOf($, repo, rule)
    const baseBranch = branchBase?.replace(/^[^/]+\//, '') ?? ''
    for (const tree of trees) {
      const { branch } = tree.git
      if (branch && branch !== '(detached)' && branch !== baseBranch) {
        const pr = await prOf($, { top: tree.top, common: repo.common }, branch, now)
        if (pr !== undefined) tree.git.pr = pr
      }
    }
    let lines = new Map<string, string[]>()
    // Collisions need two worktrees with a live session; a repository fails as a whole.
    if (trees.length > 1) {
      try {
        for (const tree of trees) {
          const found = changed.get(tree.top) ?? { paths: [], added: [] }
          await changesOf($, tree, branchBase, rule, found.paths, found.added)
        }
        const collided = collide(trees, rule)
        lines = collided.lines
        count += collided.count
      } catch {
        lines = new Map()
      }
    }
    for (const tree of trees) {
      for (const id of tree.workers) byWorker[id] = { git: tree.git, collisions: lines.get(tree.top) ?? [] }
    }
  }
  await update($, gitBoard, () => ({ byWorker, count, scannedAt: now }))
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
  scanning = scanGit($, now)
    .catch(async () => {
      // A scan that failed as a whole waits for its next turn like a good one.
      await update($, gitBoard, current => ({ ...current, scannedAt: now }))
    })
    .finally(() => {
      scanning = null
    })

  return scanning
}

// A card's git line: `⎇ branch · 2 uncommitted · ↑3 ↓0 · PR #687 ✓ CI`.
const gitLine = (state: GitState) => {
  const s = S()
  const parts = [`⎇ ${state.branch || '?'}`]
  if (state.dirty > 0) parts.push(s.uncommitted(state.dirty))
  parts.push(state.ahead === null ? s.noUpstream : state.ahead === 0 && state.behind === 0 ? s.inSync : `↑${state.ahead} ↓${state.behind ?? 0}`)
  if (state.noBase) parts.push(s.noBase)
  if (state.pr === null) parts.push(s.noPr)
  else if (state.pr) {
    const { number, state: prState, ci } = state.pr
    const what = prState === 'MERGED' ? s.prMerged : prState === 'CLOSED' ? s.prClosed : ''
    const checks = ci === 'success' ? ' ✓ CI' : ci === 'failure' ? ' ✗ CI' : ci === 'pending' ? ' … CI' : ''
    parts.push(`PR #${number}${what}${checks}`)
  }

  return parts.join(' · ')
}

const collisionRows = (lines: string[]) =>
  lines.length > COLLISIONS_SHOWN ? [...lines.slice(0, COLLISIONS_SHOWN), S().moreCollisions(lines.length - COLLISIONS_SHOWN)] : lines

const collisionBand = (count: number) => S().collisionBand(count)

type Decision = { kind: string; text?: string; category?: Category }

// What a claim holds in `sent` while its decision is being written; the decision's kind replaces it once written.
const WRITING = 'writing'

// The decisions this mod wrote, by request: a claim left at WRITING because the update after the write failed still
// counts as written for the views and for a second decision.
const written = new Map<string, string>()

// A request's claim in `sent` as the views show it: the written decision's kind, WRITING while it is written, or none.
const claimOf = (done: Record<string, string>, id: string | null | undefined) => {
  const claim = id ? done[id] : undefined

  return claim === WRITING && id ? (written.get(id) ?? WRITING) : claim
}

// The line a view shows for a claimed request: being written, or sent.
const sentText = (claim: string) => {
  const s = S()

  return claim === WRITING ? s.beingWritten : s.sentPrefix(s.sentLabel[claim] ?? claim)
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

// The warning a written decision carries when its history line is missing.
const historyNote = (isMissing: boolean) => (isMissing ? ` ${S().historyMissing}` : '')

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

// Hide (until active again), Hide forever, or Show again, which takes the card off both lists.
async function setHidden($: EngineInterface, worker: Worker, how: 'hide' | 'forever' | 'show') {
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
  const temporary = await change(HIDDEN_FILE, how === 'hide')
  if (temporary) await update($, hidden, () => temporary)
  const forever = await change(FOREVER_FILE, how === 'forever')
  if (forever) await update($, hiddenForever, () => forever)
  if (how === 'hide') $.ui.toast(S().toastHidden(worker.name))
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

// Why decide() wrote nothing: the session no longer shows the request, its hook's wait timed out, its hook never
// waited on it (not in panel mode when it was asked, no Fleet pane open, an invalid FLEET_WAIT_SECONDS), or a decision
// for the request is being written or was written.
type Refusal = 'changed' | 'timeout' | 'mode' | 'pending' | 'decided'

// Whether a hook still waits on the worker's request, as the board's last refresh saw it.
const isHeldNow = (worker: Worker, now: number) => !worker.panelTimedOut && worker.heldUntil !== null && worker.heldUntil > now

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

// What a slash command says when decide() wrote nothing.
const refusalText = (why: Refusal, worker: Worker) => {
  const id = worker.request?.id ?? ''
  if (why === 'mode') return `${worker.name} did not hand request ${id} to the panel: decide in the session. Nothing was written.`
  if (why === 'timeout') {
    return `The panel's wait for request ${id} timed out: ${worker.name} asks in its own dialog. Nothing was written.`
  }
  if (why === 'pending') return `A decision for request ${id} is being written; nothing new was written.`
  if (why === 'decided') return `A decision for request ${id} was already written; nothing new was written.`

  return `Request ${id} of ${worker.name} is no longer open. Nothing was written.`
}

// The toast for a button or key whose decision decide() did not write.
const refusalToast = (why: Refusal, worker: Worker) =>
  why === 'timeout'
    ? S().toastTimedOut(worker.name)
    : why === 'mode'
      ? S().toastNotHeld(worker.name)
      : why === 'pending'
        ? S().toastBeingWritten(worker.name)
        : S().toastRequestChanged

// The panel's control files, which the hook takes as the person's decision. Text that only names the folder (a
// commit message, a doc) is not a write; a file tool's path (`file_path`, `notebook_path` or `path`, with `.`, `..` and
// repeated slashes resolved), or a shell command that names a control file after a word that can write one, at any of
// its mentions, is. A best effort: a command that builds the path elsewhere, or reaches it by a relative path after
// `cd`, is not caught.
const CONTROL = /[.]claude-fleet\/+(?:[.]\/+)*(decisions|panel)(\/|\b)/
const WRITER = /(>|\b(tee|cp|mv|touch|ln|rm|dd|sed|python3?|node|perl|sh|bash)\b)/
const resolved = (path: string) =>
  path
    .split('/')
    .reduce<string[]>((parts, part) => (part === '..' ? parts.slice(0, -1) : part && part !== '.' ? [...parts, part] : parts), [])
    .join('/')
const writesControl = (input: unknown) => {
  const row = (input ?? {}) as Raw
  const path = text(row.file_path) || text(row.notebook_path) || text(row.path)
  if (path) return CONTROL.test(resolved(path))
  const command = text(row.command)
  // A writing word before any mention is a writing word before the last one.
  const last = [...command.matchAll(new RegExp(CONTROL.source, 'g'))].at(-1)

  return last !== undefined && WRITER.test(command.slice(0, last.index))
}

const shown = (message: string) => ({ text: message, isTextDisplayOnly: true as const })

// Decisions count only when a person typed them: Enter at the prompt here or
// through Remote Control. A model, a plugin or another session cannot send them.
const isPerson = (kind: string) => kind === 'composer' || kind === 'bridge'
const refused = (kind: string) =>
  shown(`Refused: fleet decisions are taken only from a person at the prompt (this came from "${kind}").`)

export const register: Register = (on, options) => {
  const configured = NOTIFY_MODES.find(mode => mode === options?.subagentNotify) ?? 'off'
  const configuredLang = options?.lang

  on('session.start', async ($, e, next) => {
    lang = resolveLang(await $.env.get('FLEET_LANG'), configuredLang)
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
    const hiddenAt = await readHiddenSets($)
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
    const hiddenAt = await readHiddenSets($)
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
      const isForever = hiddenAt.forever[worker.id] !== undefined
      // A collapsed card: its header, its running subagents and, while it asks the person, the request with its
      // buttons; an opened one (⋯) shows all the rest.
      const running = worker.subagents.filter(one => one.doneAt === null && !one.needsDecision)
      const canPanelOn = worker.hasHooks && !worker.panelMode && request !== null && !['plan', 'input'].includes(request.kind)
      const hasButtons = isOpen || canDecide || canPanelOn || isCardHidden || (reopen !== null && request?.kind === 'blocked')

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
                {isCardHidden ? <Text dimColor> · {isForever ? s.hiddenForeverTag : s.hiddenTag}</Text> : null}
              </Text>
            </Box>
            <Box gap={1}>
              <Text color={status.color}>{status.label}</Text>
              {when ? <Text dimColor>{when}</Text> : null}
              <Button key={`${worker.id}:more`} plain label={isOpen ? s.btnMoreCollapse : '⋯'} onPress={() => toggle(worker.id)} />
            </Box>
          </Box>
          {!isOpen &&
            running.map(one => (
              <Text dimColor>
                {short(`  ▸ ${[one.description, one.lastStep || s.subagentRunningWord, span(now - one.startedAt)].join(' · ')}`, rowWidth)}
              </Text>
            ))}
          {isOpen && <Text dimColor>{meta}</Text>}
          {isOpen && toClose === worker.id && canClose && (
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

          {hasButtons && (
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
            {isOpen && isControllable && status.isStuck && (
              <Button key={`${worker.id}:respawn`} label={s.btnRespawn} onPress={() => control($, worker, 'respawn')} />
            )}
            {isOpen && worker.hasHooks && (
              <Button
                key={`${worker.id}:panel-toggle`}
                label={worker.panelMode ? s.btnPanelModeOff : s.btnPanelModeOn}
                onPress={() => setPanelMode($, worker, !worker.panelMode)}
              />
            )}
            {isOpen && isControllable && (
              <Button key={`${worker.id}:log`} label={s.btnViewLog} onPress={() => showLog($, worker)} />
            )}
            {isOpen && isControllable && (
              <Button key={`${worker.id}:stop`} label={s.btnStopAgent} onPress={() => control($, worker, 'stop')} />
            )}
            {isOpen && canClose && toClose !== worker.id && (
              <Button key={`${worker.id}:close`} label={s.btnCloseSession} onPress={() => update($, closing, () => worker.id)} />
            )}
            {isOpen && canClose && toClose === worker.id && (
              <Button key={`${worker.id}:close-yes`} label={s.btnCloseYes} onPress={() => closeSession($, worker)} />
            )}
            {isOpen && canClose && toClose === worker.id && (
              <Button key={`${worker.id}:close-no`} label={s.btnCloseNo} onPress={() => update($, closing, () => null)} />
            )}
            {reopen && (isOpen || request?.kind === 'blocked') && (
              <Button key={`${worker.id}:copy`} label={s.btnCopyCmd} onPress={press => copyReopen($, worker, reopen, press.surface)} />
            )}
            {reopen && e.surface === 'terminal' && (isOpen || request?.kind === 'blocked') && (
              <Button key={`${worker.id}:open`} label={s.btnOpenWindow} onPress={() => openReopen($, worker, reopen)} />
            )}
            {isCardHidden && (
              <Button key={`${worker.id}:unhide`} label={s.btnUnhide} onPress={() => setHidden($, worker, 'show')} />
            )}
            {isOpen && !isCardHidden && status.rank !== 0 && (
              <Button key={`${worker.id}:hide`} label={s.btnHide} onPress={() => setHidden($, worker, 'hide')} />
            )}
            {isOpen && !isForever && status.rank !== 0 && (
              <Button key={`${worker.id}:hide-forever`} label={s.btnHideForever} onPress={() => setHidden($, worker, 'forever')} />
            )}
          </Box>
          )}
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
    const hiddenAt = await readHiddenSets($)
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
          Fleet: {summary(workers, now)}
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
