// The Runs block: the /ap-parallel and /ap-one-by-one runs that scripts/run_progress.py writes to
// ~/.claude-fleet/runs/, read into ProgressRuns and drawn as rows, a band part and text. Pure functions.

import { S } from './strings'
import { safe, short, span, started, text, time } from './text'
import type { Raw } from './text'

import type { ProgressRun, ProgressTask } from '../types'

// /ap-parallel and /ap-one-by-one runs (scripts/run_progress.py): a finished one shrinks to one line after
// PROGRESS_FULL_MS and leaves after PROGRESS_KEEP_MS; an unfinished one whose file has not changed for PROGRESS_STALE_MS
// (its session ended without `finish`) leaves too. At most PROGRESS_LINES line rows per run.
const PROGRESS_KINDS = ['parallel', 'parallel-queue', 'one-by-one'] as const
const PROGRESS_FULL_MS = 30 * 60_000
const PROGRESS_KEEP_MS = 4 * 60 * 60_000
const PROGRESS_STALE_MS = 24 * 60 * 60_000
const PROGRESS_QUIET_MS = 60 * 60_000
const PROGRESS_LINES = 8

// An /ap-parallel or /ap-one-by-one run, as scripts/run_progress.py writes it to ~/.claude-fleet/runs/: told from a
// cross-check run by its `kind`. Any field may be missing or of another type; such a field is left empty.
export const fromProgress = (raw: Raw, now: number): ProgressRun | null => {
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
export const isProgressOver = (run: ProgressRun) => run.status === 'done' || run.status === 'stopped'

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
export const progressRows = (run: ProgressRun, now: number, width: number): ProgressRow[] => {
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
export const progressBand = (runs: ProgressRun[]) => {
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
export const progressText = (runs: ProgressRun[], now: number, width = 100) => {
  if (runs.length === 0) return []
  const lines = [S().runsHeading]
  runs.forEach((run, index) => {
    if (index > 0) lines.push('')
    for (const row of progressRows(run, now, width)) lines.push(row.right ? `${row.text}  ${row.right}` : row.text)
  })

  return lines
}
