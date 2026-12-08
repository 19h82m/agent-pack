// What a card says of its session: its state (label, colour, group), whether it is hidden, how to reopen it, its
// subagents and the panel's headings. Pure functions; register.tsx draws them.

import { GROUP_MARK, grouped, totals } from './layout'
import type { Group } from './layout'
import { S } from './strings'
import { clock, short, span } from './text'

import type { Board, Failure, Subagent, Worker, WorkerStatus } from '../types'

// A working session with no activity for this long is shown as stuck.
const STUCK_MS = 15 * 60_000

// An idle session with no activity for this long is shown as inactive (user decision 2026-12-08: an hour; a pause of
// half an hour is no old session).
const IDLE_OLD_MS = 60 * 60_000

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

export const look = (worker: Worker, now: number): Look => {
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
export const inGroups = (workers: Worker[], now: number) => grouped(workers, one => look(one, now).group)

// The cards hidden for good, by session id: activity never brings one back, only a request to the person, for as long
// as it asks, so a request in panel mode is not missed.
export const isHidden = (worker: Worker, all: Record<string, number>, now: number) =>
  all[worker.id] !== undefined && look(worker, now).rank !== 0

// The shell line that opens a session's conversation in its own folder: `claude attach` for a background session,
// `claude --resume` for one that has ended. None for this session, a run, or an id or folder a shell could misread.
const quoted = (value: string) => `'${value.replaceAll("'", `'\\''`)}'`
export const reopenArgs = (worker: Worker): string[] | null => {
  if (worker.isSelf || worker.kind === 'run' || !worker.cwd || /[\x00-\x1f]/.test(worker.cwd)) return null
  if (worker.kind === 'background') return /^[\w.-]+$/.test(worker.ref) ? ['claude', 'attach', worker.ref] : null
  // A session stopped on an API error still runs: there is nothing to resume.
  const isOver = ['done', 'stopped', 'failed', 'lost'].includes(worker.status) && !worker.failure

  return isOver && /^[\w-]+$/.test(worker.id) ? ['claude', '--resume', worker.id] : null
}
export const reopenLine = (worker: Worker, args: string[]) => `cd ${quoted(worker.cwd)} && ${args.join(' ')}`

// While refreshes fail, the board keeps the last good workers and says since when they are old, and why.
export const staleNote = (state: Board) =>
  state.staleSince === null ? '' : S().staleSince(clock(state.staleSince), state.error ?? '')

// What a session stopped on an API error says beside its label.
export const failureLine = (failure: Failure) => S().errorLine([failure.error, failure.text].filter(Boolean).join(' · '))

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
export const subagentLines = (list: Subagent[], now: number, width = 100): SubagentRow[] => {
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
export const subagentStepsTitle = (one: Subagent) => S().subagentStepsHeader(one.description, one.steps.length, one.stepCount)

// The band's subagent count over the sessions it counts: running (●) and waiting for a decision (◐); empty without.
export const subagentBand = (workers: Worker[]) => {
  const all = workers.flatMap(one => one.subagents)
  const running = all.filter(one => one.doneAt === null && !one.needsDecision).length
  const asking = all.filter(one => one.needsDecision).length
  const parts = [running > 0 ? `${running}●` : '', asking > 0 ? `${asking}◐` : ''].filter(Boolean)

  return parts.length > 0 ? ` · subagents ${parts.join(' ')}` : ''
}

// The panel's first line: `⏳1 ▶3 💤4 ✓2`, or that there are no sessions.
export const totalsLine = (groups: [Group, Worker[]][]) => totals(groups) || S().noSessions

export const groupHeading = (group: Group) => `${GROUP_MARK[group]} ${S().groupHeading[group]}`
