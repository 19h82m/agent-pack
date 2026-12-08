// The cards' sessions and runs as the panel reads them: Claude Code's session records, `claude agents --json`, the
// hook's state files and the cross-check runs, each turned into a Worker. Pure functions; register.tsx reads the files.

import { S } from './strings'
import { base, text, time } from './text'
import type { Raw } from './text'

import type { Failure, Kind, Request, Subagent, Worker, WorkerStatus } from '../types'

// A state file without a live session, or a finished run, stays this long.
export const KEEP_MS = 30 * 60_000
// A finished subagent record stays this long.
const SUBAGENT_KEEP_MS = 3 * 60 * 60_000
// A subagent record keeps its last this many tool calls, for the steps of an opened card.
export const SUBAGENT_STEPS = 5

export const AGENT: Record<string, string> = { claude: 'Claude', codex: 'Codex', antigravity: 'Antigravity', agy: 'Antigravity', opencode: 'OpenCode' }

// Claude Code's record of a live session, ~/.claude/sessions/PID.json (Claude Code 2.1.221 and later; not a
// documented format). Seen on 2.1.330 and 2.1.333: pid, sessionId, cwd, startedAt, procStart (field 22 of
// /proc/PID/stat), version, kind, entrypoint, name, status (busy, idle, waiting), waitingFor (while waiting:
// "permission prompt", "input needed", "dialog open"), updatedAt, statusUpdatedAt. A file of another shape is left out.
export const isRecord = (raw: unknown): raw is Raw => {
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
export const toSubagents = (raw: unknown, now: number): Subagent[] =>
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

export const fromSession = (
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
export const fromState = (state: Raw, now: number, self: string, subagents: Subagent[] = []): Worker | null => {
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
export const fromRun = (run: Raw, now: number, processAlive = true): Worker | null => {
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
