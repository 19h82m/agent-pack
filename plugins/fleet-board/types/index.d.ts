export type Kind = 'interactive' | 'background' | 'headless' | 'run'

// lost: a background session that started before the machine's last boot, so its process is gone although
// `claude agents` still lists it from its job record.
export type WorkerStatus = 'running' | 'waiting' | 'idle' | 'done' | 'failed' | 'stopped' | 'lost'

export type WaitingFor = 'user' | 'process' | null

export type Question = { question: string; options: string[] }

// What a worker waits on: a permission request, a question, a plan, a background session blocked on input the
// panel has no detail of, or input that Claude Code's own session record names (`input`: its `waitingFor` text in
// `action`, such as "input needed" or "dialog open").
export type Request = {
  id: string | null
  kind: 'approval' | 'question' | 'plan' | 'blocked' | 'input'
  action: string
  why: string
  questions: Question[]
}

// Why a session's turn ended on an API error (the StopFailure hook): logged out, a usage limit (with the reset
// time when its text gives one), or another error.
export type Failure = { kind: 'auth' | 'limit' | 'api'; error: string; until: string; text: string }

// One subagent of a session, as its own mod records it from `agent.spawn` and `agent.report`.
export type Subagent = {
  id: string
  description: string
  type: string
  startedAt: number
  doneAt: number | null
  // completed, failed or stopped once it reported; empty while it runs.
  status: string
  // Its report contains NEEDS_DECISION: it handed a decision back to the person.
  needsDecision: boolean
  // Its last tool call while it runs ("Tool: arg", secrets masked) and when; written at most every few seconds.
  lastStep: string
  lastStepAt: number | null
  // The Agent tool's `model` as given (an alias or an id); empty where the agent's own or the session's model decides.
  model: string
  // Spawned to run in the background.
  background: boolean
  // Its last few tool calls, in the same form as lastStep, and how many it made in all.
  steps: string[]
  stepCount: number
}

export type Worker = {
  id: string
  // What the claude CLI takes for this session (stop, respawn, logs, attach): the short id from
  // `claude agents --json`, which does not match the full session id.
  ref: string
  name: string
  kind: Kind
  agent: string
  project: string
  cwd: string
  isSelf: boolean
  status: WorkerStatus
  waitingFor: WaitingFor
  reason: string
  startedAt: number | null
  lastActivityAt: number | null
  waitingSince: number | null
  lastStep: string
  steps: string[]
  request: Request | null
  // The session runs the plugin's hooks, so it can take decisions from the panel.
  hasHooks: boolean
  panelMode: boolean
  // The hook's wait for the current request ended without a decision: the session asks in its own dialog.
  panelTimedOut: boolean
  // When the hook's wait for the current request ends (epoch ms); null when no hook waits on it from the panel.
  heldUntil: number | null
  failure: Failure | null
  subagents: Subagent[]
  // The session's process and its start time (field 22 of /proc/PID/stat) where Claude Code's record or
  // `claude agents --json` gives them, for closing an interactive session from the panel.
  pid: number | null
  procStart: string
}

// A pull request of a worktree's branch, as `gh pr view` gives it; `ci` sums its checks ('' without any).
export type Pr = { number: number; state: string; ci: 'success' | 'failure' | 'pending' | '' }

// A worktree's git state for its cards: branch, uncommitted paths, commits ahead of and behind its upstream (null
// without one), and its pull request (null: none; undefined: not looked up, no gh or no GitHub remote).
export type GitState = {
  branch: string
  dirty: number
  ahead: number | null
  behind: number | null
  pr?: Pr | null
  // The collision check found no merge base with the base branch here: only uncommitted paths counted.
  noBase?: boolean
}

// The slow git fields, written apart from the board by a scan every minute: per card its worktree's git state and
// its collision lines, and the number of collisions over all repositories.
export type GitBoard = {
  byWorker: Record<string, { git: GitState | null; collisions: string[] }>
  count: number
  scannedAt: number
}

// Where an answer is recorded in the project: the task's handoff, a shared
// agent-memory rule, or a numbered entry in the project's decision log.
export type Category = 'task' | 'rule' | 'decision'

// Wire format of ~/.claude-fleet/runs/*.json (see plugins/fleet-board/schemas/runs.schema.json).
export type CrossCheckRunRecord = {
  run: string
  project: string
  folder?: string | null
  status: 'starting' | 'running' | 'done' | 'failed' | 'stopped'
  agents: string[]
  second?: string | null
  task?: string
  rounds?: number | null
  current_round?: number | null
  completed_round?: number | null
  created?: string | null
  updated: string
  pid?: number | null
  pid_started?: number | null
  error?: string | null
  waiting?: Record<string, string>
  activity?: Record<string, string>
}

export type ProgressRunRecord = {
  kind: 'parallel' | 'parallel-queue' | 'one-by-one'
  run: string
  project: string
  session?: string
  title?: string
  status: 'running' | 'done' | 'stopped'
  total: number
  current?: string | null
  created: string
  updated: string
  finished?: string | null
  tasks: { id: string; line?: string; title?: string; status: string; since?: string | null; note?: string }[]
  lines: { name: string; title?: string }[]
  reviews: { task: string; status: 'running' | 'done'; findings?: number; since?: string | null }[]
}

// A run of /ap-parallel (kind parallel or parallel-queue) or /ap-one-by-one, as scripts/run_progress.py writes it to
// ~/.claude-fleet/runs/ (a cross-check run there has no kind). Times in ms; a task's `since` is when its status last
// changed.
export type ProgressTask = { id: string; line: string; title: string; status: string; since: number | null }
export type ProgressRun = {
  id: string
  kind: 'parallel' | 'parallel-queue' | 'one-by-one'
  project: string
  session: string
  title: string
  // running, done or stopped.
  status: string
  total: number
  current: string
  createdAt: number | null
  updatedAt: number | null
  finishedAt: number | null
  tasks: ProgressTask[]
  lines: { name: string; title: string }[]
  reviews: { task: string; status: string; findings: number }[]
}

export type Board = {
  workers: Worker[]
  // The /ap-parallel and /ap-one-by-one runs, newest first.
  progress: ProgressRun[]
  refreshedAt: number
  error: string | null
  // Set while the last refresh failed: the time of the last good read, whose workers the board keeps.
  staleSince: number | null
}

declare module 'claude-code' {
  interface PluginState {
    'fleet-board': {
      board: Shaped<Board>
      expanded: string[]
      categories: Record<string, Category>
      // Request ids the person decided in this panel, until the session moves on.
      sent: Record<string, string>
      logs: Record<string, string[]>
      // Card ids the person hid, with when; shared through hidden.json in the fleet folder.
      hidden: Record<string, number>
      // Session ids the person hid for good, with when; shared through hidden-forever.json in the fleet folder.
      hiddenForever: Record<string, number>
      showHidden: boolean
      closedByPerson: boolean
      git: Shaped<GitBoard>
      // The card picked by its number key in the pane, and a decision that waits for y/n.
      selected: string | null
      confirming: { id: string; requestId: string; kind: 'approve' | 'deny' } | null
      // The card whose session waits for a second press before the panel closes it.
      closing: string | null
    }
  }
}
