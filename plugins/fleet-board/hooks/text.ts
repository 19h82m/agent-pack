// Text helpers shared by the modules: raw JSON fields, one-line and secret-masked text for state files, and times
// as the views show them.

import { S } from './strings'

// As scripts/fleet_state.py writes them: the length of one step.
const TEXT = 300

export type Raw = Record<string, unknown>

export const text = (value: unknown): string => (typeof value === 'string' ? value : '')
export const time = (value: unknown): number | null => {
  if (typeof value === 'number') return value
  const parsed = Date.parse(text(value))

  return Number.isNaN(parsed) ? null : parsed
}
export const base = (path: string) => path.replace(/\/+$/, '').split('/').pop() ?? path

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
export const short = (value: string, limit = TEXT) => (value.length <= limit ? value : `${value.slice(0, limit - 1)}…`)
// Text for a state file: one line, secrets masked, then cut to the limit.
export const safe = (value: string, limit = TEXT) =>
  short(SECRETS.reduce((one, [pattern, mask]) => one.replace(pattern, mask), oneLine(value)), limit)

// One line that says what a tool call does, as action() in fleet_state.py writes it.
const STEP_KEYS = ['command', 'file_path', 'notebook_path', 'url', 'pattern', 'query', 'prompt', 'description']
export const action = (tool: string, data: Raw) => {
  for (const key of STEP_KEYS) {
    const value = data[key]
    if (value) return safe(`${tool}: ${typeof value === 'string' ? value : JSON.stringify(value)}`)
  }

  return safe(Object.keys(data).length > 0 ? `${tool} ${JSON.stringify(data)}` : tool)
}

export const clock = (ms: number) => new Date(ms).toTimeString().slice(0, 5)
// A start more than a day ago also gets its date.
export const started = (ms: number, now: number) => {
  if (now - ms < 86_400_000) return clock(ms)
  const day = new Date(ms)

  return `${String(day.getDate()).padStart(2, '0')}.${String(day.getMonth() + 1).padStart(2, '0')} ${clock(ms)}`
}

export const span = (ms: number) => {
  const s = S()
  const minutes = Math.max(0, Math.round(ms / 60_000))
  if (minutes < 60) return s.minutes(minutes)
  if (minutes < 48 * 60) return s.hoursMinutes(Math.floor(minutes / 60), minutes % 60)

  return s.days(Math.floor(minutes / 1440))
}
