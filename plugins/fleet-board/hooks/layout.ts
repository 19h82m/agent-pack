// The panel's layout: the groups the cards fall into, their stable order, each project's colour and the compact
// counters. Pure functions; register.tsx decides which group a card is in (look()) and draws it.

import type { Subagent, Worker } from '../types'

// Always in this order. A card moves only when its group changes, never on activity alone.
export type Group = 'waiting' | 'running' | 'inactive' | 'finished'
export const GROUPS: readonly Group[] = ['waiting', 'running', 'inactive', 'finished']
export const GROUP_MARK: Record<Group, string> = { waiting: '⏳', running: '▶', inactive: '💤', finished: '✓' }

const NONE = Number.MAX_SAFE_INTEGER

// Since when a card in "waiting" wants the person: its wait, else (stuck, an API error) its last activity, which
// does not move while it stays there. A wait of unknown start (a blocked background session) comes last.
const since = (one: Worker) => one.waitingSince ?? (one.waitingFor === 'user' ? NONE : (one.lastActivityAt ?? NONE))

const byStart = (a: Worker, b: Worker) =>
  (a.startedAt ?? NONE) - (b.startedAt ?? NONE) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)

// The cards by group, in GROUPS order; empty groups left out. "waiting": the oldest wait first; the others by the
// session's start, oldest first. Ties by id, so the order never depends on the list's order.
export const grouped = (workers: Worker[], groupOf: (one: Worker) => Group): [Group, Worker[]][] =>
  GROUPS.map(group => {
    const members = workers.filter(one => groupOf(one) === group)
    members.sort(group === 'waiting' ? (a, b) => since(a) - since(b) || byStart(a, b) : byStart)

    return [group, members] as [Group, Worker[]]
  }).filter(([, members]) => members.length > 0)

// `⏳1 ▶3 💤4 ✓2`: the cards per group, a zero left out; '' without cards.
export const totals = (groups: [Group, Worker[]][]) =>
  groups
    .filter(([, members]) => members.length > 0)
    .map(([group, members]) => `${GROUP_MARK[group]}${members.length}`)
    .join(' ')

// A card's subagents: `▶2 ✋1 ✓5 ✗1` (running, waiting for a decision, done, failed or stopped); '' without any.
export const subagentCounts = (list: Subagent[]) => {
  const asking = list.filter(one => one.needsDecision).length
  const running = list.filter(one => one.doneAt === null && !one.needsDecision).length
  const ended = list.filter(one => one.doneAt !== null && !one.needsDecision)
  const bad = ended.filter(one => one.status === 'failed' || one.status === 'stopped').length
  const parts: [string, number][] = [
    ['▶', running],
    ['✋', asking],
    ['✓', ended.length - bad],
    ['✗', bad],
  ]

  return parts
    .filter(([, n]) => n > 0)
    .map(([mark, n]) => `${mark}${n}`)
    .join(' ')
}

// Project colours from a hash of the name: theme keys that are no state's colour, so they follow the person's theme.
// Two projects may share one; the person's map below sets a project's own.
export const PROJECT_COLORS = ['merged', 'autoAccept', 'planMode', 'ide', 'remember', 'claude']

// Colour names a terminal may not know, as hex; basic names (red, blue, …), theme keys and hex pass as they are.
const NAMED: Record<string, string> = {
  orange: '#ff8700',
  purple: '#af5fff',
  pink: '#ff5fd7',
  brown: '#af5f00',
  teal: '#00afaf',
}

// FNV-1a, 32 bits: the same name gives the same colour in every session and on every refresh.
const hash = (value: string) => {
  let h = 0x811c9dc5
  for (let i = 0; i < value.length; i++) {
    h ^= value.charCodeAt(i)
    h = Math.imul(h, 0x01000193) >>> 0
  }

  return h
}

// `SHOP=orange, myapp=#5f87ff` (commas or semicolons between entries): project names in lower case to colours. A
// malformed entry is left out.
export const parseColors = (raw: string): Record<string, string> => {
  const map: Record<string, string> = {}
  for (const entry of raw.split(/[,;]/)) {
    const [name = '', color = ''] = entry.split('=').map(one => one.trim())
    if (name && color) map[name.toLowerCase()] = NAMED[color.toLowerCase()] ?? color
  }

  return map
}

export const projectColor = (project: string, map: Record<string, string>) =>
  map[project.toLowerCase()] ?? PROJECT_COLORS[hash(project) % PROJECT_COLORS.length] ?? 'subtle'
