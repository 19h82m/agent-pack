import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'
import type { Engine } from 'claude-code/testing'

const HOME = '/home/me/.claude-fleet'
const NOW = Date.parse('2026-11-30T12:45:00+02:00')
const ago = (minutes: number) => new Date(NOW - minutes * 60_000).toISOString()
// When the hook's wait for a request it holds ends (fleet_state.py record()'s `held_until`).
const HELD = NOW + 5 * 60_000

const AGENTS = [
  { kind: 'interactive', sessionId: 'aaaa1111-self', name: 'manager', cwd: '/work/temp', status: 'busy', startedAt: NOW - 60 * 60_000 },
  { kind: 'interactive', sessionId: 'bbbb2222-app', name: 'app-40', cwd: '/work/myapp', status: 'busy', startedAt: NOW - 42 * 60_000 },
  { kind: 'background', sessionId: 'cccc3333-bg', name: 'upgrade-pack', cwd: '/work/myapp', state: 'blocked', startedAt: NOW - 3 * 86_400_000 },
  { kind: 'interactive', sessionId: 'dddd4444-q', name: 'otherapp-tests', cwd: '/work/otherapp', status: 'busy', startedAt: NOW - 55 * 60_000 },
  { kind: 'interactive', sessionId: 'eeee5555-stuck', name: 'app-explore', cwd: '/work/myapp', status: 'busy', startedAt: NOW - 31 * 60_000 },
]

const SESSIONS: Record<string, unknown> = {
  'bbbb2222-app.json': {
    session_id: 'bbbb2222-app',
    cwd: '/work/myapp',
    project: 'myapp',
    status: 'waiting',
    waiting_for: 'user',
    waiting_since: ago(4),
    last_activity_at: ago(4),
    last_step: 'Edit: backend/app/api/routes/reports.py',
    steps: ['Edit: backend/app/api/routes/reports.py'],
    panel_mode: true,
    request: { id: 'req-approve', kind: 'approval', action: 'Bash: uv add python-dateutil', why: 'date parsing', held_until: HELD },
  },
  'dddd4444-q.json': {
    session_id: 'dddd4444-q',
    cwd: '/work/otherapp',
    project: 'otherapp',
    status: 'waiting',
    waiting_for: 'user',
    waiting_since: ago(12),
    last_activity_at: ago(12),
    panel_mode: true,
    request: {
      id: 'req-q',
      kind: 'question',
      questions: [{ question: 'Keep the old WAV header?', options: ['yes', 'no'] }],
      held_until: HELD,
    },
  },
  'eeee5555-stuck.json': {
    session_id: 'eeee5555-stuck',
    cwd: '/work/myapp',
    project: 'myapp',
    status: 'working',
    last_activity_at: ago(23),
    last_step: 'Grep: round(',
    panel_mode: false,
  },
}

const RUN = {
  run: '2026-11-30-1200-review',
  project: 'myapp',
  folder: '/work/myapp/reports/cross-check/2026-11-30-1200-review',
  status: 'running',
  agents: ['claude', 'antigravity'],
  current_round: 1,
  rounds: 2,
  task: 'Review the CSV export',
  created: ago(20),
  updated: ago(1),
  waiting: { antigravity: '13:10' },
}

const PANE = {
  plugin: 'fleet-board',
  component: 'Pane',
  requestId: 'fleet-board',
  props: {
    title: 'Fleet',
    isFocused: false,
    bodyColumns: 80,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 80 },
    view: {},
  },
} as const

test('the panel shows real sessions and runs and sends decisions for sessions in panel mode', async ($, on) => {
  const files: Record<string, string> = { [`${HOME}/runs/myapp-review.json`]: JSON.stringify(RUN) }
  for (const [name, body] of Object.entries(SESSIONS)) files[`${HOME}/sessions/${name}`] = JSON.stringify(body)
  const filled: string[] = []
  const ran: string[][] = []
  let isPlaced = true
  on('env.get', (_$, e) => ({ value: ({ HOME: '/home/me', FLEET_LANG: 'bg' } as Record<string, string | undefined>)[e.name] }))
  on('process.run', (_, e) => {
    ran.push([...e.argv])
    const stdout = e.argv[1] === 'agents' ? JSON.stringify(AGENTS) : ''

    return { value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('session.id', () => ({ value: 'aaaa1111-self' }))
  on('fs.list', (_, e) => ({
    value: Object.keys(files)
      .filter(path => path.startsWith(`${e.path}/`))
      .map(path => ({ name: path.slice(e.path.length + 1), kind: 'file' as const, size: 1, mtimeMs: NOW, isLink: false })),
  }))
  on('fs.read', (_, e) => ({ value: files[e.path] ?? '' }))
  on('fs.exists', (_, e) => ({ value: e.path in files || Object.keys(files).some(path => path.startsWith(`${e.path}/`)) }))
  on('fs.write', (_, e) => {
    // A request's claim file is created only while absent (`ifVersion: 0`).
    if (e.ifVersion === 0 && e.path in files) return { value: { isSet: false, version: 1 } }
    files[e.path] = e.text

    return { value: e.ifVersion === undefined ? undefined : { isSet: true, version: 1 } }
  })
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('ui.toast', () => ({ value: undefined }))
  on('ui.open', () => ({ value: isPlaced ? { isPlaced: true } : { isPlaced: false, reason: 'no surface places panes' } }))
  on('session.surfaces', () => ({ value: ['terminal', 'mobile'] }))
  on('prompt.fill', (_, e) => {
    filled.push(e.text)

    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    // The stuck session waits with those that ask; the cross-check run waiting for its usage limit runs.
    expect(await ui.find({ type: 'Text', text: /^⏳4 ▶2$/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: '⏳ Чакат теб' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: '▶ Работят' })).toBeDefined()
    // A collapsed card still shows the request it asks, with its buttons.
    expect(await ui.find({ type: 'Text', text: /Иска: Bash: uv add python-dateutil/ })).toBeDefined()
    expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /claude attach cccc3333/ })).toBeDefined()
    // No boot time here (/proc/stat reads empty, as where it cannot be read): a background session blocked for 3 days
    // still waits for the person.
    expect(await ui.find({ type: 'Text', text: '◐ чака ТЕБ · вход' })).toBeDefined()
    // The rest only on an opened card.
    expect(await ui.find({ type: 'Text', text: /започна 27\.11 12:45 \(3 дни\)/ })).toBeUndefined()
    expect(await ui.find({ type: 'Text', text: /Няма активност 23 мин/ })).toBeUndefined()
    expect(await ui.find({ type: 'Text', text: /^─+$/ })).toBeUndefined()
    await ui.unmount()
  }
  const opened = await $.ui.mount({ ...PANE, surface: 'desktop' })
  for (const id of ['cccc3333-bg', 'run:myapp:2026-11-30-1200-review', 'eeee5555-stuck']) await opened.press({ key: `${id}:more` })
  expect(await opened.find({ type: 'Text', text: /започна 27\.11 12:45 \(3 дни\)/ })).toBeDefined()
  expect(await opened.find({ type: 'Text', text: /Antigravity: usage limit до 13:10/ })).toBeDefined()
  expect(await opened.find({ type: 'Text', text: /Няма активност 23 мин/ })).toBeDefined()
  for (const id of ['cccc3333-bg', 'run:myapp:2026-11-30-1200-review', 'eeee5555-stuck']) await opened.press({ key: `${id}:more` })
  await opened.unmount()

  // A client that may not draw borders (the mobile app, claude.ai over Remote Control) gets a rule per card.
  const phone = await $.ui.mount({ ...PANE, surface: 'mobile' })
  expect(await phone.find({ type: 'Text', text: /^⏳4 ▶2$/ })).toBeDefined()
  expect(await phone.find({ type: 'Text', text: /^─+$/ })).toBeDefined()
  expect(await phone.find({ type: 'Text', text: 'клиент: mobile' })).toBeDefined()
  expect(await phone.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeDefined()
  await phone.unmount()

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })

  // An option answers the question, with the category chosen first.
  await ui.press({ key: 'dddd4444-q:category' })
  await ui.press({ key: 'dddd4444-q:option-1' })
  const answer = JSON.parse(files[`${HOME}/decisions/req-q.json`] ?? '{}')
  expect(answer).toMatchObject({ id: 'req-q', by: 'fleet-board', kind: 'answer', text: 'no', category: 'rule' })
  // The decision carries the card it answers; the hook ignores it for any other card (fleet_state.py decision()).
  expect(answer.shown).toEqual({ action: '', why: '', questions: [{ question: 'Keep the old WAV header?', options: ['yes', 'no'] }] })
  expect(await ui.find({ type: 'Button', key: 'dddd4444-q:option-0' })).toBeUndefined()

  // Deny fills the prompt; only a person's command is taken.
  await ui.press({ key: 'bbbb2222-app:deny' })
  expect(filled).toEqual(['/fleet-deny req-approve '])
  const presentation = { isFullscreen: false, columns: 80 }
  const fromModel = await $.command.run({ command: 'fleet-deny', args: 'req-approve x', origin: { kind: 'sdk' }, presentation })
  expect(fromModel.text).toContain('Refused')
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  const result = await $.command.run({
    command: 'fleet-deny',
    args: 'req-approve use the stdlib',
    origin: { kind: 'composer' },
    presentation,
  })
  expect(result.text).toBe('app-40: denial with instruction written; its hook takes it while it waits.')
  expect(JSON.parse(files[`${HOME}/decisions/req-approve.json`] ?? '{}')).toMatchObject({
    kind: 'deny',
    text: 'use the stdlib',
    shown: { action: 'Bash: uv add python-dateutil', why: 'date parsing', questions: [] },
  })
  expect(files[`${HOME}/history.jsonl`]?.split('\n').filter(Boolean).length).toBe(2)

  // Over Remote Control a client that places the pane gets it and a short answer, nothing else.
  const placed = await $.command.run({ command: 'fleet', args: '', origin: { kind: 'bridge' }, presentation })
  expect(placed.text).toBe('Fleet panel opened.')

  // Where no client places it, or with `text`, /fleet answers with the panel as text for the person alone.
  isPlaced = false
  const listed = await $.command.run({ command: 'fleet', args: '', origin: { kind: 'bridge' }, presentation })
  expect(listed.isTextDisplayOnly).toBe(true)
  expect(listed.text).toMatch(/^Fleet: ⏳4 ▶2 \(обновено \d\d:\d\d\)/)
  // The groups in their fixed order; the oldest wait first, a wait of unknown start last.
  const order = ['⏳ Чакат теб', '[myapp] app-explore', '[otherapp] otherapp-tests', '[myapp] app-40', '[myapp] upgrade-pack', '▶ Работят']
  const at = order.map(part => listed.text?.indexOf(part) ?? -1)
  expect(at.every((one, index) => one >= 0 && (index === 0 || one > (at[index - 1] ?? 0)))).toBe(true)
  expect(listed.text).toContain('[myapp] app-40 · чака 4 мин')
  expect(listed.text).toContain('  Иска: Bash: uv add python-dateutil')
  expect(listed.text).toContain('    2) no')
  expect(listed.text).toContain('  Чака вход: claude attach cccc3333')
  // Both requests were decided above: the text says so instead of offering their commands again.
  expect(listed.text).toContain('  Изпратено: отказано')
  expect(listed.text).toContain('  Изпратено: отговор')
  expect(listed.text).not.toContain('/fleet-')
  expect(listed.text).not.toContain('клиент:')
  isPlaced = true
  const asText = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(asText.text).toEqual(listed.text)
  expect((await $.command.run({ command: 'fleet', args: '', origin: { kind: 'composer' }, presentation })).text).toBe('Fleet panel opened.')

  // A session outside panel mode offers the switch, not the decision.
  expect(await ui.find({ type: 'Button', key: 'eeee5555-stuck:approve' })).toBeUndefined()

  // A card that waits for the person cannot be hidden; another one can, until its session is active again.
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:hide' })).toBeUndefined()
  await ui.press({ key: 'eeee5555-stuck:more' })
  await ui.press({ key: 'eeee5555-stuck:hide' })
  expect(Object.keys(JSON.parse(files[`${HOME}/hidden.json`] ?? '{}'))).toEqual(['eeee5555-stuck'])
  expect(await ui.find({ type: 'Text', text: /^⏳3 ▶2$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '1 скрити' })).toBeDefined()
  expect(await ui.find({ type: 'Button', key: 'eeee5555-stuck:more' })).toBeUndefined()
  await ui.press({ key: 'show-hidden' })
  expect(await ui.find({ type: 'Button', key: 'eeee5555-stuck:unhide' })).toBeDefined()
  await ui.press({ key: 'show-hidden' })
  const stuck = SESSIONS['eeee5555-stuck.json'] as Record<string, unknown>
  files[`${HOME}/sessions/eeee5555-stuck.json`] = JSON.stringify({ ...stuck, last_activity_at: new Date(NOW + 60_000).toISOString() })
  await $.command.run({ command: 'fleet', args: '', origin: { kind: 'composer' }, presentation })
  expect(await ui.find({ type: 'Button', key: 'eeee5555-stuck:more' })).toBeDefined()
  await ui.unmount()
  expect(ran.some(argv => argv.join(' ') === 'claude agents --json')).toBe(true)
})


test('the panel opens by itself where Claude Code Desktop is attached, once, and not with FLEET_PANEL_AUTO=off', async ($, on) => {
  const opened: string[] = []
  let env: Record<string, string> = { HOME: '/home/me' }
  let surfaces: ('terminal' | 'desktop')[] = ['terminal']
  on('env.get', (_$, e) => ({ value: env[e.name] }))
  on('process.run', () => ({
    value: { exitCode: 0, stdout: '[]', stderr: '', isStdoutTruncated: false, isStderrTruncated: false },
  }))
  on('session.id', () => ({ value: 'aaaa1111-self' }))
  on('session.surfaces', () => ({ value: surfaces }))
  on('fs.exists', () => ({ value: false }))
  on('fs.list', () => ({ value: [] }))
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('ui.panes', () => ({
    value: opened.map(id => ({ id, title: 'Fleet', isShown: true, isFocused: false, isPlaced: true })),
  }))
  on('ui.open', (_, e) => {
    opened.push(e.id)

    return { value: { isPlaced: true } }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.attach', (_, e) => ({ clientId: e.clientId }))

  // A terminal alone: nothing opens unasked.
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  expect(opened).toEqual([])

  // Desktop attaches: the panel opens once, and a second attach finds it open.
  surfaces = ['terminal', 'desktop']
  await $.session.attach({ surface: 'desktop', clientId: 'desktop:default' })
  await $.session.attach({ surface: 'desktop', clientId: 'desktop:default' })
  expect(opened).toEqual(['fleet-board'])

  // Turned off: no open.
  opened.length = 0
  env = { HOME: '/home/me', FLEET_PANEL_AUTO: 'off' }
  await $.session.attach({ surface: 'desktop', clientId: 'desktop:default' })
  expect(opened).toEqual([])
})

test('a remote client gets the panel by itself only when it docks a pane', async ($, on) => {
  const opened: string[] = []
  on('env.get', (_$, e) => ({ value: e.name === 'HOME' ? '/home/me' : undefined }))
  on('process.run', () => ({
    value: { exitCode: 0, stdout: JSON.stringify(AGENTS), stderr: '', isStdoutTruncated: false, isStderrTruncated: false },
  }))
  on('session.id', () => ({ value: 'aaaa1111-self' }))
  on('session.surfaces', () => ({ value: ['terminal', 'mobile'] }))
  on('fs.exists', () => ({ value: false }))
  on('fs.list', () => ({ value: [] }))
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('ui.panes', () => ({
    value: opened.map(id => ({ id, title: 'Fleet', isShown: true, isFocused: false, isPlaced: true })),
  }))
  on('ui.open', (_, e) => {
    opened.push(e.id)

    return { value: { isPlaced: true } }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.attach', (_, e) => ({ clientId: e.clientId }))

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  // The mobile app says it does not dock, and a client that has not said is left alone: the pane would cover the
  // conversation there.
  await $.session.attach({ surface: 'mobile', clientId: 'phone', viewport: { columns: 40, rows: 60, isFullscreen: false } })
  await $.session.attach({ surface: 'vscode', clientId: 'vscode:default' })
  const band = { plugin: 'fleet-board', component: 'AbovePrompt', requestId: 'band' } as const
  const props = { hasSurvey: false, isCollapsed: false, isWorking: false, maxRows: 3, bodyColumns: 80, scroll: { offset: 0, bodyRows: 3 }, view: {} }
  const phone = await $.ui.mount({ ...band, surface: 'mobile', props, viewport: { columns: 40, rows: 60, isFullscreen: false } })
  await phone.unmount()
  expect(opened).toEqual([])

  // A client that docks opens it, whether it says so at attach or on its first render.
  const wide = await $.ui.mount({ ...band, surface: 'vscode', props, viewport: { columns: 160, rows: 50, isFullscreen: true } })
  await wide.unmount()
  expect(opened).toEqual(['fleet-board'])
  opened.length = 0
  await $.session.attach({ surface: 'mobile', clientId: 'tablet', viewport: { columns: 160, rows: 50, isFullscreen: true } })
  expect(opened).toEqual(['fleet-board'])
})

test('the text panel gives each request its id and ready command, or says to decide in the session', async ($, on) => {
  const agents = [
    { kind: 'interactive', sessionId: 'f1f1-panel', name: 'asks-panel', cwd: '/work/myapp', status: 'busy', startedAt: NOW - 600_000 },
    { kind: 'interactive', sessionId: 'f3f3-panel', name: 'wants-ok', cwd: '/work/myapp', status: 'busy', startedAt: NOW - 600_000 },
    { kind: 'background', id: 'f2f2f2f2', sessionId: 'f2f2f2f2-bg', name: 'asks-session', cwd: '/work/myapp', status: 'busy', startedAt: NOW - 600_000 },
  ]
  const files: Record<string, string> = {
    [`${HOME}/sessions/f1f1-panel.json`]: JSON.stringify({
      session_id: 'f1f1-panel',
      project: 'myapp',
      status: 'waiting',
      waiting_since: ago(2),
      last_activity_at: ago(2),
      panel_mode: true,
      request: { id: 'req-q2', kind: 'question', questions: [{ question: 'Which file?', options: ['a.py', 'b.py'] }], held_until: HELD },
    }),
    [`${HOME}/sessions/f3f3-panel.json`]: JSON.stringify({
      session_id: 'f3f3-panel',
      project: 'myapp',
      status: 'waiting',
      waiting_since: ago(1),
      last_activity_at: ago(1),
      panel_mode: true,
      request: { id: 'req-a3', kind: 'approval', action: 'Bash: git push', held_until: HELD },
    }),
    [`${HOME}/sessions/f2f2f2f2-bg.json`]: JSON.stringify({
      session_id: 'f2f2f2f2-bg',
      project: 'myapp',
      status: 'waiting',
      waiting_since: ago(3),
      last_activity_at: ago(3),
      panel_mode: false,
      request: { id: 'req-a2', kind: 'approval', action: 'Bash: rm -rf build', why: 'clean build' },
    }),
  }
  on('env.get', (_$, e) => ({ value: ({ HOME: '/home/me', FLEET_LANG: 'bg' } as Record<string, string | undefined>)[e.name] }))
  on('process.run', (_, e) => {
    const stdout = e.argv[1] === 'agents' ? JSON.stringify(agents) : ''

    return { value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('session.id', () => ({ value: 'aaaa1111-self' }))
  on('session.surfaces', () => ({ value: ['terminal', 'mobile'] }))
  on('fs.list', (_, e) => ({
    value: Object.keys(files)
      .filter(path => path.startsWith(`${e.path}/`))
      .map(path => ({ name: path.slice(e.path.length + 1), kind: 'file' as const, size: 1, mtimeMs: NOW, isLink: false })),
  }))
  on('fs.read', (_, e) => ({ value: files[e.path] ?? '' }))
  on('fs.exists', (_, e) => ({ value: e.path in files || Object.keys(files).some(path => path.startsWith(`${e.path}/`)) }))
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('ui.open', () => ({ value: { isPlaced: false, reason: 'mobile places nothing' } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const presentation = { isFullscreen: false, columns: 80 }
  const listed = await $.command.run({ command: 'fleet', args: '', origin: { kind: 'bridge' }, presentation })
  expect(listed.text).toContain('[myapp] asks-panel · чака 2 мин')
  expect(listed.text).toContain('  Which file?\n    1) a.py\n    2) b.py\n  Искане req-q2: /fleet-answer req-q2 <отговор>')
  expect(listed.text).toContain('  Иска: Bash: rm -rf build\n  Защо: clean build\n  Реши в самата сесия (claude attach f2f2f2f2).')
  expect(listed.text).toContain('  Иска: Bash: git push\n  Искане req-a3: /fleet-deny req-a3 [указание]')
  expect(listed.text).not.toContain('req-a2')
  expect(listed.text).not.toContain('клиент:')
})

test('background sessions: the CLI gets the short id, and one started before the last boot is lost', async ($, on) => {
  const BOOT = NOW - 2 * 86_400_000
  const agents = [
    // Started after the boot and blocked: it waits for the person.
    { kind: 'background', id: 'a01cc191', sessionId: 'a01cc191-4143-457d-b2f4-00112b1fb4fa', name: 'live-bg', cwd: '/work/myapp', state: 'blocked', startedAt: BOOT + 60_000 },
    // Started before the boot: its process is gone, only the job record lists it.
    { kind: 'background', id: 'b02dd292', sessionId: 'b02dd292-5254-468e-93a5-11223c2fc5fb', name: 'old-bg', cwd: '/work/myapp', state: 'blocked', startedAt: BOOT - 22 * 86_400_000 },
  ]
  const ran: string[] = []
  const env: Record<string, string> = { HOME: '/home/me', CLAUDE_CONFIG_DIR: '/home/me/.config/claude', TERM_PROGRAM: 'ghostty', FLEET_LANG: 'bg' }
  on('env.get', (_$, e) => ({ value: env[e.name] }))
  const copied: string[] = []
  on('ui.copy', (_, e) => {
    copied.push(e.text)

    return { value: { isCopied: true } }
  })
  on('process.run', (_, e) => {
    ran.push(e.argv.join(' '))
    const stdout = e.argv[1] === 'agents' ? JSON.stringify(agents) : e.argv[0] === 'uname' ? 'Linux\n' : 'line one\n'

    return { value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('session.id', () => ({ value: 'aaaa1111-self' }))
  const files: Record<string, string> = { '/proc/stat': `cpu  1 2 3\nbtime ${BOOT / 1000}\nprocesses 9\n` }
  on('fs.read', (_, e) => ({ value: files[e.path] ?? '' }))
  on('fs.exists', (_, e) => ({ value: e.path in files }))
  on('fs.list', () => ({ value: [] }))
  on('fs.write', (_, e) => {
    files[e.path] = e.text

    return { value: undefined }
  })
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('ui.toast', () => ({ value: undefined }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /^⏳1 ✓1$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '✓ Приключили' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '◐ чака ТЕБ · вход' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Отвори я с: claude attach a01cc191$/ })).toBeDefined()

  // The lost session: its own label, how to deal with it, no stop or log, and it can be hidden.
  expect(await ui.find({ type: 'Text', text: '✗ изгубена' })).toBeDefined()
  await ui.press({ key: 'b02dd292-5254-468e-93a5-11223c2fc5fb:more' })
  // CLAUDE_CONFIG_DIR moves the job records; under HOME the card writes it with `~`.
  expect(await ui.find({ type: 'Text', text: /claude attach b02dd292 · записът: ~\/\.config\/claude\/jobs\/b02dd292/ })).toBeDefined()
  // Its conversation: the command to copy, and a new Ghostty window on Linux that outlives the call.
  await ui.press({ key: 'b02dd292-5254-468e-93a5-11223c2fc5fb:copy' })
  expect(copied).toEqual(["cd '/work/myapp' && claude attach b02dd292"])
  await ui.press({ key: 'b02dd292-5254-468e-93a5-11223c2fc5fb:open' })
  expect(ran).toContain('setsid -f ghostty --working-directory=/work/myapp -e claude attach b02dd292')
  expect(await ui.find({ type: 'Button', key: 'b02dd292-5254-468e-93a5-11223c2fc5fb:stop' })).toBeUndefined()
  expect(await ui.find({ type: 'Button', key: 'b02dd292-5254-468e-93a5-11223c2fc5fb:log' })).toBeUndefined()
  await ui.press({ key: 'b02dd292-5254-468e-93a5-11223c2fc5fb:hide' })
  expect(await ui.find({ type: 'Text', text: '1 скрити' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '✗ изгубена' })).toBeUndefined()

  // stop and logs name the session by the short id; the full session id matches nothing in the CLI.
  await ui.press({ key: 'a01cc191-4143-457d-b2f4-00112b1fb4fa:more' })
  await ui.press({ key: 'a01cc191-4143-457d-b2f4-00112b1fb4fa:log' })
  await ui.press({ key: 'a01cc191-4143-457d-b2f4-00112b1fb4fa:stop' })
  expect(ran).toContain('claude logs a01cc191')
  expect(ran).toContain('claude stop a01cc191')

  await ui.unmount()
})

// A world for the tests below: files in memory (with versions for `ifVersion`), `claude agents` answered by `agents`.
const world = (
  on: On,
  files: Record<string, string>,
  agents: () => Promise<{ exitCode: number; stdout: string; stderr: string }>,
  env: Record<string, string> = {},
  // Any other command (git, gh); unanswered, it exits 0 with no output.
  run?: (
    argv: readonly string[],
    cwd?: string,
  ) => { exitCode: number; stdout: string; stderr: string } | undefined | Promise<{ exitCode: number; stdout: string; stderr: string }>,
  // Runs before each file write; it may hold the write open or throw to fail it.
  beforeWrite?: (path: string) => void | Promise<void>,
) => {
  const versions: Record<string, number> = {}
  const calls: string[][] = []
  const toasts: string[] = []
  for (const path of Object.keys(files)) versions[path] = 1
  on('env.get', (_$, e) => ({
    value: ({ HOME: '/home/me', FLEET_LANG: 'bg', ...env } as Record<string, string | undefined>)[e.name],
  }))
  on('process.run', async (_, e) => {
    calls.push([...e.argv])
    const done =
      e.argv[1] === 'agents' ? await agents() : ((await run?.(e.argv, e.init?.cwd)) ?? { exitCode: 0, stdout: '', stderr: '' })

    return { value: { ...done, isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('session.id', () => ({ value: 'aaaa1111-self' }))
  on('session.surfaces', () => ({ value: ['terminal'] }))
  on('fs.list', (_, e) => ({
    value: Object.keys(files)
      .filter(path => path.startsWith(`${e.path}/`) && !path.slice(e.path.length + 1).includes('/'))
      .map(path => ({ name: path.slice(e.path.length + 1), kind: 'file' as const, size: 1, mtimeMs: NOW, isLink: false })),
  }))
  on('fs.read', (_, e) => ({ value: files[e.path] ?? '' }))
  on('fs.exists', (_, e) => ({ value: e.path in files || Object.keys(files).some(path => path.startsWith(`${e.path}/`)) }))
  on('fs.stat', (_, e) => {
    if (!(e.path in files)) throw new Error(`stat ${e.path} failed: ENOENT`)

    return { value: { kind: 'file' as const, size: files[e.path]?.length ?? 0, mtimeMs: NOW, isLink: false, version: versions[e.path] ?? 1 } }
  })
  on('fs.write', async (_, e) => {
    await beforeWrite?.(e.path)
    // The condition comes on the event itself (0: only while absent), and the answer then carries the version.
    const { ifVersion } = e as { ifVersion?: number }
    if (ifVersion !== undefined) {
      const now = e.path in files ? (versions[e.path] ?? 1) : 0
      if (now !== ifVersion) return { value: { isSet: false, version: now } }
    }
    files[e.path] = e.text
    versions[e.path] = (versions[e.path] ?? 0) + 1

    return { value: ifVersion !== undefined ? { isSet: true, version: versions[e.path] ?? 1 } : undefined }
  })
  on('fs.remove', (_, e) => {
    const { ifVersion } = e as { ifVersion?: number }
    if (ifVersion !== undefined && (e.path in files ? (versions[e.path] ?? 1) : 0) !== ifVersion) {
      return { value: { isDeleted: false, version: e.path in files ? (versions[e.path] ?? 1) : 0 } }
    }
    delete files[e.path]
    delete versions[e.path]

    return { value: ifVersion !== undefined ? { isDeleted: true, version: 0 } : undefined }
  })
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('ui.toast', (_, e) => {
    toasts.push(e.text)

    return { value: undefined }
  })
  on('ui.open', () => ({ value: { isPlaced: false, reason: 'test' } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))

  return { calls, versions, toasts }
}

const BAND = { plugin: 'fleet-board', component: 'AbovePrompt', requestId: 'band' } as const
const BAND_PROPS = { hasSurvey: false, isCollapsed: false, isWorking: false, maxRows: 3, bodyColumns: 120, scroll: { offset: 0, bodyRows: 3 }, view: {} }
const presentation = { isFullscreen: false, columns: 80 }
// Opens the cards of these sessions in a mounted pane (⋯): the details below the header are on opened cards only.
const openCards = async (ui: { press(target: { key: string }): Promise<void> }, ids: string[]) => {
  for (const id of ids) await ui.press({ key: `${id}:more` })
}
const GIT_IDS = ['aaaa1111-self', 'g-a', 'g-b', 'g-x']

test('a failed read keeps the last good board, marked stale, and never shows fewer sessions waiting', async ($, on) => {
  const files: Record<string, string> = {}
  for (const [name, body] of Object.entries(SESSIONS)) files[`${HOME}/sessions/${name}`] = JSON.stringify(body)
  let fails: 'no' | 'exit' | 'throw' = 'no'
  const clock = mock.clock(on, { now: NOW })
  world(on, files, async () => {
    if (fails === 'throw') throw new Error('spawn claude ENOENT')

    return fails === 'exit' ? { exitCode: 1, stdout: '', stderr: 'agents: daemon not reachable' } : { exitCode: 0, stdout: JSON.stringify(AGENTS), stderr: '' }
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const good = /^⏳4 ▶1$/

  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: good })).toBeDefined()
  await ui.unmount()

  fails = 'exit'
  await clock.advance(10 * 60_000)
  const pane = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await pane.find({ type: 'Text', text: good })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: 'остаряло от 12:45 · claude agents --json: agents: daemon not reachable' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: 'обновено 12:45' })).toBeDefined()
  await pane.unmount()
  const band = await $.ui.mount({ ...BAND, surface: 'terminal', props: BAND_PROPS })
  expect(await band.find({ type: 'Text', text: /^Fleet: 3 чакат теб · 1 заседнали · 1 работят · остаряло от 12:45 · claude agents/ })).toBeDefined()
  await band.unmount()

  // A refresh that throws does the same, and the time stays that of the last good read.
  fails = 'throw'
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(listed.text).toMatch(/^Fleet: ⏳4 ▶1 \(остаряло от 12:45 · .+\)\n/)
  expect(listed.text).toContain('[myapp] app-40')

  // The next good read clears it.
  fails = 'no'
  await clock.advance(5000)
  const back = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await back.find({ type: 'Text', text: /^остаряло/ })).toBeUndefined()
  await back.unmount()
})

test('one refresh at a time: the poll skips while `claude agents` runs, and an older read never lands last', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const files: Record<string, string> = {}
  let slow = false
  let reads = 0
  const { calls } = world(on, files, async () => {
    reads += 1
    // The first slow read sees the old list; anything read after it sees the new one.
    const list = slow && reads === 2 ? [AGENTS[0]] : AGENTS.slice(0, 2)
    if (slow && reads === 2) await clock.sleep(9000)

    return { exitCode: 0, stdout: JSON.stringify(list), stderr: '' }
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const agentsCalls = () => calls.filter(argv => argv[1] === 'agents').length
  expect(agentsCalls()).toBe(1)

  slow = true
  await clock.advance(5000)
  expect(agentsCalls()).toBe(2)
  // The next tick comes while that read still runs: it starts none.
  await clock.advance(5000)
  expect(agentsCalls()).toBe(2)
  // /fleet asks meanwhile: its read runs after the slow one, and its answer is the one kept.
  const asked = $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  await clock.advance(4500)
  const listed = await asked
  expect(agentsCalls()).toBe(3)
  expect(listed.text).toContain('app-40')
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /app-40/ })).toBeDefined()
  await ui.unmount()
})

test('while the pane is open the poll touches pane-alive every 20 s, so a hook in panel mode may wait for it', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const files: Record<string, string> = {}
  let isOpen = false
  world(on, files, async () => ({ exitCode: 0, stdout: '[]', stderr: '' }))
  on('ui.panes', () => ({
    value: isOpen ? [{ id: 'fleet-board', title: 'Fleet', isShown: true, isFocused: false, isPlaced: true }] : [],
  }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const beat = `${HOME}/pane-alive`
  await clock.advance(5000)
  expect(files[beat]).toBeUndefined()
  isOpen = true
  await clock.advance(5000)
  expect(files[beat]).toBe(`${NOW + 10_000}\n`)
  // Not again within 20 s of the last beat.
  await clock.advance(15_000)
  expect(files[beat]).toBe(`${NOW + 10_000}\n`)
  await clock.advance(5000)
  expect(files[beat]).toBe(`${NOW + 30_000}\n`)
  // A closed pane stops it: the file ages, and the hook stops waiting a minute later.
  isOpen = false
  await clock.advance(60_000)
  expect(files[beat]).toBe(`${NOW + 30_000}\n`)
})

test('the mod writes each tool step into the session state, secrets masked, at the version it read', async ($, on) => {
  const path = `${HOME}/sessions/aaaa1111-self.json`
  const files: Record<string, string> = {
    [path]: JSON.stringify({
      session_id: 'aaaa1111-self',
      project: 'temp',
      status: 'waiting',
      reason: 'approval',
      waiting_since: ago(1),
      request: { id: 'r1', kind: 'approval', action: 'Bash: ls' },
      steps: ['prompt: go'],
      started_at: ago(5),
    }),
    [`${HOME}/panel/aaaa1111-self`]: 'on\n',
  }
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  const { versions } = world(on, files, async () => ({ exitCode: 0, stdout: '[]', stderr: '' }))
  let isRacing = false
  on('tool.call', (_, e) => {
    // The hook's own write lands between the mod's read and its write: the mod reads again.
    if (isRacing) {
      files[path] = JSON.stringify({ ...JSON.parse(files[path] ?? '{}'), started_at: 'by the hook' })
      versions[path] = (versions[path] ?? 1) + 1
    }

    return { result: { tool: e.tool }, text: 'ok' }
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  await $.tool.call({ tool: 'Bash', command: 'curl -H "Authorization: Bearer abcdef1234567890xyz" https://x' })
  let state = JSON.parse(files[path] ?? '{}')
  expect(state).toMatchObject({
    status: 'working',
    request: null,
    waiting_since: null,
    reason: null,
    panel_mode: true,
    last_step: 'Bash: curl -H "Authorization: Bearer ***" https://x',
    steps: ['prompt: go', 'Bash: curl -H "Authorization: Bearer ***" https://x'],
    last_activity_at: new Date(NOW).toISOString(),
  })
  expect(files[path]).not.toContain('abcdef1234567890xyz')

  isRacing = true
  await $.tool.call({ tool: 'Read', file_path: '/work/.env' })
  isRacing = false
  state = JSON.parse(files[path] ?? '{}')
  expect(state.started_at).toBe('by the hook')
  expect(state.last_step).toBe('Read: /work/.env')

  for (let i = 0; i < 10; i++) await $.tool.call({ tool: 'Bash', command: `echo password=hunter${i}` })
  state = JSON.parse(files[path] ?? '{}')
  expect(state.steps.length).toBe(8)
  expect(state.last_step).toBe('Bash: echo password=***')

  // A session whose hook has not written its file yet is left to the hook.
  delete files[path]
  await $.tool.call({ tool: 'Bash', command: 'ls' })
  expect(files[path]).toBeUndefined()
})

test("a subagent's tool call marks activity but leaves the main conversation's steps, wait and error alone", async ($, on) => {
  const path = `${HOME}/sessions/aaaa1111-self.json`
  const waiting = {
    session_id: 'aaaa1111-self',
    status: 'waiting',
    waiting_for: 'user',
    reason: 'approval',
    waiting_since: ago(2),
    last_step: 'Edit: a.py',
    steps: ['Edit: a.py'],
    request: { id: 'r1', kind: 'approval', action: 'Bash: git push' },
  }
  const files: Record<string, string> = { [path]: JSON.stringify(waiting) }
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: '[]', stderr: '' }))
  on('tool.call', (_, e) => ({ result: { tool: e.tool }, text: 'ok' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  await $.tool.call({ tool: 'Read', file_path: '/work/b.py', agentId: 'sub-1' })
  let state = JSON.parse(files[path] ?? '{}')
  expect(state).toMatchObject({
    status: 'waiting',
    waiting_for: 'user',
    reason: 'approval',
    waiting_since: ago(2),
    request: { id: 'r1' },
    last_step: 'Edit: a.py',
    steps: ['Edit: a.py'],
    last_activity_at: new Date(NOW).toISOString(),
  })

  files[path] = JSON.stringify({ ...waiting, status: 'error', request: null, failure: { kind: 'limit', until: '15:00' } })
  await $.tool.call({ tool: 'Bash', command: 'ls', agentId: 'compact-fork' })
  state = JSON.parse(files[path] ?? '{}')
  expect(state.status).toBe('error')
  expect(state.failure).toEqual({ kind: 'limit', until: '15:00' })
})

test('the mod masks the same secrets as the hook and keeps ordinary text', async ($, on) => {
  const path = `${HOME}/sessions/aaaa1111-self.json`
  const files: Record<string, string> = { [path]: JSON.stringify({ session_id: 'aaaa1111-self', status: 'working' }) }
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: '[]', stderr: '' }))
  on('tool.call', (_, e) => ({ result: { tool: e.tool }, text: 'ok' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const cases: Record<string, string> = {
    'psql postgresql://app:S3cretPass@db.local/app': 'psql postgresql://app:***@db.local/app',  // allow-secret
    'curl -u admin:hunter2 https://x': 'curl -u admin:*** https://x',
    'mysql -h db -u root -psecretpw app': 'mysql -h db -u root -p*** app',
    'curl -H "Authorization: Basic dXNlcjpwYXNz" x': 'curl -H "Authorization: Basic ***" x',
    'echo Basic validation for the import form': 'echo Basic validation for the import form',
    'PYTHONPATH=/work/agent-pack/plugins/fleet-board/scripts/long python3 x.py':
      'PYTHONPATH=/work/agent-pack/plugins/fleet-board/scripts/long python3 x.py',
    'hf run --tokenizer=fast model': 'hf run --tokenizer=fast model',
    'git push -u origin main': 'git push -u origin main',
  }
  for (const [command, expected] of Object.entries(cases)) {
    await $.tool.call({ tool: 'Bash', command })
    expect(JSON.parse(files[path] ?? '{}').last_step).toBe(`Bash: ${expected}`)
  }
})

test('a session stopped on an API error shows why, ranked with the failed ones', async ($, on) => {
  const agents = [
    { kind: 'interactive', sessionId: 'e1-limit', name: 'limited', cwd: '/work/myapp', status: 'idle', startedAt: NOW - 600_000 },
    { kind: 'interactive', sessionId: 'e2-auth', name: 'signed-out', cwd: '/work/myapp', status: 'idle', startedAt: NOW - 600_000 },
    { kind: 'interactive', sessionId: 'e3-api', name: 'broken', cwd: '/work/myapp', status: 'idle', startedAt: NOW - 600_000 },
  ]
  const failed = (id: string, failure: Record<string, string>) =>
    JSON.stringify({ session_id: id, project: 'myapp', status: 'error', last_activity_at: ago(3), waiting_since: ago(3), failure })
  const files: Record<string, string> = {
    [`${HOME}/sessions/e1-limit.json`]: failed('e1-limit', { kind: 'limit', error: 'rate_limit', until: '15:00', text: "You've hit your limit · resets 3pm" }),
    [`${HOME}/sessions/e2-auth.json`]: failed('e2-auth', { kind: 'auth', error: 'authentication_failed', until: '', text: '' }),
    [`${HOME}/sessions/e3-api.json`]: failed('e3-api', { kind: 'api', error: 'server_error', until: '', text: 'API Error: 500' }),
  }
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(agents), stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  // Listed with those waiting for the person, where they are seen first; the error itself on the opened card.
  expect(await ui.find({ type: 'Text', text: /^⏳3$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '⏸ usage limit до 15:00' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '✗ logged out' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '✗ API грешка' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: 'Грешка: server_error · API Error: 500' })).toBeUndefined()
  await ui.press({ key: 'e3-api:more' })
  expect(await ui.find({ type: 'Text', text: 'Грешка: server_error · API Error: 500' })).toBeDefined()
  // The session still runs: no command to resume it.
  expect(await ui.find({ type: 'Button', key: 'e3-api:copy' })).toBeUndefined()
  await ui.unmount()
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(listed.text).toContain('⏸ usage limit до 15:00  [myapp] limited')
  expect(listed.text).toContain("  Грешка: rate_limit · You've hit your limit · resets 3pm")
})

test("a session's subagents: recorded from spawn and report, shown on its card and in the text panel", async ($, on) => {
  let now = NOW
  const clock = { advance: async (ms: number) => void (now += ms) }
  on('clock.now', () => ({ value: now }))
  on('clock.every', () => ({ value: undefined }))
  const files: Record<string, string> = {
    [`${HOME}/sessions/aaaa1111-self.json`]: JSON.stringify({ session_id: 'aaaa1111-self', project: 'temp', status: 'working', last_activity_at: ago(0) }),
  }
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify([AGENTS[0]]), stderr: '' }))
  let next = 0
  on('agent.spawn', () => ({ model: 'opus', agentId: `ag-${++next}` }))
  on('agent.report', (_, e) => ({ text: e.text }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const provider = { plugin: 'engine', tier: 'core' } as const
  const spawn = (description: string, subagentType: string) =>
    $.agent.spawn({ prompt: description, description, subagentType, tool_use_id: 'tu', provider, parentModel: 'opus', background: false, fork: false })

  const first = await spawn('Find the export code', 'Explore')
  expect(first.agentId).toBe('ag-1')
  await spawn('Review the diff', 'reviewer')
  await spawn('Pick a schema', 'general-purpose')
  await clock.advance(3 * 60_000)
  const report = await $.agent.report({ agentId: 'ag-1', subagentType: 'Explore', provider, status: 'completed', text: 'found in a.py' })
  expect(report.text).toBe('found in a.py')
  await $.agent.report({ agentId: 'ag-3', subagentType: 'general-purpose', provider, status: 'completed', text: 'NEEDS_DECISION: A or B?' })
  await clock.advance(9 * 60_000)

  const record = JSON.parse(files[`${HOME}/subagents/aaaa1111-self.json`] ?? '{}')
  expect(record.session_id).toBe('aaaa1111-self')
  expect(record.agents.map((one: { id: string }) => one.id)).toEqual(['ag-1', 'ag-2', 'ag-3'])

  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  // Collapsed: the counters beside the name and only the running subagent, with its status and time.
  expect(await ui.find({ type: 'Text', text: ' ▶1 ✋1 ✓1' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '  ▸ Review the diff · работи · 12 мин' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: 'Subagents: 1 работят · 2 готови' })).toBeUndefined()
  await ui.press({ key: 'aaaa1111-self:more' })
  expect(await ui.find({ type: 'Text', text: /▸ Review the diff/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: 'Subagents: 1 работят · 2 готови' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '  ● Review the diff' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '    reviewer · от 12:45 · работи 12 мин' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '  ✓ Find the export code' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '    Explore · работи 3 мин · готов 12:48 (преди 9 мин)' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '  ◐ Pick a schema · чака решение' })).toBeDefined()
  expect(await ui.find({ type: 'Button', key: 'ag-2:stop' })).toBeUndefined()
  await ui.unmount()
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  // Running first, then those waiting for a decision, then the finished ones.
  expect(listed.text).toContain('[temp] manager · активност преди 12 мин  ▶1 ✋1 ✓1')
  expect(listed.text).toContain(
    [
      '  Subagents: 1 работят · 2 готови',
      '    ● Review the diff',
      '      reviewer · от 12:45 · работи 12 мин',
      '    ◐ Pick a schema · чака решение',
      '      general-purpose · работи 3 мин · готов 12:48 (преди 9 мин)',
      '    ✓ Find the export code',
      '      Explore · работи 3 мин · готов 12:48 (преди 9 мин)',
    ].join('\n'),
  )

  // NEEDS_DECISION counts only at the start of a line, and a later report of the same subagent sets it anew.
  await $.agent.report({ agentId: 'ag-3', subagentType: 'general-purpose', provider, status: 'completed', text: 'Decided: A.\nNo NEEDS_DECISION left.' })
  await $.agent.report({ agentId: 'ag-1', subagentType: 'Explore', provider, status: 'completed', text: 'Summary\nSTATUS: NEEDS_DECISION\nA or B?' })
  const flags = JSON.parse(files[`${HOME}/subagents/aaaa1111-self.json`] ?? '{}').agents.map((one: { needsDecision: boolean }) => one.needsDecision)
  expect(flags).toEqual([true, false, false])

  // A finished subagent leaves after a few hours; a running one stays.
  await clock.advance(4 * 60 * 60_000)
  const later = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(later.text).toContain('  Subagents: 1 работят · 0 готови\n    ● Review the diff')

  // Without its state file the session records no subagents, and an old record of a session that is gone leaves.
  files[`${HOME}/subagents/gone-session.json`] = JSON.stringify({ session_id: 'gone-session', agents: [] })
  delete files[`${HOME}/sessions/aaaa1111-self.json`]
  delete files[`${HOME}/subagents/aaaa1111-self.json`]
  await spawn('Late one', 'Explore')
  expect(files[`${HOME}/subagents/aaaa1111-self.json`]).toBeUndefined()
  await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(files[`${HOME}/subagents/gone-session.json`]).toBeUndefined()
})

test('an idle session with no activity for 2 h is inactive, and the panel closes it only after a second press', async ($, on) => {
  const old = { kind: 'interactive', sessionId: 'ffff6666-old', name: 'app-6c', cwd: '/work/myapp', status: 'idle', pid: 4242, startedAt: NOW - 5 * 60 * 60_000 }
  const files: Record<string, string> = {
    [`${HOME}/sessions/ffff6666-old.json`]: JSON.stringify({ session_id: 'ffff6666-old', project: 'myapp', status: 'idle', last_activity_at: ago(180) }),
    '/proc/4242/cmdline': 'claude\0--resume',
  }
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  const { calls, toasts } = world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify([AGENTS[0], old]), stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(listed.text).toMatch(/^Fleet: ▶1 💤1 /)
  expect(listed.text).toContain('💤 Неактивни')
  expect(listed.text).toContain('○ неактивна 3 ч 0 мин  [myapp] app-6c')
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  // This session is never offered; another one on its opened card.
  await ui.press({ key: 'aaaa1111-self:more' })
  expect(await ui.find({ type: 'Button', key: 'aaaa1111-self:close' })).toBeUndefined()
  expect(await ui.find({ type: 'Button', key: 'ffff6666-old:close' })).toBeUndefined()
  await ui.press({ key: 'ffff6666-old:more' })
  await ui.press({ key: 'ffff6666-old:close' })
  expect(await ui.find({ type: 'Text', text: /^Затваряне: процесът \(4242\) получава SIGTERM\. Разговорът остава: claude --resume ffff6666-old$/ })).toBeDefined()
  expect(calls.some(argv => argv[0] === 'kill')).toBe(false)
  await ui.press({ key: 'ffff6666-old:close-no' })
  expect(await ui.find({ type: 'Button', key: 'ffff6666-old:close-yes' })).toBeUndefined()

  await ui.press({ key: 'ffff6666-old:close' })
  await ui.press({ key: 'ffff6666-old:close-yes' })
  expect(calls).toContainEqual(['kill', '-TERM', '4242'])
  expect(toasts).toContain('app-6c: затворена. Разговорът: claude --resume ffff6666-old')

  // A pid that is no claude process any more is left alone.
  files['/proc/4242/cmdline'] = 'vim\0notes.txt'
  const before = calls.length
  await ui.press({ key: 'ffff6666-old:close' })
  await ui.press({ key: 'ffff6666-old:close-yes' })
  expect(calls.slice(before).some(argv => argv[0] === 'kill')).toBe(false)
  expect(toasts).toContain('app-6c: процесът вече го няма или е друг; нищо не е затворено.')
  await ui.unmount()
})

const PROVIDER = { plugin: 'engine', tier: 'core' } as const

// A session with a state file and `claude agents` listing it, whose subagents are spawned by `spawn`.
const subagentWorld = (on: On, env: Record<string, string> = {}) => {
  const files: Record<string, string> = {
    [`${HOME}/sessions/aaaa1111-self.json`]: JSON.stringify({ session_id: 'aaaa1111-self', project: 'temp', status: 'working', last_activity_at: ago(0) }),
  }
  const made = world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify([AGENTS[0]]), stderr: '' }), env)
  let count = 0
  on('agent.spawn', () => ({ model: 'opus', agentId: `ag-${++count}` }))
  on('agent.report', (_, e) => ({ text: e.text }))
  on('tool.call', (_, e) => ({ result: { tool: e.tool }, text: 'ok' }))

  return { files, ...made }
}

const spawnOf = ($: Engine) => (description: string) =>
  $.agent.spawn({ prompt: description, description, subagentType: 'general-purpose', tool_use_id: 'tu', provider: PROVIDER, parentModel: 'opus', background: true, fork: false })

test("a subagent's rows show its current step, written at most every few seconds and cut to the card, and its own steps", async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const { files } = subagentWorld(on)
  const record = () => JSON.parse(files[`${HOME}/subagents/aaaa1111-self.json`] ?? '{}').agents as { id: string; lastStep: string; lastStepAt: number | null }[]
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const spawn = spawnOf($)
  await spawn('Line A: optimizer P-5')
  await spawn('Line B: docs')

  await $.tool.call({ tool: 'Bash', command: 'flock /tmp/x uv run pytest -q --token=abcdef1234567890', agentId: 'ag-1' })
  expect(record()[0]).toMatchObject({ id: 'ag-1', lastStep: 'Bash: flock /tmp/x uv run pytest -q --token=***', lastStepAt: NOW })
  expect(files[`${HOME}/subagents/aaaa1111-self.json`]).not.toContain('abcdef1234567890')

  // Another subagent's first call is written; a second call within the throttle is held, and the poll writes it (a
  // write for any subagent takes every held step with it).
  await clock.advance(1000)
  await $.tool.call({ tool: 'Read', file_path: '/work/b.py', agentId: 'ag-2' })
  await $.tool.call({ tool: 'Read', file_path: '/work/a.py', agentId: 'ag-1' })
  expect(record()[0]?.lastStep).toBe('Bash: flock /tmp/x uv run pytest -q --token=***')
  expect(record()[1]?.lastStep).toBe('Read: /work/b.py')
  await clock.advance(5000)
  expect(record()[0]).toMatchObject({ lastStep: 'Read: /work/a.py', lastStepAt: NOW + 1000 })

  // A loop that is no recorded subagent (the engine's compaction fork) writes nothing to the record.
  const before = files[`${HOME}/subagents/aaaa1111-self.json`]
  await $.tool.call({ tool: 'Bash', command: 'ls', agentId: 'compact-fork' })
  expect(files[`${HOME}/subagents/aaaa1111-self.json`]).toBe(before)

  await clock.advance(3000)
  await $.tool.call({ tool: 'Bash', command: `pytest ${'backend/app/tests/test_long_module_name.py '.repeat(4)}`, agentId: 'ag-1' })
  await clock.advance(18 * 60_000)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  // Collapsed: each running subagent on one line with its current step, cut to the card.
  const mini = await ui.find({ type: 'Text', text: /^ {2}▸ Line A: optimizer P-5 · Bash: pytest/ })
  expect(mini?.text).toMatch(/…$/)
  expect(mini?.text.length).toBe(80 - 6)
  expect(await ui.find({ type: 'Text', text: '  ▸ Line B: docs · Read: /work/b.py · 18 мин' })).toBeDefined()
  await ui.press({ key: 'aaaa1111-self:more' })
  expect(await ui.find({ type: 'Text', text: '  ● Line A: optimizer P-5' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '    general-purpose · фон · от 12:45 · работи 18 мин · 3 стъпки' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^ {4}сега: Bash: pytest backend\/app\/tests\/.*…$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '    сега: Read: /work/b.py' })).toBeDefined()
  await ui.unmount()
  // The step fits the card: 80 columns less the border, padding and indent.
  const narrow = await $.ui.mount({ ...PANE, surface: 'terminal', props: { ...PANE.props, bodyColumns: 60 } })
  const fitted = await narrow.find({ type: 'Text', text: /сега: Bash/ })
  expect(fitted?.text).toMatch(/^ {4}сега: Bash: pyt.*…$/)
  expect(fitted?.text.length).toBe(2 + 60 - 6)
  await narrow.unmount()
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  const lineA = listed.text?.split('\n').find(line => line.includes('сега: Bash')) ?? ''
  expect(lineA).toMatch(/^ {6}сега: Bash: pytest .*…$/)
  expect(lineA.length).toBeLessThanOrEqual(104)
  // The record keeps each subagent's own last steps and count; an opened card lists them under its name, apart from
  // the main conversation's.
  expect(record()[0]).toMatchObject({ stepCount: 3, steps: ['Bash: flock /tmp/x uv run pytest -q --token=***', 'Read: /work/a.py', expect.stringMatching(/^Bash: pytest /)] })
  const opened = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await opened.find({ type: 'Text', text: 'стъпки на subagent «Line A: optimizer P-5»:' })).toBeDefined()
  expect(await opened.find({ type: 'Text', text: 'стъпки на subagent «Line B: docs»:' })).toBeDefined()
  expect(await opened.find({ type: 'Text', text: '  – Read: /work/a.py' })).toBeDefined()
  await opened.unmount()

  // A finished subagent has no current step.
  await $.agent.report({ agentId: 'ag-1', subagentType: 'general-purpose', provider: PROVIDER, status: 'completed', text: 'done' })
  expect(record()[0]).toMatchObject({ lastStep: '', lastStepAt: null })
})

test('a card lists every subagent: running, then waiting, then finished, each with its facts', async ($, on) => {
  let now = NOW
  on('clock.now', () => ({ value: now }))
  on('clock.every', () => ({ value: undefined }))
  subagentWorld(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const spawn = spawnOf($)
  for (const name of ['d1', 'd2', 'd3', 'd4', 'd5', 'ask', 'run']) await spawn(name)
  for (const [index, id] of ['ag-1', 'ag-2', 'ag-3', 'ag-4', 'ag-5'].entries()) {
    now += 60_000
    await $.agent.report({ agentId: id, subagentType: 'general-purpose', provider: PROVIDER, status: index === 4 ? 'failed' : 'completed', text: 'ok' })
  }
  await $.agent.report({ agentId: 'ag-6', subagentType: 'general-purpose', provider: PROVIDER, status: 'completed', text: 'NEEDS_DECISION: A or B?' })
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(listed.text).toContain(
    [
      '  Subagents: 1 работят · 6 готови',
      '    ● run',
      '      general-purpose · фон · от 12:45 · работи 5 мин',
      '    ◐ ask · чака решение',
      '      general-purpose · фон · работи 5 мин · готов 12:50 (преди 0 мин)',
      '    ✗ d5',
      '      general-purpose · фон · работи 5 мин · грешка 12:50 (преди 0 мин)',
      '    ✓ d4',
      '      general-purpose · фон · работи 4 мин · готов 12:49 (преди 1 мин)',
      '    ✓ d3',
      '      general-purpose · фон · работи 3 мин · готов 12:48 (преди 2 мин)',
      '    ✓ d2',
      '      general-purpose · фон · работи 2 мин · готов 12:47 (преди 3 мин)',
      '    ✓ d1',
    ].join('\n'),
  )
  // The counters: running, waiting for a decision, done, failed or stopped.
  expect(listed.text).toContain('▶1 ✋1 ✓4 ✗1')
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    if (surface === 'terminal') await ui.press({ key: 'aaaa1111-self:more' })
    expect(await ui.find({ type: 'Text', text: '  ✓ d1' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /^\+\d+ готови$/ })).toBeUndefined()
    await ui.unmount()
  }
})

test('the band counts running and waiting subagents of the sessions on the board, and says nothing without', async ($, on) => {
  const files: Record<string, string> = {}
  for (const [name, body] of Object.entries(SESSIONS)) files[`${HOME}/sessions/${name}`] = JSON.stringify(body)
  const agent = (id: string, extra: Record<string, unknown> = {}) => ({ id, description: id, type: 'Explore', startedAt: NOW - 60_000, doneAt: null, status: '', needsDecision: false, ...extra })
  files[`${HOME}/subagents/bbbb2222-app.json`] = JSON.stringify({
    session_id: 'bbbb2222-app',
    agents: [agent('r1'), agent('r2'), agent('done', { doneAt: NOW - 1000, status: 'completed' })],
  })
  files[`${HOME}/subagents/eeee5555-stuck.json`] = JSON.stringify({
    session_id: 'eeee5555-stuck',
    agents: [agent('r3'), agent('ask', { doneAt: NOW - 1000, status: 'completed', needsDecision: true })],
  })
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(AGENTS), stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const band = await $.ui.mount({ ...BAND, surface: 'terminal', props: BAND_PROPS })
  expect(await band.find({ type: 'Text', text: /^Fleet: .* работят · subagents 3● 1◐$/ })).toBeDefined()
  await band.unmount()

  // Only running ones: no ◐ part; none running or waiting: no subagents part at all.
  files[`${HOME}/subagents/eeee5555-stuck.json`] = JSON.stringify({ session_id: 'eeee5555-stuck', agents: [] })
  await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  const running = await $.ui.mount({ ...BAND, surface: 'terminal', props: BAND_PROPS })
  expect(await running.find({ type: 'Text', text: /· subagents 2●$/ })).toBeDefined()
  await running.unmount()
  files[`${HOME}/subagents/bbbb2222-app.json`] = JSON.stringify({ session_id: 'bbbb2222-app', agents: [agent('done', { doneAt: NOW - 1000, status: 'completed' })] })
  await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  const none = await $.ui.mount({ ...BAND, surface: 'terminal', props: BAND_PROPS })
  expect(await none.find({ type: 'Text', text: /^Fleet: / })).toBeDefined()
  expect(await none.find({ type: 'Text', text: /subagents/ })).toBeUndefined()
  await none.unmount()
})

test('subagent notifications are off by default, and other sessions never raise them', async ($, on) => {
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  const { files, toasts } = subagentWorld(on)
  const notified: string[] = []
  on('ui.notify', (_, e) => {
    notified.push(e.text)

    return { value: { isSent: true as const, channel: 'ghostty' as const } }
  })
  files[`${HOME}/subagents/bbbb2222-app.json`] = JSON.stringify({
    session_id: 'bbbb2222-app',
    agents: [{ id: 'x', description: 'other', type: 'Explore', startedAt: NOW - 60_000, doneAt: NOW, status: 'completed', needsDecision: true }],
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await spawnOf($)('Find the export code')
  await $.agent.report({ agentId: 'ag-1', subagentType: 'general-purpose', provider: PROVIDER, status: 'completed', text: 'NEEDS_DECISION: A?' })
  await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(toasts).toEqual([])
  expect(notified).toEqual([])
})

test('subagentNotify toast: the spawning session says when its subagent is done or wants a decision', { options: { subagentNotify: 'toast' } }, async ($, on) => {
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  const { toasts } = subagentWorld(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const spawn = spawnOf($)
  await spawn('Find the export code')
  await spawn('Pick a schema')
  await spawn('Run the suite')
  await $.agent.report({ agentId: 'ag-1', subagentType: 'general-purpose', provider: PROVIDER, status: 'completed', text: 'found' })
  await $.agent.report({ agentId: 'ag-2', subagentType: 'general-purpose', provider: PROVIDER, status: 'completed', text: 'STATUS: NEEDS_DECISION\nA or B?' })
  await $.agent.report({ agentId: 'ag-3', subagentType: 'general-purpose', provider: PROVIDER, status: 'failed', text: 'boom' })
  expect(toasts).toEqual(['Subagent готов: Find the export code', 'Subagent чака решение: Pick a schema', 'Subagent грешка: Run the suite'])
})

test('subagentNotify push raises a notification, a toast where none was sent, and FLEET_SUBAGENT_NOTIFY wins', { options: { subagentNotify: 'push' } }, async ($, on) => {
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  const env: Record<string, string> = {}
  const { toasts } = subagentWorld(on, env)
  const notified: { text: string; title?: string; key?: string }[] = []
  let isSent = true
  on('ui.notify', (_, e) => {
    notified.push({ text: e.text, title: e.title, key: e.key })

    return { value: isSent ? { isSent: true as const, channel: 'ghostty' as const } : { isSent: false as const, reason: 'no-channel' as const } }
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const spawn = spawnOf($)
  await spawn('Find the export code')
  await spawn('Pick a schema')
  await spawn('Quiet one')
  await $.agent.report({ agentId: 'ag-1', subagentType: 'general-purpose', provider: PROVIDER, status: 'completed', text: 'found' })
  expect(notified).toEqual([{ text: 'Subagent готов: Find the export code', title: 'Fleet', key: 'subagent-ag-1' }])
  expect(toasts).toEqual([])

  isSent = false
  await $.agent.report({ agentId: 'ag-2', subagentType: 'general-purpose', provider: PROVIDER, status: 'completed', text: 'NEEDS_DECISION: A?' })
  expect(toasts).toEqual(['Subagent чака решение: Pick a schema'])

  env.FLEET_SUBAGENT_NOTIFY = 'off'
  await $.agent.report({ agentId: 'ag-3', subagentType: 'general-purpose', provider: PROVIDER, status: 'completed', text: 'ok' })
  expect(notified.length).toBe(2)
  expect(toasts.length).toBe(1)
})

// Claude Code's own session records, as 2.1.333 writes them (other keys left out).
const CONFIG = '/home/me/.claude'
const record = (pid: number, sessionId: string, extra: Record<string, unknown>) =>
  JSON.stringify({ pid, sessionId, cwd: '/work/myapp', startedAt: NOW - 600_000, procStart: `${pid}00`, version: '2.1.333', kind: 'interactive', entrypoint: 'cli', ...extra })
// /proc/PID/stat with its start time (field 22) after a name that holds a space and a parenthesis.
const procStat = (pid: number, start: string) => `${pid} (claude (x)) S 1 ${pid} 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 26 0 ${start} 5949521920 1`

test("Claude Code's session records: a wait the hook does not know, sessions `claude agents` lacks, dead and unknown records left out", async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const agents = [
    { ...AGENTS[0], pid: 101 },
    { ...AGENTS[1], pid: 102 },
    { kind: 'interactive', sessionId: 'r3-perm', name: 'no-plugin', cwd: '/work/myapp', status: 'busy', startedAt: NOW - 600_000, pid: 103 },
    { kind: 'interactive', sessionId: 'r8-gone', name: 'ending', cwd: '/work/myapp', status: 'idle', startedAt: NOW - 600_000, pid: 108 },
  ]
  const files: Record<string, string> = {
    // The hook's richer request wins over the record's "dialog open".
    [`${HOME}/sessions/bbbb2222-app.json`]: JSON.stringify(SESSIONS['bbbb2222-app.json']),
    '/proc/self/stat': procStat(1, '1'),
    [`${CONFIG}/sessions/101.json`]: record(101, 'aaaa1111-self', { status: 'busy' }),
    [`${CONFIG}/sessions/102.json`]: record(102, 'bbbb2222-app', { status: 'waiting', waitingFor: 'dialog open' }),
    [`${CONFIG}/sessions/103.json`]: record(103, 'r3-perm', { status: 'waiting', waitingFor: 'permission prompt', statusUpdatedAt: NOW - 7 * 60_000 }),
    [`${CONFIG}/sessions/104.json`]: record(104, 'r4-only', { status: 'waiting', waitingFor: 'input needed', name: 'registry-only', cwd: '/work/otherapp' }),
    // Unknown shapes: a pid that is no number, no session id, a list.
    [`${CONFIG}/sessions/105.json`]: JSON.stringify({ pid: 'x', sessionId: 'r5-bad', status: 'waiting' }),
    [`${CONFIG}/sessions/106.json`]: JSON.stringify({ pid: 106, status: 'waiting' }),
    [`${CONFIG}/sessions/107.json`]: JSON.stringify([1, 2]),
    // A crashed session's record: its pid is gone, or now another process's (another start time).
    [`${CONFIG}/sessions/109.json`]: record(109, 'r9-dead', { status: 'waiting', waitingFor: 'permission prompt' }),
    [`${CONFIG}/sessions/110.json`]: record(110, 'r10-reused', { status: 'waiting', waitingFor: 'permission prompt' }),
    [`${CONFIG}/sessions/110.0123abcd.key`]: 'not json',
  }
  for (const pid of [101, 102, 103, 104, 108]) files[`/proc/${pid}/stat`] = procStat(pid, `${pid}00`)
  files['/proc/110/stat'] = procStat(110, '999')
  const { calls } = world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(agents), stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const agentsCalls = () => calls.filter(argv => argv[1] === 'agents').length

  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /^⏳3 ▶2$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Иска: Bash: uv add python-dateutil/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /registry-only/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '◐ чака ТЕБ · отговор' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: 'Чака в самата сесия: input needed' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /r9-dead|r10-reus|r5-bad/ })).toBeUndefined()
  await ui.unmount()
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(listed.text).toContain('◐ чака ТЕБ · одобрение  [myapp] no-plugin · чака 7 мин')
  expect(listed.text).toContain('  Иска: разрешение\n  Реши в самата сесия.')
  expect(listed.text).toContain('◐ чака ТЕБ · отговор  [otherapp] registry-only')
  expect(listed.text).toContain('  Чака в самата сесия: input needed')
  expect(listed.text).toContain('◐ чака ТЕБ · одобрение  [myapp] app-40')

  // While the records can be read, `claude agents` runs every 30 s, not on every 5 s poll; a session whose process
  // ended leaves the kept list at once.
  expect(agentsCalls()).toBe(1)
  delete files['/proc/108/stat']
  await clock.advance(25_000)
  expect(agentsCalls()).toBe(1)
  const kept = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(kept.text).not.toContain('ending')
  await clock.advance(5000)
  expect(agentsCalls()).toBe(2)

  // Without the folder it runs on every poll again.
  for (const path of Object.keys(files)) if (path.startsWith(`${CONFIG}/`)) delete files[path]
  await clock.advance(5000)
  await clock.advance(5000)
  expect(agentsCalls()).toBe(4)
})

// Three worktrees of one repository with a live session each, and git and gh answered from memory.
const R = '/r/myapp'
const GIT_STATUS: Record<string, string> = {
  [R]: ['# branch.oid a1', '# branch.head staging', '# branch.upstream origin/staging', '# branch.ab +0 -0', ''].join('\0'),
  [`${R}-a`]: [
    '# branch.head feat/a',
    '# branch.upstream origin/feat/a',
    '# branch.ab +3 -0',
    '1 .M N... 100644 100644 100644 h1 h2 shared.py',
    '? backend/app/alembic/versions/aaa_new.py',
    '',
  ].join('\0'),
  [`${R}-b`]: ['# branch.head feat/b', '1 .M N... 100644 100644 100644 h1 h2 docs/my file.md', ''].join('\0'),
}
const GIT_DIFF: Record<string, string> = {
  [R]: '',
  [`${R}-a`]: ['M', 'DECISIONS.md', 'M', 'shared.py', ''].join('\0'),
  [`${R}-b`]: ['M', 'DECISIONS.md', 'M', 'shared.py', 'A', 'backend/app/alembic/versions/bbb_new.py', 'R100', 'old.py', 'new.py', ''].join('\0'),
}
const GIT_DECISIONS: Record<string, string> = {
  [`${R}-a`]: '+++ b/DECISIONS.md\n+### D-133 One thing\n',
  [`${R}-b`]: '+++ b/DECISIONS.md\n+### D-133 Another\n+### D-134 More\n',
}

const gitWorld = (calls: { argv: string[]; cwd?: string }[], broken = new Set<string>()) => (argv: readonly string[], cwd?: string) => {
  calls.push({ argv: [...argv], cwd })
  const ok = (stdout: string) => ({ exitCode: 0, stdout, stderr: '' })
  if (argv[0] === 'gh') {
    if (argv[3] === 'feat/a') {
      return ok(JSON.stringify({ number: 687, state: 'OPEN', statusCheckRollup: [{ status: 'COMPLETED', conclusion: 'SUCCESS' }] }))
    }

    return { exitCode: 1, stdout: '', stderr: 'no pull requests found for branch "feat/b"' }
  }
  if (argv[0] !== 'git') return undefined
  const top = argv[3] ?? ''
  const verb = argv[4]
  if (verb === 'rev-parse') return top.startsWith(R) ? ok(`${top.replace(/\/backend$/, '')}\n${R}/.git\n`) : { exitCode: 128, stdout: '', stderr: 'not a git repository' }
  if (broken.has(top)) return { exitCode: 128, stdout: '', stderr: 'fatal' }
  if (verb === 'status') return ok(GIT_STATUS[top] ?? '')
  if (verb === 'merge-base') return ok('mb1\n')
  if (verb === 'remote') return ok('origin\tgit@github.com:me/myapp.git (fetch)\n')
  if (verb === 'diff' && argv.includes('--name-status')) return ok(GIT_DIFF[top] ?? '')
  if (verb === 'diff' && argv.includes('-U0')) return ok(GIT_DECISIONS[top] ?? '')

  return { exitCode: 1, stdout: '', stderr: `unexpected ${argv.join(' ')}` }
}

const GIT_AGENTS = [
  { kind: 'interactive', sessionId: 'aaaa1111-self', name: 'main', cwd: R, status: 'busy', startedAt: NOW - 60_000 },
  { kind: 'interactive', sessionId: 'g-a', name: 'line-a', cwd: `${R}-a`, status: 'busy', startedAt: NOW - 60_000 },
  { kind: 'interactive', sessionId: 'g-b', name: 'line-b', cwd: `${R}-b/backend`, status: 'busy', startedAt: NOW - 60_000 },
  { kind: 'interactive', sessionId: 'g-x', name: 'no-repo', cwd: '/tmp/x', status: 'busy', startedAt: NOW - 60_000 },
]
const RULES = [
  {
    repo: 'myapp',
    base: 'origin/staging',
    decision_file: 'DECISIONS.md',
    decision_pattern: '^### D-(\\d+)',
    alembic_versions: 'backend/app/alembic/versions',
  },
]

test('git line and collisions: same file, same new decision number, same Alembic head; scanned every 90 s, read-only', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const files: Record<string, string> = {
    [`${HOME}/collisions.json`]: JSON.stringify(RULES),
    [`${R}-a/backend/app/alembic/versions/aaa_new.py`]: 'revision = "aaa"\ndown_revision = "head1"\n',
    [`${R}-b/backend/app/alembic/versions/bbb_new.py`]: "revision = 'bbb'\ndown_revision: str | None = 'head1'\n",
  }
  const calls: { argv: string[]; cwd?: string }[] = []
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(GIT_AGENTS), stderr: '' }), {}, gitWorld(calls))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  // The start reads the board only; the first poll scans.
  expect(calls.filter(one => one.argv[0] === 'git')).toEqual([])
  await clock.advance(5000)

  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: '▶4 · ⚠ 4 сблъсъка' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^⎇ / })).toBeUndefined()
  await openCards(ui, GIT_IDS)
  expect(await ui.find({ type: 'Text', text: '⎇ feat/a · 2 некомитнати · ↑3 ↓0 · PR #687 ✓ CI' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '⎇ feat/b · 1 некомитнати · без upstream · няма PR' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '⎇ staging · синхрон с upstream' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '⚠ сблъсък: DECISIONS.md: нов номер 133 и в line-b (myapp-b)' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '⚠ сблъсък: Alembic down_revision head1 и в line-b (myapp-b)' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '⚠ сблъсък: DECISIONS.md и в line-a (myapp-a)' })).toBeDefined()
  // shared.py is the fourth.
  expect(await ui.find({ type: 'Text', text: /shared\.py/ })).toBeUndefined()
  // A card shows 3 lines and counts the rest.
  expect(await ui.find({ type: 'Text', text: '+1 сблъсъка' })).toBeDefined()
  await ui.unmount()
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(listed.text).toMatch(/^Fleet: ▶4 · ⚠ 4 сблъсъка \(/)
  expect(listed.text).toContain('  ⚠ сблъсък: Alembic down_revision head1 и в line-a (myapp-a)\n  ⚠ сблъсък: DECISIONS.md и в line-a (myapp-a)\n  +1 сблъсъка')
  expect(listed.text).toContain('  ⎇ feat/a · 2 некомитнати · ↑3 ↓0 · PR #687 ✓ CI')
  const band = await $.ui.mount({ ...BAND, surface: 'terminal', props: BAND_PROPS })
  expect(await band.find({ type: 'Text', text: /^Fleet: 4 работят · ⚠ 4 сблъсъка$/ })).toBeDefined()
  await band.unmount()

  // Only read-only commands: no git verb that writes, and git status without optional locks.
  const verbs = new Set(calls.filter(one => one.argv[0] === 'git').map(one => one.argv[4]))
  expect([...verbs].sort()).toEqual(['diff', 'merge-base', 'remote', 'rev-parse', 'status'])
  expect(calls.filter(one => one.argv[0] === 'git').every(one => one.argv[1] === '--no-optional-locks')).toBe(true)
  // The diffs as plain text whatever the person's git config: no colour, no external diff, no textconv.
  const diffs = calls.filter(one => one.argv[4] === 'diff').map(one => one.argv)
  expect(diffs.filter(argv => argv.includes('--name-status')).every(argv => argv.includes('--no-ext-diff'))).toBe(true)
  const decisionDiffs = diffs.filter(argv => argv.includes('-U0'))
  expect(decisionDiffs.length).toBeGreaterThan(0)
  for (const argv of decisionDiffs) expect(argv).toEqual(expect.arrayContaining(['--no-color', '--no-ext-diff', '--no-textconv']))
  // No PR lookup for the base branch; gh asked once per branch.
  expect(calls.filter(one => one.argv[0] === 'gh').map(one => one.argv[3])).toEqual(['feat/a', 'feat/b'])

  // Not on every poll: the next scan after 90 s, and the PRs kept 3 minutes.
  const statuses = () => calls.filter(one => one.argv[4] === 'status').length
  expect(statuses()).toBe(3)
  await clock.advance(60_000)
  expect(statuses()).toBe(3)
  await clock.advance(35_000)
  expect(statuses()).toBe(6)
  expect(calls.filter(one => one.argv[0] === 'gh').length).toBe(2)
})

test('collisions: a repository whose git fails is left out, and without a rule only uncommitted paths count', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const files: Record<string, string> = {}
  const calls: { argv: string[]; cwd?: string }[] = []
  const broken = new Set([`${R}-b`])
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(GIT_AGENTS), stderr: '' }), {}, gitWorld(calls, broken))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.advance(5000)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await openCards(ui, GIT_IDS)
  // myapp-b fails: its card has no git line, and myapp and myapp-a share nothing. No rule: base from the remote HEAD
  // (answered with an error here), so only uncommitted paths count.
  expect(await ui.find({ type: 'Text', text: /^⎇ feat\/b/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /^⎇ feat\/a · 2 некомитнати/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /сблъсък/ })).toBeUndefined()
  await ui.unmount()

  broken.clear()
  await clock.advance(90_000)
  const again = await $.ui.mount({ ...PANE, surface: 'terminal' })
  // Uncommitted only: myapp-a changed shared.py, myapp-b docs/my file.md; nothing shared.
  expect(await again.find({ type: 'Text', text: /^⎇ feat\/b · 1 некомитнати/ })).toBeDefined()
  expect(await again.find({ type: 'Text', text: /сблъсък/ })).toBeUndefined()
  await again.unmount()
})

test('FLEET_GIT=off: no git scan', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const calls: { argv: string[]; cwd?: string }[] = []
  world(on, {}, async () => ({ exitCode: 0, stdout: JSON.stringify(GIT_AGENTS), stderr: '' }), { FLEET_GIT: 'off' }, gitWorld(calls))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.advance(5000)
  await clock.advance(95_000)
  expect(calls).toEqual([])
})

test('keys in the pane: a number picks a waiting card, o opens it, a decision needs a/d and then y', async ($, on) => {
  const files: Record<string, string> = {}
  for (const [name, body] of Object.entries(SESSIONS)) files[`${HOME}/sessions/${name}`] = JSON.stringify(body)
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(AGENTS), stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /^Клавиши \(ctrl\+x tab\): 1–9/ })).toBeDefined()
  // Waiting cards are numbered longest wait first; others get no number.
  const props = async (key: string) => (await ui.find({ type: 'Button', key }))?.props
  expect(await props('dddd4444-q:pick')).toMatchObject({ label: '1', hotkey: '1' })
  expect(await props('bbbb2222-app:pick')).toMatchObject({ label: '2', hotkey: '2' })
  expect(await ui.find({ type: 'Button', key: 'eeee5555-stuck:pick' })).toBeUndefined()

  await ui.press({ key: 'bbbb2222-app:pick' })
  expect(await props('bbbb2222-app:pick')).toMatchObject({ label: '▶', hotkey: '2' })
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:yes' })).toBeUndefined()
  expect(await props('bbbb2222-app:key-approve')).toMatchObject({ hotkey: 'a' })
  expect(await props('bbbb2222-app:key-deny')).toMatchObject({ hotkey: 'd' })
  // The mouse's one-click Одобри stays, without a hotkey.
  expect((await props('bbbb2222-app:approve'))?.hotkey).toBeUndefined()
  await ui.press({ key: 'bbbb2222-app:key-approve' })
  expect(await props('bbbb2222-app:yes')).toMatchObject({ hotkey: 'y' })
  // The question names the session and what it asks.
  const asking = 'Одобри за app-40: Bash: uv add python-dateutil?'
  expect(await ui.find({ type: 'Text', text: asking })).toBeDefined()
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  await ui.press({ key: 'bbbb2222-app:no' })
  expect(await ui.find({ type: 'Text', text: asking })).toBeUndefined()
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  await ui.press({ key: 'bbbb2222-app:key-approve' })
  await ui.press({ key: 'bbbb2222-app:yes' })
  expect(JSON.parse(files[`${HOME}/decisions/req-approve.json`] ?? '{}')).toMatchObject({ kind: 'approve' })

  // The number again, or o, opens the card; a question card offers no a/d.
  await ui.press({ key: 'dddd4444-q:pick' })
  expect(await ui.find({ type: 'Button', key: 'dddd4444-q:key-approve' })).toBeUndefined()
  await ui.press({ key: 'dddd4444-q:pick' })
  expect(await ui.find({ type: 'Text', text: 'id: dddd4444-q' })).toBeDefined()
  await ui.press({ key: 'dddd4444-q:key-open' })
  expect(await ui.find({ type: 'Text', text: 'id: dddd4444-q' })).toBeUndefined()
  await ui.unmount()
})

// The keys' world: the hook's session files, the poll left to the test, and `/fleet text` to refresh the board. `now`
// and `beforeWrite` let a test move or fail the clock or a write; `env` adds variables (FLEET_LANG).
const keysWorld = async (
  $: Engine,
  on: On,
  {
    now = () => NOW,
    beforeWrite,
    env = {},
  }: { now?: () => number; beforeWrite?: (path: string) => void | Promise<void>; env?: Record<string, string> } = {},
) => {
  const files: Record<string, string> = {}
  for (const [name, body] of Object.entries(SESSIONS)) files[`${HOME}/sessions/${name}`] = JSON.stringify(body)
  on('clock.now', () => ({ value: now() }))
  on('clock.every', () => ({ value: undefined }))
  const agents = async () => ({ exitCode: 0, stdout: JSON.stringify(AGENTS), stderr: '' })
  const { toasts } = world(on, files, agents, env, undefined, beforeWrite)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  // A new request the hook holds, unless the test says otherwise.
  const setRequest = (request: Record<string, unknown>) => {
    files[`${HOME}/sessions/bbbb2222-app.json`] = JSON.stringify({
      ...(SESSIONS['bbbb2222-app.json'] as object),
      request: { held_until: HELD, ...request },
    })
  }
  const refreshBoard = () => $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })

  return { files, toasts, setRequest, refreshBoard }
}

test('keys: a request that changed between a and y is never approved unseen', async ($, on) => {
  const { files, setRequest, refreshBoard } = await keysWorld($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'bbbb2222-app:pick' })
  await ui.press({ key: 'bbbb2222-app:key-approve' })
  expect(await ui.find({ type: 'Text', text: 'Одобри за app-40: Bash: uv add python-dateutil?' })).toBeDefined()

  // R1 (`uv add`) was asked; the session now asks R2. y and n go away, and nothing is sent for either.
  setRequest({ id: 'req-2', kind: 'approval', action: 'Bash: rm -rf build', why: 'clean' })
  await refreshBoard()
  const again = ui
  expect(await again.find({ type: 'Text', text: /Иска: Bash: rm -rf build/ })).toBeDefined()
  expect(await again.find({ type: 'Button', key: 'bbbb2222-app:yes' })).toBeUndefined()
  expect(await again.find({ type: 'Text', text: /^Одобри за/ })).toBeUndefined()
  expect(files[`${HOME}/decisions/req-2.json`]).toBeUndefined()
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()

  // Asked again, y sends for R2, the request now shown.
  await again.press({ key: 'bbbb2222-app:key-approve' })
  expect(await again.find({ type: 'Text', text: 'Одобри за app-40: Bash: rm -rf build?' })).toBeDefined()
  await again.press({ key: 'bbbb2222-app:yes' })
  expect(JSON.parse(files[`${HOME}/decisions/req-2.json`] ?? '{}')).toMatchObject({ kind: 'approve', id: 'req-2' })
  await ui.unmount()
})

test('keys: a y that lands for a request decided or replaced meanwhile sends nothing', async ($, on) => {
  // What happens between the drawing of y and its press, once armed: run as y's press clears the question, before
  // the decision is looked up.
  let race: (() => Promise<void>) | null = null
  on('state.set', async (_$, e, next) => {
    const done = await next(e)
    const write = e as { key?: string; value?: unknown }
    if (race && write.key === 'confirming' && write.value === null) {
      const run = race
      race = null
      await run()
    }

    return done
  })
  const { files, toasts, setRequest, refreshBoard } = await keysWorld($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'bbbb2222-app:pick' })
  await ui.press({ key: 'bbbb2222-app:key-deny' })
  expect(await ui.find({ type: 'Text', text: 'Откажи без указание за app-40: Bash: uv add python-dateutil?' })).toBeDefined()
  // Decided by another way first (a command, another panel): y goes away, and the denial is not sent over it.
  await $.command.run({ command: 'fleet-deny', args: 'req-approve use the lock file', origin: { kind: 'composer' }, presentation })
  const denied = files[`${HOME}/decisions/req-approve.json`]
  expect(JSON.parse(denied ?? '{}')).toMatchObject({ kind: 'deny', text: 'use the lock file' })
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:yes' })).toBeUndefined()

  // A y already on its way when the request is replaced (the board refreshed between the drawing and the press):
  // confirm looks the request up again by its id and drops the press.
  setRequest({ id: 'req-3', kind: 'approval', action: 'Bash: git status', why: '' })
  await refreshBoard()
  await ui.press({ key: 'bbbb2222-app:pick' })
  await ui.press({ key: 'bbbb2222-app:key-approve' })
  expect(await ui.find({ type: 'Text', text: 'Одобри за app-40: Bash: git status?' })).toBeDefined()
  race = async () => {
    setRequest({ id: 'req-4', kind: 'approval', action: 'Bash: rm -rf build', why: '' })
    await refreshBoard()
  }
  await ui.press({ key: 'bbbb2222-app:yes' })
  expect(files[`${HOME}/decisions/req-4.json`]).toBeUndefined()
  expect(files[`${HOME}/decisions/req-3.json`]).toBeUndefined()
  expect(race).toBeNull()
  expect(toasts.at(-1)).toBe('Искането се смени или вече е решено: нищо не е изпратено.')
  expect(files[`${HOME}/decisions/req-approve.json`]).toBe(denied)
  await ui.unmount()
})

test('/fleet-deny and /fleet-answer write nothing for a request no hook waits on, and say why', async ($, on) => {
  const { files, refreshBoard } = await keysWorld($, on)
  const run = (command: string, args: string) => $.command.run({ command, args, origin: { kind: 'composer' }, presentation })

  // Panel mode off: the hook did not hold the request, and the session decides in its own dialog.
  files[`${HOME}/sessions/bbbb2222-app.json`] = JSON.stringify({
    ...(SESSIONS['bbbb2222-app.json'] as object),
    panel_mode: false,
    request: { id: 'req-approve', kind: 'approval', action: 'Bash: uv add python-dateutil' },
  })
  // The hook's wait for the question timed out (fleet_state.py's settle()), while the card still shows it.
  files[`${HOME}/sessions/dddd4444-q.json`] = JSON.stringify({ ...(SESSIONS['dddd4444-q.json'] as object), panel_timeout: 'req-q' })
  await refreshBoard()

  const denied = await run('fleet-deny', 'req-approve use the lock file')
  expect(denied.text).toBe('app-40 did not hand request req-approve to the panel: decide in the session. Nothing was written.')
  const answered = await run('fleet-answer', 'req-q yes')
  expect(answered.text).toBe(
    "The panel's wait for request req-q timed out: otherapp-tests asks in its own dialog. Nothing was written.",
  )
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  expect(files[`${HOME}/decisions/req-q.json`]).toBeUndefined()
  expect(files[`${HOME}/history.jsonl`]).toBeUndefined()
})

test('a timeout the hook records after the last refresh stops /fleet-deny, /fleet-answer and y', async ($, on) => {
  const { files, toasts, refreshBoard } = await keysWorld($, on)
  const run = (command: string, args: string) => $.command.run({ command, args, origin: { kind: 'composer' }, presentation })
  await refreshBoard()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'bbbb2222-app:pick' })
  await ui.press({ key: 'bbbb2222-app:key-approve' })
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:yes' })).toBeDefined()

  // Both hooks' waits end now (fleet_state.py's settle()); the board still shows the requests as open.
  files[`${HOME}/sessions/bbbb2222-app.json`] = JSON.stringify({ ...(SESSIONS['bbbb2222-app.json'] as object), panel_timeout: 'req-approve' })
  files[`${HOME}/sessions/dddd4444-q.json`] = JSON.stringify({ ...(SESSIONS['dddd4444-q.json'] as object), panel_timeout: 'req-q' })

  await ui.press({ key: 'bbbb2222-app:yes' })
  expect(toasts.at(-1)).toBe('app-40: чакането на панела за това искане изтече; реши в самата сесия. Нищо не е изпратено.')
  expect((await run('fleet-deny', 'req-approve')).text).toBe(
    "The panel's wait for request req-approve timed out: app-40 asks in its own dialog. Nothing was written.",
  )
  expect((await run('fleet-answer', 'req-q yes')).text).toBe(
    "The panel's wait for request req-q timed out: otherapp-tests asks in its own dialog. Nothing was written.",
  )
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  expect(files[`${HOME}/decisions/req-q.json`]).toBeUndefined()
  expect(files[`${HOME}/history.jsonl`]).toBeUndefined()
  await ui.unmount()
})

test('card buttons write nothing for a timed-out request, and are gone once the board shows the timeout', async ($, on) => {
  const { files, toasts, refreshBoard } = await keysWorld($, on)
  await refreshBoard()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeDefined()
  files[`${HOME}/sessions/bbbb2222-app.json`] = JSON.stringify({ ...(SESSIONS['bbbb2222-app.json'] as object), panel_timeout: 'req-approve' })

  await ui.press({ key: 'bbbb2222-app:approve' })
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  expect(files[`${HOME}/history.jsonl`]).toBeUndefined()
  expect(toasts.at(-1)).toBe('app-40: чакането на панела за това искане изтече; реши в самата сесия. Нищо не е изпратено.')

  await refreshBoard()
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeUndefined()
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:pause' })).toBeUndefined()
  await ui.unmount()
})

test('two overlapping decisions for one request: the first is written, the second refused while it is written', async ($, on) => {
  // A barrier holds the first decision's write open, so the second one surely runs meanwhile.
  let release: () => void = () => {}
  let reached: () => void = () => {}
  const isReached = new Promise<void>(resolve => (reached = resolve))
  const gate = new Promise<void>(resolve => (release = resolve))
  const { files, refreshBoard } = await keysWorld($, on, {
    beforeWrite: async path => {
      if (path !== `${HOME}/decisions/req-approve.json`) return
      reached()
      await gate
    },
  })
  const run = (args: string) => $.command.run({ command: 'fleet-deny', args, origin: { kind: 'composer' }, presentation })
  await refreshBoard()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  const first = run('req-approve first')
  await isReached
  const second = await run('req-approve second')
  expect(second.text).toBe('A decision for request req-approve is being written; nothing new was written.')
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  // /fleet text does not show the pending claim as sent, nor offer it again. (The test engine's UI queries wait for
  // the held write, so the card is read during a pending claim in the next test.)
  const during = (await refreshBoard()).text ?? ''
  expect(during).toContain('  Иска: Bash: uv add python-dateutil\n  Защо: date parsing\n  Решението се записва…')
  expect(during).not.toContain('Изпратено: отказано')
  expect(during).not.toContain('/fleet-deny req-approve')
  release()
  expect((await first).text).toBe('app-40: denial with instruction written; its hook takes it while it waits.')
  expect(await ui.find({ type: 'Text', text: 'Изпратено: отказано' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: 'Решението се записва…' })).toBeUndefined()
  expect((await refreshBoard()).text).toContain('  Изпратено: отказано')
  await ui.unmount()
  expect((await run('req-approve third')).text).toBe('A decision for request req-approve was already written; nothing new was written.')
  expect(JSON.parse(files[`${HOME}/decisions/req-approve.json`] ?? '{}')).toMatchObject({ kind: 'deny', text: 'first' })
  expect((files[`${HOME}/history.jsonl`] ?? '').trim().split('\n')).toHaveLength(1)
})

test('a decision claims its request in the fleet folder before it is written, so the hook and other panels see it', async ($, on) => {
  const order: string[] = []
  const { files, refreshBoard } = await keysWorld($, on, { beforeWrite: path => void order.push(path) })
  const run = (args: string) => $.command.run({ command: 'fleet-deny', args, origin: { kind: 'composer' }, presentation })
  await refreshBoard()
  expect((await run('req-approve')).text).toBe('app-40: denial written; its hook takes it while it waits.')
  expect(order.filter(path => path.includes('/decisions/'))).toEqual([
    `${HOME}/decisions/req-approve.claim`,
    `${HOME}/decisions/req-approve.json`,
  ])
  expect(JSON.parse(files[`${HOME}/decisions/req-approve.claim`] ?? '{}')).toMatchObject({
    id: 'req-approve',
    by: 'fleet-board',
    session: 'aaaa1111-self',
  })
})

test('the hook claiming the request as its wait ends, or another panel, between the check and the write: nothing is written', async ($, on) => {
  // The interleaving the claim file closes (#52 item 5): the state still shows the request held when the panel
  // checks it, and someone else claims it just before the panel's own claim lands.
  let rival: string | null = null
  const claim = `${HOME}/decisions/req-approve.claim`
  const { files, toasts, refreshBoard } = await keysWorld($, on, {
    beforeWrite: path => {
      if (path === claim && rival && !(claim in files)) files[claim] = JSON.stringify({ id: 'req-approve', by: rival })
    },
  })
  const run = (args: string) => $.command.run({ command: 'fleet-deny', args, origin: { kind: 'composer' }, presentation })
  await refreshBoard()

  rival = 'hook'
  expect((await run('req-approve')).text).toBe(
    "The panel's wait for request req-approve timed out: app-40 asks in its own dialog. Nothing was written.",
  )
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  expect(files[`${HOME}/history.jsonl`]).toBeUndefined()
  // The refusal gives this panel's own claim back: the card does not say "Sent" or "being written".
  const listed = (await refreshBoard()).text ?? ''
  expect(listed).not.toContain('Изпратено')
  expect(listed).not.toContain('Решението се записва…')

  // A panel in another session claimed it first: this one writes nothing either, and a button says so.
  rival = 'fleet-board'
  files[claim] = JSON.stringify({ id: 'req-approve', by: 'fleet-board', session: 'ffff6666-other' })
  expect((await run('req-approve')).text).toBe('A decision for request req-approve was already written; nothing new was written.')
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  expect(files[`${HOME}/history.jsonl`]).toBeUndefined()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  const before = toasts.length
  await ui.press({ key: 'bbbb2222-app:approve' })
  await ui.unmount()
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  expect(toasts.slice(before)).toHaveLength(1)
  expect(toasts.at(-1)).toBe('Искането се смени или вече е решено: нищо не е изпратено.')
})

test('a failed claim update after the decision file is written strands nothing: written, history, toast, views', async ($, on) => {
  // The update that turns the claim from being written into the decision's kind fails.
  // Every write of the decision's kind conflicts, so update() gives up and rejects; the claim stays WRITING.
  let rejected = 0
  on('state.set', async (_$, e, next) => {
    const write = e as { key?: string; value?: Record<string, unknown> | null }
    if (write.key === 'sent' && write.value?.['req-approve'] === 'deny') {
      rejected++

      return { value: { isSet: false, version: 9999 } }
    }

    return next(e)
  })
  const { files, toasts, refreshBoard } = await keysWorld($, on)
  const run = (args: string) => $.command.run({ command: 'fleet-deny', args, origin: { kind: 'composer' }, presentation })
  await refreshBoard()
  expect((await run('req-approve first')).text).toBe('app-40: denial with instruction written; its hook takes it while it waits.')
  expect(rejected).toBeGreaterThan(0)
  expect(JSON.parse(files[`${HOME}/decisions/req-approve.json`] ?? '{}')).toMatchObject({ kind: 'deny', text: 'first' })
  expect((files[`${HOME}/history.jsonl`] ?? '').trim().split('\n')).toHaveLength(1)
  expect(toasts.at(-1)).toBe('app-40 · отказано: first')
  // A second decision is told the first was written, not that it is being written; both views say sent.
  expect((await run('req-approve second')).text).toBe('A decision for request req-approve was already written; nothing new was written.')
  const listed = (await refreshBoard()).text ?? ''
  expect(listed).toContain('  Изпратено: отказано')
  expect(listed).not.toContain('Решението се записва…')
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: 'Изпратено: отказано' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: 'Решението се записва…' })).toBeUndefined()
  await ui.unmount()
})

test('the card shows a claim whose decision is still being written as such, not as sent, and offers no decision', async ($, on) => {
  // The claim as decide() stores it in `sent` before its write lands.
  on('state.get', async (_$, e, next) => {
    const found = await next(e)
    if ((e as { key?: string }).key !== 'sent') return found

    return { value: { ...found.value, value: { ...(found.value?.value ?? {}), 'req-approve': 'writing' } } }
  })
  const { refreshBoard } = await keysWorld($, on)
  await refreshBoard()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: 'Решението се записва…' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^Изпратено/ })).toBeUndefined()
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeUndefined()
  await ui.unmount()
})

test('a request opened in the dialog stays refused after Panel mode on, and both views say to decide in the session', async ($, on) => {
  const { files, setRequest, refreshBoard } = await keysWorld($, on)
  const run = (command: string, args: string) => $.command.run({ command, args, origin: { kind: 'composer' }, presentation })
  // The hook recorded the request outside panel mode (no `held_until`); the switch, or a later event, now says on.
  setRequest({ id: 'req-approve', kind: 'approval', action: 'Bash: uv add python-dateutil', held_until: undefined })
  const listed = await refreshBoard()
  expect(listed.text).toContain('  Иска: Bash: uv add python-dateutil\n  Реши в самата сесия.')
  expect(listed.text).not.toContain('/fleet-deny req-approve')
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /^Реши в самата сесия, или включи/ })).toBeDefined()
  expect((await run('fleet-deny', 'req-approve')).text).toBe(
    'app-40 did not hand request req-approve to the panel: decide in the session. Nothing was written.',
  )
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  await ui.unmount()
})

test('a hold that has ended is refused without a recorded timeout, and both views say to decide in the session', async ($, on) => {
  const { files, toasts, setRequest, refreshBoard } = await keysWorld($, on)
  const run = (command: string, args: string) => $.command.run({ command, args, origin: { kind: 'composer' }, presentation })
  await refreshBoard()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeDefined()
  // The hook's wait ended and it could not record it (a busy lock, a killed hook, a dead session).
  setRequest({ id: 'req-approve', kind: 'approval', action: 'Bash: uv add python-dateutil', held_until: NOW - 1 })
  // The question's hook recorded its timeout (settle()).
  files[`${HOME}/sessions/dddd4444-q.json`] = JSON.stringify({ ...(SESSIONS['dddd4444-q.json'] as object), panel_timeout: 'req-q' })

  await ui.press({ key: 'bbbb2222-app:approve' })
  expect(toasts.at(-1)).toBe('app-40: чакането на панела за това искане изтече; реши в самата сесия. Нищо не е изпратено.')
  expect((await run('fleet-deny', 'req-approve')).text).toBe(
    "The panel's wait for request req-approve timed out: app-40 asks in its own dialog. Nothing was written.",
  )
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()

  const listed = await refreshBoard()
  expect(listed.text).not.toContain('/fleet-deny req-approve')
  expect(listed.text).not.toContain('/fleet-answer req-q')
  expect((listed.text ?? '').match(/ {2}Реши в самата сесия\./g)).toHaveLength(2)
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeUndefined()
  expect(await ui.find({ type: 'Button', key: 'dddd4444-q:option-0' })).toBeUndefined()
  expect(await ui.findAll({ type: 'Text', text: /^Реши в самата сесия, или включи/ })).toHaveLength(2)
  await ui.unmount()
})

test('a new request or the switch turned off after the last refresh: the old id is refused, a held request still decided', async ($, on) => {
  const { files, setRequest, refreshBoard } = await keysWorld($, on)
  const run = (args: string) => $.command.run({ command: 'fleet-deny', args, origin: { kind: 'composer' }, presentation })
  await refreshBoard()
  setRequest({ id: 'req-5', kind: 'approval', action: 'Bash: rm -rf build' })
  expect((await run('req-approve')).text).toBe('Request req-approve of app-40 is no longer open. Nothing was written.')
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  expect(files[`${HOME}/decisions/req-5.json`]).toBeUndefined()

  // The switch went off after the refresh (another loop's step republished the mode); the hook still waits on the
  // request it holds, so the decision is written.
  files[`${HOME}/sessions/bbbb2222-app.json`] = JSON.stringify({ ...(SESSIONS['bbbb2222-app.json'] as object), panel_mode: false })
  expect((await run('req-approve')).text).toBe('app-40: denial written; its hook takes it while it waits.')
  expect(JSON.parse(files[`${HOME}/decisions/req-approve.json`] ?? '{}')).toMatchObject({ kind: 'deny', id: 'req-approve' })
})

test('a failed clock call or decision write leaves no claim, and a retry writes', async ($, on) => {
  let isClockBroken = false
  let isWriteBroken = false
  const { files, refreshBoard } = await keysWorld($, on, {
    now: () => {
      if (!isClockBroken) return NOW
      isClockBroken = false
      throw new Error('clock unavailable')
    },
    beforeWrite: path => {
      if (!isWriteBroken || path !== `${HOME}/decisions/req-q.json`) return
      isWriteBroken = false
      throw new Error('disk full')
    },
  })
  const run = (command: string, args: string) => $.command.run({ command, args, origin: { kind: 'composer' }, presentation })
  await refreshBoard()

  isClockBroken = true
  expect(await run('fleet-deny', 'req-approve').then(() => 'ran', () => 'failed')).toBe('failed')
  expect(isClockBroken).toBe(false)
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  expect((await run('fleet-deny', 'req-approve')).text).toBe('app-40: denial written; its hook takes it while it waits.')
  expect(JSON.parse(files[`${HOME}/decisions/req-approve.json`] ?? '{}')).toMatchObject({ kind: 'deny', ts: new Date(NOW).toISOString() })

  isWriteBroken = true
  expect(await run('fleet-answer', 'req-q yes').then(() => 'ran', () => 'failed')).toBe('failed')
  expect(isWriteBroken).toBe(false)
  expect(files[`${HOME}/decisions/req-q.json`]).toBeUndefined()
  // The claim file is given back too, so the retry can claim the request again.
  expect(files[`${HOME}/decisions/req-q.claim`]).toBeUndefined()
  expect((await run('fleet-answer', 'req-q yes')).text).toBe('Answer for otherapp-tests written; its hook takes it while it waits.')
  expect(JSON.parse(files[`${HOME}/decisions/req-q.json`] ?? '{}')).toMatchObject({ kind: 'answer', text: 'yes' })
})

test('a failed history write keeps the decision written and claimed, and says its history line is missing', async ($, on) => {
  const { files, toasts, refreshBoard } = await keysWorld($, on, {
    beforeWrite: path => {
      if (path === `${HOME}/history.jsonl`) throw new Error('disk full')
    },
  })
  const run = (command: string, args: string) => $.command.run({ command, args, origin: { kind: 'composer' }, presentation })
  await refreshBoard()
  const warning = 'Внимание: редът му в историята на панела (history.jsonl) не можа да се запише.'
  expect((await run('fleet-deny', 'req-approve use the lock file')).text).toBe(
    `app-40: denial with instruction written; its hook takes it while it waits. ${warning}`,
  )
  expect(toasts.at(-1)).toBe(`app-40 · отказано: use the lock file · решението е записано. ${warning}`)
  expect(JSON.parse(files[`${HOME}/decisions/req-approve.json`] ?? '{}')).toMatchObject({ kind: 'deny', text: 'use the lock file' })
  expect((await run('fleet-deny', 'req-approve')).text).toBe(
    'A decision for request req-approve was already written; nothing new was written.',
  )
  expect((await run('fleet-answer', 'req-q yes')).text).toBe(
    `Answer for otherapp-tests written; its hook takes it while it waits. ${warning}`,
  )
  // A button says so too: written, then the warning (for the session's next question).
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  files[`${HOME}/sessions/dddd4444-q.json`] = JSON.stringify({
    ...(SESSIONS['dddd4444-q.json'] as object),
    request: { id: 'req-q9', kind: 'question', questions: [{ question: 'Keep it?', options: ['yes', 'no'] }], held_until: HELD },
  })
  await refreshBoard()
  await ui.press({ key: 'dddd4444-q:option-1' })
  expect(toasts.at(-1)).toBe(`otherapp-tests · отговор: no · решението е записано. ${warning}`)
  expect(JSON.parse(files[`${HOME}/decisions/req-q9.json`] ?? '{}')).toMatchObject({ kind: 'answer', text: 'no' })
  await ui.unmount()
  expect(files[`${HOME}/history.jsonl`]).toBeUndefined()
})

test('in English too, a button whose history line cannot be written says the decision was written, then warns', async ($, on) => {
  const { files, toasts, refreshBoard } = await keysWorld($, on, {
    env: { FLEET_LANG: 'en' },
    beforeWrite: path => {
      if (path === `${HOME}/history.jsonl`) throw new Error('disk full')
    },
  })
  await refreshBoard()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'bbbb2222-app:approve' })
  expect(toasts.at(-1)).toBe(
    'app-40 · approved · decision written. Warning: its line in the panel history (history.jsonl) could not be written.',
  )
  expect(JSON.parse(files[`${HOME}/decisions/req-approve.json`] ?? '{}')).toMatchObject({ kind: 'approve' })
  await ui.unmount()
})

test('a hold that ends within the minute of the last refresh drops the controls and the command on the next refresh', async ($, on) => {
  let now = NOW
  const { setRequest, refreshBoard } = await keysWorld($, on, { now: () => now })
  // Held for 10 s more, and nothing else changes: no recorded timeout, the same minute.
  setRequest({ id: 'req-approve', kind: 'approval', action: 'Bash: uv add python-dateutil', held_until: NOW + 10_000 })
  expect((await refreshBoard()).text).toContain('/fleet-deny req-approve')
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeDefined()
  now = NOW + 20_000
  const listed = (await refreshBoard()).text ?? ''
  expect(listed).not.toContain('/fleet-deny req-approve')
  expect(listed).toContain('  Иска: Bash: uv add python-dateutil\n  Реши в самата сесия.')
  expect(await ui.find({ type: 'Button', key: 'bbbb2222-app:approve' })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /^Реши в самата сесия, или включи/ })).toBeDefined()
  await ui.unmount()
})

test('a state file that reads as JSON null refuses the decision with the usual message', async ($, on) => {
  const { files, toasts, refreshBoard } = await keysWorld($, on)
  await refreshBoard()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  files[`${HOME}/sessions/bbbb2222-app.json`] = 'null'
  const denied = await $.command.run({ command: 'fleet-deny', args: 'req-approve', origin: { kind: 'composer' }, presentation })
  expect(denied.text).toBe('Request req-approve of app-40 is no longer open. Nothing was written.')
  await ui.press({ key: 'bbbb2222-app:approve' })
  expect(toasts.at(-1)).toBe('Искането се смени или вече е решено: нищо не е изпратено.')
  expect(files[`${HOME}/decisions/req-approve.json`]).toBeUndefined()
  await ui.unmount()
})

test('without /proc (macOS) a record adds its state to a listed session but never a card of its own', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const agents = [
    { ...AGENTS[0], pid: 101 },
    { kind: 'interactive', sessionId: 'r3-perm', name: 'no-plugin', cwd: '/work/myapp', status: 'busy', startedAt: NOW - 600_000, pid: 103 },
  ]
  const files: Record<string, string> = {
    [`${CONFIG}/sessions/101.json`]: record(101, 'aaaa1111-self', { status: 'busy' }),
    [`${CONFIG}/sessions/103.json`]: record(103, 'r3-perm', { status: 'waiting', waitingFor: 'permission prompt' }),
    // A crashed session's record, which nothing here can tell from a live one.
    [`${CONFIG}/sessions/104.json`]: record(104, 'r4-ghost', { status: 'waiting', waitingFor: 'input needed', name: 'ghost' }),
  }
  const { calls } = world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(agents), stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(listed.text).toContain('◐ чака ТЕБ · одобрение  [myapp] no-plugin')
  expect(listed.text).not.toContain('ghost')
  expect(listed.text).not.toContain('r4-ghost')
  // Without /proc the kept list could not drop ended sessions: `claude agents` runs on every poll.
  const before = calls.filter(argv => argv[1] === 'agents').length
  await clock.advance(5000)
  expect(calls.filter(argv => argv[1] === 'agents').length).toBe(before + 1)
})

test("a background session's job state stays when its record says idle", async ($, on) => {
  const agents = [
    { ...AGENTS[0], pid: 101 },
    { kind: 'background', id: 'cccc3333', sessionId: 'cccc3333-bg', name: 'upgrade-pack', cwd: '/work/myapp', state: 'blocked', startedAt: NOW - 600_000, pid: 103 },
    { kind: 'background', id: 'ffff6666', sessionId: 'ffff6666-bg', name: 'quiet-bg', cwd: '/work/myapp', state: 'busy', startedAt: NOW - 600_000, pid: 106 },
  ]
  const files: Record<string, string> = {
    '/proc/self/stat': procStat(1, '1'),
    [`${CONFIG}/sessions/101.json`]: record(101, 'aaaa1111-self', { status: 'busy' }),
    [`${CONFIG}/sessions/103.json`]: record(103, 'cccc3333-bg', { status: 'idle', kind: 'bg' }),
    [`${CONFIG}/sessions/106.json`]: record(106, 'ffff6666-bg', { status: 'idle', kind: 'bg' }),
  }
  for (const pid of [101, 103, 106]) files[`/proc/${pid}/stat`] = procStat(pid, `${pid}00`)
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(agents), stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  // Blocked stays waiting for the person; a listed busy one takes the record's newer idle.
  expect(listed.text).toContain('◐ чака ТЕБ · вход  [myapp] upgrade-pack')
  expect(listed.text).toMatch(/свободна\s+\[myapp\] quiet-bg/)
})

test('renames count both paths, and a worktree without its base says so', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const files: Record<string, string> = { [`${HOME}/collisions.json`]: JSON.stringify(RULES) }
  const calls: { argv: string[]; cwd?: string }[] = []
  const base = gitWorld(calls)
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(GIT_AGENTS), stderr: '' }), {}, (argv, cwd) => {
    const top = argv[3] ?? ''
    // myapp-a renamed old.py (committed); myapp-b changed old.py and, uncommitted, renamed docs/a.md to docs/b.md;
    // the main worktree renamed docs/a.md too. myapp has no merge base with the base here.
    if (argv[4] === 'merge-base' && top === R) return { exitCode: 1, stdout: '', stderr: '' }
    if (argv[4] === 'diff' && argv.includes('--name-status') && top === `${R}-a`) {
      return { exitCode: 0, stdout: ['R100', 'old.py', 'renamed.py', ''].join('\0'), stderr: '' }
    }
    if (argv[4] === 'diff' && argv.includes('--name-status') && top === `${R}-b`) {
      return { exitCode: 0, stdout: ['M', 'old.py', ''].join('\0'), stderr: '' }
    }
    if (argv[4] === 'status' && top === `${R}-b`) {
      return { exitCode: 0, stdout: ['# branch.head feat/b', '2 R. N... 100644 100644 100644 h1 h1 R100 docs/b.md', 'docs/a.md', ''].join('\0'), stderr: '' }
    }
    if (argv[4] === 'status' && top === R) {
      return { exitCode: 0, stdout: ['# branch.head staging', '2 R. N... 100644 100644 100644 h1 h1 R100 docs/c.md', 'docs/a.md', ''].join('\0'), stderr: '' }
    }

    return base(argv, cwd)
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.advance(5000)
  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  expect(listed.text).toContain('⚠ сблъсък: old.py и в line-b (myapp-b)')
  expect(listed.text).toContain('⚠ сблъсък: docs/a.md и в line-b (myapp-b)')
  // The rename is one uncommitted path, not two.
  expect(listed.text).toContain('⎇ feat/b · 1 некомитнати')
  expect(listed.text).toContain('⎇ staging · 1 некомитнати · без upstream · без база')
  expect(listed.text).not.toMatch(/feat\/a[^\n]*без база/)
})

test('FLEET_GIT=off after a scan clears its lines and collisions', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const calls: { argv: string[]; cwd?: string }[] = []
  const env: Record<string, string> = {}
  const files = { [`${HOME}/collisions.json`]: JSON.stringify(RULES) }
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(GIT_AGENTS), stderr: '' }), env, gitWorld(calls))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.advance(5000)
  const text = async () => (await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })).text
  expect(await text()).toContain('⎇ feat/a')
  expect(await text()).toContain('⚠ сблъсък')
  env.FLEET_GIT = 'off'
  await clock.advance(5000)
  const after = await text()
  expect(after).not.toContain('⎇')
  expect(after).not.toContain('сблъсък')
  const ran = calls.length
  await clock.advance(95_000)
  expect(calls.length).toBe(ran)
})

test('the poll starts a due git scan and does not wait for it', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const calls: { argv: string[]; cwd?: string }[] = []
  const answer = gitWorld(calls)
  // git status hangs until the test lets it go.
  let release = () => {}
  const held = new Promise<void>(resolve => {
    release = resolve
  })
  let agentsCalls = 0
  let statuses = 0
  world(
    on,
    {},
    async () => {
      agentsCalls += 1

      return { exitCode: 0, stdout: JSON.stringify(GIT_AGENTS), stderr: '' }
    },
    {},
    async (argv, cwd) => {
      if (argv[4] === 'status') {
        statuses += 1
        await held
      }

      return answer(argv, cwd) ?? { exitCode: 0, stdout: '', stderr: '' }
    },
  )
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const before = agentsCalls
  await clock.advance(5000)
  // The scan hangs on git status, and the next ticks still refresh the board.
  expect(statuses).toBe(1)
  await clock.advance(5000)
  await clock.advance(5000)
  expect(agentsCalls).toBe(before + 3)
  release()
})

// /ap-parallel and /ap-one-by-one runs, as scripts/run_progress.py writes them to runs/ beside the cross-check runs.
const task = (id: string, line: string, status: string, minutes = 1, title = '') => ({ id, line, status, title, since: ago(minutes) })
const QUEUE_RUN = {
  kind: 'parallel-queue',
  run: 'myapp-parallel-queue-20261130-0940',
  project: 'myapp',
  session: 'bbbb2222-app',
  title: '',
  status: 'running',
  total: 31,
  current: null,
  created: '2026-11-30T09:40:00+02:00',
  updated: ago(1),
  finished: null,
  lines: [
    { name: 'A', title: 'optimizer' },
    { name: 'B', title: 'migrations' },
    { name: 'C', title: 'exports' },
  ],
  tasks: [
    ...['A1', 'A2', 'A3', 'A4', 'A5', 'A6'].map(id => task(id, 'A', 'done')),
    task('AT-6b', 'A', 'running', 18),
    ...['B1', 'B2', 'B3', 'B4'].map(id => task(id, 'B', 'done')),
    task('B-4', 'B', 'held'),
    task('B-5 fix', 'B', 'fixup', 4),
    ...['C1', 'C2', 'C3', 'C4'].map(id => task(id, 'C', 'done')),
    task('D1', '', 'running'),
    task('D2', '', 'needs_decision'),
    task('D3', '', 'blocked'),
    task('D4', '', 'held'),
    task('D5', '', 'done'),
    task('D6', '', 'done'),
    task('D7', '', 'done'),
  ],
  reviews: [
    { task: 'A1', status: 'running', findings: 0 },
    { task: 'B1', status: 'running', findings: 0 },
    ...Array.from({ length: 14 }, (_, index) => ({ task: `R${index}`, status: 'done', findings: index < 5 ? 2 : 0 })),
  ],
}
const OBO_RUN = {
  kind: 'one-by-one',
  run: 'ai-router-one-by-one-20261130-1015',
  project: 'ai-router',
  status: 'running',
  total: 12,
  current: '5',
  created: '2026-11-30T10:15:00+02:00',
  updated: ago(2),
  tasks: [
    task('1', '', 'done'),
    task('2', '', 'done'),
    task('3', '', 'done'),
    task('4', '', 'later'),
    task('6', '', 'skipped'),
    task('5', '', 'running', 1, 'Rate limit на /v1/chat'),
  ],
}

test('Пускания: /ap-parallel and /ap-one-by-one runs at the top of the pane, in the band and in /fleet text', async ($, on) => {
  const files: Record<string, string> = {
    [`${HOME}/runs/myapp-review.json`]: JSON.stringify(RUN),
    [`${HOME}/runs/${QUEUE_RUN.run}.json`]: JSON.stringify(QUEUE_RUN),
    [`${HOME}/runs/${OBO_RUN.run}.json`]: JSON.stringify(OBO_RUN),
  }
  for (const [name, body] of Object.entries(SESSIONS)) files[`${HOME}/sessions/${name}`] = JSON.stringify(body)
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(AGENTS), stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const pane = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await pane.find({ type: 'Text', text: 'Пускания' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '▶ ap-parallel, режим опашка · myapp' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: 'от 09:40' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '  работи сега: 3 задачи' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '  📋 31  ✅ 17  🔄 3  ⏳ 7  ✋ 2  ⏸️ 2  ❌ 0' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '  🔍 ревю 2 сега · ✅ 14 минали · ⚠️ 5 с находки' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '  ▸ A optimizer  6/7  🔄 AT-6b  18 мин' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '  ▸ B migrations  5/6  🔄 B-5 fix  4 мин' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '  ▸ C exports  4/4  ✅ завършена' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '▶ ap-one-by-one · ai-router' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '  📋 12  🔄 5/12 «Rate limit на /v1/chat»' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: '  ✅ 3 направени · ⏳ 1 за по-късно · ⏭️ 1 пропуснати · ☑️ 0 вече затворени' })).toBeDefined()
  // The cross-check run keeps its card, and a progress run never becomes a card.
  expect(await pane.find({ type: 'Text', text: '2026-11-30-1200-review' })).toBeDefined()
  expect(await pane.find({ type: 'Text', text: QUEUE_RUN.run })).toBeUndefined()
  await pane.unmount()

  const band = await $.ui.mount({ ...BAND, surface: 'terminal', props: BAND_PROPS })
  expect(await band.find({ type: 'Text', text: /^Fleet: .* · one-by-one 5\/12 · parallel 17\/31 🔄3 ✋2$/ })).toBeDefined()
  await band.unmount()

  const listed = await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })
  // Runs still going first, the newest on top; the block comes before the session cards.
  expect(listed.text).toContain(
    '\n\nПускания\n▶ ap-one-by-one · ai-router  от 10:15\n  работи сега: точка 5 от 12\n  📋 12  🔄 5/12 «Rate limit на /v1/chat»\n',
  )
  expect(listed.text).toContain(
    '\n\n▶ ap-parallel, режим опашка · myapp  от 09:40\n  работи сега: 3 задачи\n  📋 31  ✅ 17  🔄 3  ⏳ 7  ✋ 2  ⏸️ 2  ❌ 0\n  🔍 ревю 2 сега · ✅ 14 минали · ⚠️ 5 с находки\n  ▸ A optimizer  6/7  🔄 AT-6b  18 мин\n',
  )
  expect(listed.text?.indexOf('Пускания')).toBeLessThan(listed.text?.indexOf('[otherapp]') ?? 0)
})

test('Пускания: a finished run shrinks to one line after 30 min and leaves after 4 h; broken and stale files are left out', async ($, on) => {
  const finished = (minutes: number) => ({ ...QUEUE_RUN, status: 'done', finished: ago(minutes), updated: ago(minutes) })
  const files: Record<string, string> = {
    [`${HOME}/runs/fresh.json`]: JSON.stringify({ ...finished(10), run: 'fresh', project: 'fresh' }),
    [`${HOME}/runs/old.json`]: JSON.stringify({ ...finished(45), run: 'old', project: 'old' }),
    [`${HOME}/runs/gone.json`]: JSON.stringify({ ...finished(5 * 60), run: 'gone', project: 'gone' }),
    [`${HOME}/runs/stale.json`]: JSON.stringify({ ...QUEUE_RUN, run: 'stale', project: 'stale', updated: ago(25 * 60) }),
    [`${HOME}/runs/odd.json`]: JSON.stringify({ kind: 'one-by-one', run: 'odd', project: 'odd', updated: ago(1), total: 'x', tasks: [null, 3, { id: 7 }, { id: '2', status: 'done' }], reviews: 'no', lines: {} }),
    [`${HOME}/runs/other.json`]: JSON.stringify({ kind: 'something-else', run: 'other', status: 'running', updated: ago(1) }),
  }
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: '[]', stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const listed = (await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })).text
  expect(listed).toContain('✓ ap-parallel, режим опашка · fresh  завърши 12:35\n  📋 31  ✅ 17')
  expect(listed).toContain('✓ ap-parallel, режим опашка · old · 17/31  завърши 12:00')
  expect(listed).not.toContain('old  завърши 12:00\n  📋')
  expect(listed).not.toContain('gone')
  expect(listed).not.toContain('stale')
  expect(listed).toContain('⏳ ap-one-by-one · odd\n  между задачи: нищо не работи в момента')
  expect(listed).toContain('  📋 1\n  ✅ 1 направени · ⏳ 0 за по-късно')
  expect(listed).not.toContain('something-else')
  expect(listed).not.toContain('other')

  // No run still going: nothing in the band.
  const band = await $.ui.mount({ ...BAND, surface: 'terminal', props: BAND_PROPS })
  expect(await band.find({ type: 'Text', text: /parallel \d/ })).toBeUndefined()
  expect(await band.find({ type: 'Text', text: /^Fleet: .* · one-by-one 1\/1$/ })).toBeDefined()
  await band.unmount()
})

test('a running cross-check run whose pid_started no longer matches /proc/PID/stat shows as stopped', async ($, on) => {
  const procStat = (start: number) => `4242 (python3) S ${'0 '.repeat(18)}${start} 0 0`
  const files: Record<string, string> = {
    '/proc/self/stat': procStat(100),
    '/proc/4242/stat': procStat(999999),
    [`${HOME}/runs/myapp-reused.json`]: JSON.stringify({
      ...RUN,
      run: 'reused-pid',
      waiting: {},
      pid: 4242,
      pid_started: 123456,
    }),
  }
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: '[]', stderr: '' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const listed = (await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })).text
  expect(listed).toContain('reused-pid')
  expect(listed).not.toContain('работи')
})

test(
  'groups in a fixed order, a stable order inside them, Hide forever, and project colours from the map or the name',
  { options: { projectColors: 'TSH=orange, alpha=red' } },
  async ($, on) => {
    const session = (sessionId: string, name: string, cwd: string, minutes: number, status = 'busy') => ({
      kind: 'interactive',
      sessionId,
      name,
      cwd,
      status,
      startedAt: NOW - minutes * 60_000,
    })
    const agents = [
      session('s-new', 'newer', '/work/beta', 20),
      session('s-old', 'older', '/work/TSH', 50),
      session('s-alpha', 'alpha-1', '/work/alpha', 30),
      session('s-launch', 'Linux-Dasboard', '/work/home', 90, 'idle'),
    ]
    const state = (id: string, minutes: number, extra: Record<string, unknown> = {}) =>
      JSON.stringify({ session_id: id, status: 'working', last_activity_at: ago(minutes), ...extra })
    const files: Record<string, string> = {
      [`${HOME}/sessions/s-new.json`]: state('s-new', 1),
      [`${HOME}/sessions/s-old.json`]: state('s-old', 10),
      [`${HOME}/sessions/s-launch.json`]: state('s-launch', 1, { status: 'idle' }),
    }
    const clock = mock.clock(on, { now: NOW })
    const { toasts } = world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(agents), stderr: '' }), {
      FLEET_PROJECT_COLORS: 'alpha=#123456',
      FLEET_LANG: '',
    })
    await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
    const text = async () => (await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })).text ?? ''
    const order = (listed: string) =>
      listed
        .split('\n')
        .map(line => /\] (\S+)/.exec(line)?.[1] ?? '')
        .filter(Boolean)

    // Running: by the session's start, oldest first, whatever the last activity says.
    expect(order(await text())).toEqual(['Linux-Dasboard', 'older', 'alpha-1', 'newer'])
    files[`${HOME}/sessions/s-old.json`] = state('s-old', 0)
    await clock.advance(5000)
    expect(order(await text())).toEqual(['Linux-Dasboard', 'older', 'alpha-1', 'newer'])
    // Only a change of group moves a card: a session that asks goes to the top.
    files[`${HOME}/sessions/s-alpha.json`] = state('s-alpha', 0, {
      status: 'waiting',
      waiting_since: ago(0),
      request: { id: 'req-a', kind: 'approval', action: 'Bash: ls' },
    })
    await clock.advance(5000)
    const asked = await text()
    expect(asked.indexOf('⏳ Waiting for you')).toBeLessThan(asked.indexOf('▶ Running'))
    expect(order(asked)).toEqual(['alpha-1', 'Linux-Dasboard', 'older', 'newer'])

    // The border is the project's: the person's map (FLEET_PROJECT_COLORS wins per project, a name becomes hex),
    // else a colour from the name's hash, which a new project on the board does not change.
    const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
    const border = async (id: string) => (await ui.find({ type: 'Box', key: id }))?.props?.borderColor
    expect(await border('s-old')).toBe('#ff8700')
    expect(await border('s-alpha')).toBe('#123456')
    const beta = await border('s-new')
    expect(['merged', 'autoAccept', 'planMode', 'ide', 'remember', 'claude']).toContain(beta)
    agents.push(session('s-aaa', 'first-name', '/work/aaa', 5))
    await clock.advance(5000)
    expect(await border('s-new')).toBe(beta)

    // Hide forever: by session id, never back on activity, shared through hidden-forever.json.
    await ui.press({ key: 's-launch:more' })
    await ui.press({ key: 's-launch:hide-forever' })
    expect(Object.keys(JSON.parse(files[`${HOME}/hidden-forever.json`] ?? '{}'))).toEqual(['s-launch'])
    expect(toasts).toContain('Linux-Dasboard: hidden for good; reappears only while it asks for you')
    // Activity after the hiding (10 min ahead of the clock), which brings a card hidden by Hide back.
    files[`${HOME}/sessions/s-launch.json`] = state('s-launch', -10)
    await clock.advance(5000)
    expect(await ui.find({ type: 'Button', key: 's-launch:more' })).toBeUndefined()
    expect(await ui.find({ type: 'Text', text: '1 hidden' })).toBeDefined()
    // Show hidden lists it, marked, with Show again.
    await ui.press({ key: 'show-hidden' })
    expect(await ui.find({ type: 'Text', text: ' · hidden for good' })).toBeDefined()
    expect(await ui.find({ type: 'Button', key: 's-launch:unhide' })).toBeDefined()
    await ui.press({ key: 'show-hidden' })
    // It comes back only while it asks the person something.
    files[`${HOME}/sessions/s-launch.json`] = state('s-launch', 0, {
      status: 'waiting',
      waiting_since: ago(0),
      request: { id: 'req-l', kind: 'approval', action: 'Bash: ls' },
    })
    await clock.advance(5000)
    expect(await ui.find({ type: 'Button', key: 's-launch:more' })).toBeDefined()
    // Activity after the hiding (10 min ahead of the clock), which brings a card hidden by Hide back.
    files[`${HOME}/sessions/s-launch.json`] = state('s-launch', -10)
    await clock.advance(5000)
    expect(await ui.find({ type: 'Button', key: 's-launch:more' })).toBeUndefined()
    // The band leaves it out too.
    const band = await $.ui.mount({ ...BAND, surface: 'terminal', props: BAND_PROPS })
    expect(await band.find({ type: 'Text', text: /^Fleet: 1 waiting for you · 3 running$/ })).toBeDefined()
    await band.unmount()
    // Show again takes it off the list.
    await ui.press({ key: 'show-hidden' })
    await ui.press({ key: 's-launch:unhide' })
    expect(JSON.parse(files[`${HOME}/hidden-forever.json`] ?? '{}')).toEqual({})
    await ui.press({ key: 'show-hidden' })
    // The control: activity after a plain Hide brings the card back.
    await clock.advance(15 * 60_000)
    await ui.press({ key: 's-launch:hide' })
    expect(await ui.find({ type: 'Button', key: 's-launch:more' })).toBeUndefined()
    files[`${HOME}/sessions/s-launch.json`] = state('s-launch', -20)
    await clock.advance(5000)
    expect(await ui.find({ type: 'Button', key: 's-launch:more' })).toBeDefined()
    // A hidden-forever.json that does not parse is never written over.
    files[`${HOME}/hidden-forever.json`] = '{broken'
    await ui.press({ key: 's-launch:hide-forever' })
    expect(files[`${HOME}/hidden-forever.json`]).toBe('{broken')
    await ui.unmount()
  },
)

test('English is the default UI language when FLEET_LANG is unset', async ($, on) => {
  const files: Record<string, string> = {
    [`${HOME}/runs/myapp-queue.json`]: JSON.stringify(QUEUE_RUN),
    [`${HOME}/sessions/bbbb2222-app.json`]: JSON.stringify(SESSIONS['bbbb2222-app.json']),
  }
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, files, async () => ({ exitCode: 0, stdout: JSON.stringify(AGENTS), stderr: '' }), { FLEET_LANG: '' })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const listed = (await $.command.run({ command: 'fleet', args: 'text', origin: { kind: 'composer' }, presentation })).text
  expect(listed).toContain('Runs\n')
  expect(listed).toContain('ap-parallel, queue mode')
  expect(listed).toContain('◐ waiting for YOU · approval')
  expect(listed).toContain('Asks: Bash: uv add python-dateutil')
})

test("the model may not write the panel's control files, however the path is spelled", async ($, on) => {
  on('clock.now', () => ({ value: NOW }))
  on('clock.every', () => ({ value: undefined }))
  world(on, {}, async () => ({ exitCode: 0, stdout: '[]', stderr: '' }))
  on('tool.check', () => ({ decision: 'allow' }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const check = async (input: Record<string, unknown>) =>
    ((await $.tool.check({ tool_use_id: 'tu-1', isReadOnly: false, input })) as { decision?: string }).decision

  // A command that first reads a control file and then writes it.
  expect(await check({ command: `cat ${HOME}/decisions/r.json; echo '{}' > ${HOME}/decisions/r.json` })).toBe('deny')
  expect(await check({ command: `echo on > ${HOME}/panel/s` })).toBe('deny')
  expect(await check({ command: `echo {} > ${HOME}/./decisions/r.json` })).toBe('deny')
  // A file tool path with /./, // or .. in it, and a tool whose path field names a control file.
  expect(await check({ file_path: `${HOME}/./decisions/r.json` })).toBe('deny')
  expect(await check({ file_path: `${HOME}//panel/s` })).toBe('deny')
  expect(await check({ file_path: `${HOME}/runs/../decisions/r.json` })).toBe('deny')
  expect(await check({ notebook_path: `${HOME}/./panel/s` })).toBe('deny')
  expect(await check({ path: `${HOME}/decisions/r.json` })).toBe('deny')

  // Text that only names the folder, a read, and files beside the control folders stay allowed.
  expect(await check({ command: 'git commit -m "docs: explain .claude-fleet/decisions and .claude-fleet/panel"' })).toBe('allow')
  expect(await check({ command: `cat ${HOME}/decisions/r.json` })).toBe('allow')
  expect(await check({ file_path: `${HOME}/sessions/s.json` })).toBe('allow')
  expect(await check({ path: '/work/docs/fleet-board.md' })).toBe('allow')
})
