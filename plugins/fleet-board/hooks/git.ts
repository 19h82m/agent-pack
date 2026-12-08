// The git scan: each card's branch line and the collisions between worktrees of one repository. register.tsx runs it
// every GIT_MS beside the poll, after the board's own state, and keeps the GitBoard it returns in its own atom, so a
// slow git or gh call never holds the board. Read-only commands only (`--no-optional-locks`: `git status` does not even
// refresh the index); each one time-boxed, and a repository whose command fails is left out of that scan.

import type { EngineInterface } from 'claude-code'
import { S } from './strings'
import { base, text } from './text'
import type { Raw } from './text'

import type { GitBoard, GitState, Pr, Worker } from '../types'

// A pull request's state is looked up again after PR_MS. Each git call may take GIT_TIMEOUT_MS, `gh` GH_TIMEOUT_MS.
const PR_MS = 180_000
const GIT_TIMEOUT_MS = 5000
const GH_TIMEOUT_MS = 10_000
// A card shows this many collision lines and counts the rest.
const COLLISIONS_SHOWN = 3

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

// One scan over the board's sessions (`dir` is the fleet folder, for collisions.json).
export async function scanGit($: EngineInterface, now: number, dir: string, all: Worker[]): Promise<GitBoard> {
  const rules = await readRules($, dir)
  const workers = all.filter(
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
  return { byWorker, count, scannedAt: now }
}

// A card's git line: `⎇ branch · 2 uncommitted · ↑3 ↓0 · PR #687 ✓ CI`.
export const gitLine = (state: GitState) => {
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

export const collisionRows = (lines: string[]) =>
  lines.length > COLLISIONS_SHOWN ? [...lines.slice(0, COLLISIONS_SHOWN), S().moreCollisions(lines.length - COLLISIONS_SHOWN)] : lines

export const collisionBand = (count: number) => S().collisionBand(count)
