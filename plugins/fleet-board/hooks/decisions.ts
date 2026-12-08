// The person's decisions: their kinds, why one was not written and what the panel says then, the guard on the
// panel's control files and the check that a decision came from a person. Pure functions; register.tsx writes them.

import { S } from './strings'
import { text } from './text'
import type { Raw } from './text'

import type { Category, Worker } from '../types'

export type Decision = { kind: string; text?: string; category?: Category }

// What a claim holds in `sent` while its decision is being written; the decision's kind replaces it once written.
export const WRITING = 'writing'

// The line a view shows for a claimed request: being written, or sent.
export const sentText = (claim: string) => {
  const s = S()

  return claim === WRITING ? s.beingWritten : s.sentPrefix(s.sentLabel[claim] ?? claim)
}

// The warning a written decision carries when its history line is missing.
export const historyNote = (isMissing: boolean) => (isMissing ? ` ${S().historyMissing}` : '')

// Why decide() wrote nothing: the session no longer shows the request, its hook's wait timed out, its hook never
// waited on it (not in panel mode when it was asked, no Fleet pane open, an invalid FLEET_WAIT_SECONDS), or a decision
// for the request is being written or was written.
export type Refusal = 'changed' | 'timeout' | 'mode' | 'pending' | 'decided'

// Whether a hook still waits on the worker's request, as the board's last refresh saw it.
export const isHeldNow = (worker: Worker, now: number) => !worker.panelTimedOut && worker.heldUntil !== null && worker.heldUntil > now

// What a slash command says when decide() wrote nothing.
export const refusalText = (why: Refusal, worker: Worker) => {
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
export const refusalToast = (why: Refusal, worker: Worker) =>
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
export const writesControl = (input: unknown) => {
  const row = (input ?? {}) as Raw
  const path = text(row.file_path) || text(row.notebook_path) || text(row.path)
  if (path) return CONTROL.test(resolved(path))
  const command = text(row.command)
  // A writing word before any mention is a writing word before the last one.
  const last = [...command.matchAll(new RegExp(CONTROL.source, 'g'))].at(-1)

  return last !== undefined && WRITER.test(command.slice(0, last.index))
}

export const shown = (message: string) => ({ text: message, isTextDisplayOnly: true as const })

// Decisions count only when a person typed them: Enter at the prompt here or
// through Remote Control. A model, a plugin or another session cannot send them.
export const isPerson = (kind: string) => kind === 'composer' || kind === 'bridge'
export const refused = (kind: string) =>
  shown(`Refused: fleet decisions are taken only from a person at the prompt (this came from "${kind}").`)
