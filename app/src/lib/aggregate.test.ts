import { describe, expect, it } from 'vitest'
import { buildRows, daily, dayMs, monthly, filterRows, flows, groupBy, monthPace, periodRange, streak, totals, wasteGroups } from './aggregate'
import { applyFilters, sortRows, type Col } from '../components/table'
import { runActiveSec } from './taskwork'
import type { Session, Snapshot, UsageRow } from './types'

const session = (id: string, over: Partial<Session>): Session => ({
  id, tool: 'claude', source: 'log', title: id, project: 'p1', projectFrom: 'klasor', start: '2026-11-01T10:00:00Z',
  end: '2026-11-01T11:00:00Z', activeMs: 60000, wallMs: 3600000, apiMs: 0, requests: 1, messages: 1, models: ['claude-opus-5-5'],
  modelFrom: null, efforts: [], tokens: null, estimatedInput: null, costUSD: 99, costHighUSD: null, costIsRange: false, costNote: null,
  unpriced: 0, coverage: 'tam', priceSource: null, providerCostUSD: null, forkTasks: 0, modelCosts: {}, tasks: [], analysis: null,
  ...over,
})

const row = (day: string, tool: 'claude' | 'codex', model: string, project: string, sid: string, calls: number, cost: number,
  compressed = 0): UsageRow => [day, tool, model, project, sid, calls, 100, 10, 0, 1000, cost, 0, compressed]

const snap = (rows: UsageRow[], sessions: Session[] = []): Snapshot => ({
  schema: 'token-counter/snapshot@2', version: 't', generatedAt: '2026-11-03T00:00:00Z', warmCache: false,
  pricing: { method: 'm', verifiedAt: 'd' }, config: { projectsRoot: '', configPath: '' },
  usage: {
    method: 'codeburn-0.9.27', columns: [], rows, unpricedModels: [], zstUnreadable: 0, imported: null,
    sessions: Object.fromEntries([...new Set(rows.map(r => r[4]))].map(id => {
      const r = rows.find(x => x[4] === id)!
      return [id, { tool: r[1], project: r[3], title: 'ledger ' + id, start: r[0] + 'T09:00:00Z', end: r[0] + 'T10:00:00Z' }]
    })),
  },
  sessions, limits: [], orkestra: { records: [] },
})

describe('buildRows (ledger)', () => {
  it('distinguishes a paused child with no active time from missing historical data', () => {
    const run = { session: session('child', { activeMs: 0 }), activeSec: 0, tokens: 0, usd: 0 }
    expect(runActiveSec(run)).toBe(3600)
    run.session.tasks = [{ start: Date.parse(run.session.start) / 1000, activeSec: 0, busy: [],
      end: null, tokens: 0, output: 0, toolCalls: 0, prompt: '', effort: null, estimated: false, costUSD: 0, unpriced: 0, modelCosts: {} }]
    expect(runActiveSec(run)).toBe(0)
  })

  it('folds a session the Claude app continued after compacting into the conversation that continues it', () => {
    const task = (start: number) => ({ start, end: start + 60, activeSec: 60 }) as unknown as Session['tasks'][number]
    const s = snap([row('2026-11-01', 'claude', 'm', 'p1', 'old', 3, 2), row('2026-11-05', 'claude', 'm', 'p1', 'new', 2, 1),
      row('2026-11-05', 'claude', 'm', 'p1', 'run', 1, 0.5)],
      [session('old', { title: 'Bug hunt', start: '2026-11-01T09:00:00Z', tasks: [task(100)], activeMs: 60000 }),
       session('new', { title: 'Bug hunt', start: '2026-11-05T09:00:00Z', tasks: [task(900)], activeMs: 60000, forkTasks: 5 })])
    s.usage!.sessions.new.continues = ['old']
    s.usage!.sessions.run.parent = 'old'
    const { rows, sessions, alias } = buildRows(s)
    expect([...sessions.keys()].sort()).toEqual(['new', 'run'])
    const n = sessions.get('new')!
    expect(n.requests).toBe(5)
    expect(n.costUSD).toBeCloseTo(3)
    expect(n.tasks.map(t => t.start)).toEqual([100, 900])
    expect(n.activeMs).toBe(120000)
    expect(n.forkTasks).toBe(0)
    expect(n.start).toBe('2026-11-01T09:00:00Z')
    expect(sessions.get('run')!.parent).toBe('new')
    expect(alias.get('old')).toBe('new')
    expect(rows.every(r => r.session.id !== 'old')).toBe(true)
  })

  const s = snap([
    row('2026-11-01', 'claude', 'claude-opus-5-5', 'p1', 'a', 3, 2.5),
    row('2026-11-02', 'claude', 'claude-haiku-5-5', 'p1', 'a', 2, 0.5),
    row('2026-11-02', 'codex', 'gpt-6.1-sol', 'p2', 'c', 4, 2, 1),
  ], [session('a', { title: 'detail title', tasks: [{ start: Date.parse('2026-11-01T10:00:00') / 1000, end: null,
    activeSec: 90, tokens: 1, output: 1, toolCalls: 0, prompt: '', effort: null, estimated: false, costUSD: 0, unpriced: 0,
    modelCosts: {} }] })])

  it('session totals are re-derived from the ledger, details are kept', () => {
    const { rows, sessions } = buildRows(s)
    expect(totals(rows).usd).toBeCloseTo(5, 6)
    expect(totals(rows).requests).toBe(9)
    const a = sessions.get('a')!
    expect(a.costUSD).toBeCloseTo(3, 6)
    expect(a.title).toBe('detail title')
    expect(a.models).toEqual(['claude-opus-5-5', 'claude-haiku-5-5'])
    expect(sessions.get('c')!.title).toBe('ledger c')
    expect(totals(rows).activeSec).toBe(90)
  })

  it('compressed Codex rows can be left out (CodeBurn fresh-parse parity)', () => {
    const { rows, sessions } = buildRows(s, { includeCompressed: false })
    expect(totals(rows).usd).toBeCloseTo(3, 6)
    expect(sessions.has('c')).toBe(false)
  })
})

describe('CodeBurn import rows', () => {
  it('flag 2 joins the default mode, flag 3 the CodeBurn mode, never both', () => {
    const s = snap([
      row('2026-07-01', 'claude', 'claude-opus-5', 'p', 'a', 2, 1),
      row('2026-07-01', 'codex', 'gpt-6.1-sol', 'p', 'z', 5, 4, 1),
      row('2026-07-01', 'claude', 'claude-opus-5', 'CodeBurn', 'codeburn:2026-07-01:claude', 3, 6, 2),
      row('2026-07-01', 'claude', 'claude-opus-5', 'CodeBurn', 'codeburn:2026-07-01:claude', 4, 8, 3),
    ])
    expect(totals(buildRows(s).rows).usd).toBeCloseTo(11)
    expect(totals(buildRows(s, { includeCompressed: false }).rows).usd).toBeCloseTo(9)
    expect(buildRows(s).rows.filter(r => r.imported)).toHaveLength(1)
  })
})

describe('periods and rollups', () => {
  const { rows } = buildRows(snap([
    row('2026-11-01', 'claude', 'claude-opus-5-5', 'p1', 'a', 1, 1),
    row('2026-11-02', 'codex', 'gpt-6.1-sol', 'p2', 'c', 1, 2),
    row('2026-10-03', 'claude', 'claude-opus-5-5', 'p1', 'old', 1, 7),
  ]))
  const now = new Date(2026, 10, 2, 12).getTime()

  it('uses CodeBurn windows: 30D starts 30 days before today, 7D 7 days', () => {
    expect(new Date(periodRange('30d', now).from).getDate()).toBe(3)
    expect(new Date(periodRange('7d', now).from).getDate()).toBe(26)
    expect(totals(filterRows(rows, periodRange('30d', now), 'all')).usd).toBeCloseTo(10)
    expect(new Date(periodRange('6m', now).from).getMonth()).toBe(4)
  })

  it('filters by period and tool', () => {
    expect(totals(filterRows(rows, periodRange('today', now), 'all')).usd).toBeCloseTo(2)
    expect(totals(filterRows(rows, periodRange('7d', now), 'claude')).usd).toBeCloseTo(1)
    expect(totals(filterRows(rows, periodRange('all', now), 'all')).sessions).toBe(3)
  })

  it('daily buckets cover the range and flows go model → project', () => {
    const r = periodRange('7d', now)
    const sub = filterRows(rows, r, 'all')
    const d = daily(sub, r, m => (m.includes('gpt') ? 'gpt' : 'opus'))
    expect(d).toHaveLength(8)
    expect(d.reduce((a, b) => a + b.usd, 0)).toBeCloseTo(3)
    expect(flows(sub, x => x.model, x => x.session.project)).toEqual([
      { from: 'gpt-6.1-sol', to: 'p2', usd: 2 }, { from: 'claude-opus-5-5', to: 'p1', usd: 1 }])
    expect(groupBy(sub, x => x.session.project).map(g => g.key)).toEqual(['p2', 'p1'])
  })

  it('streak counts consecutive days and month pace projects linearly', () => {
    expect(streak(rows, now)).toEqual({ current: 2, longest: 2 })
    const p = monthPace(rows, now)
    expect(p.mtd).toBeCloseTo(3)
    expect(p.projected).toBeGreaterThan(p.mtd)
  })
})

describe('table sort + filters', () => {
  interface R { name: string; cost: number | null; proj: string }
  const data: R[] = [{ name: 'b', cost: 2, proj: 'x' }, { name: 'a', cost: null, proj: 'y' }, { name: 'c', cost: 9, proj: 'x' }]
  const cols: Col<R>[] = [
    { id: 'name', label: 'n', kind: 'text', value: r => r.name },
    { id: 'cost', label: 'c', kind: 'num', value: r => r.cost },
    { id: 'proj', label: 'p', kind: 'cat', value: r => r.proj },
  ]
  it('sorts both ways with nulls last', () => {
    expect(sortRows(data, cols, { id: 'cost', dir: 'desc' }).map(r => r.name)).toEqual(['c', 'b', 'a'])
    expect(sortRows(data, cols, { id: 'cost', dir: 'asc' }).map(r => r.name)).toEqual(['b', 'c', 'a'])
    expect(sortRows(data, cols, { id: 'name', dir: 'asc' }).map(r => r.name)).toEqual(['a', 'b', 'c'])
  })
  it('checklist and range filters combine', () => {
    expect(applyFilters(data, cols, { proj: { kind: 'cat', values: ['x'] } }).map(r => r.name)).toEqual(['b', 'c'])
    expect(applyFilters(data, cols, { proj: { kind: 'cat', values: ['x'] }, cost: { kind: 'range', min: 3, max: 10 } })
      .map(r => r.name)).toEqual(['c'])
  })
})

describe('waste', () => {
  it('excludes forked sessions from totals', () => {
    const a = { version: 'v1', source: 's', context: { measure: '', scope: '', recordedTokens: 0, parts: [], note: '' },
      waste: [{ id: 'tekrar-okuma', title: 'x', detail: '', tokens: 100, level: 'orta', fix: '' }],
      efficiency: { editTurns: 0, oneShotTurns: 0, retries: 0, toolCalls: 0, reads: 0, edits: 0, byModel: [] } }
    const g = wasteGroups([session('a', { analysis: a }), session('f', { analysis: a, forkTasks: 3 })])
    expect(g).toHaveLength(1)
    expect(g[0].sessions).toBe(1)
    expect(g[0].tokens).toBe(100)
  })
})

describe('menu bar unread', () => {
  it('app read state wins; local clicks and the baseline still apply', async () => {
    const { isUnread } = await import('../tray/Tray')
    const s = { id: 'a', tool: 'claude' as const, title: '', project: '', state: 'done' as const, updatedMs: 2000,
      endedMs: 2000, waitingFor: null, openable: true, appRead: null as boolean | null }
    expect(isUnread(s, {}, 1000)).toBe(true)
    expect(isUnread({ ...s, appRead: true }, {}, 1000)).toBe(false)     // read in Claude / Codex
    expect(isUnread({ ...s, appRead: false }, { a: 2000 }, 1000)).toBe(false) // clicked here
    expect(isUnread(s, {}, 3000)).toBe(false)                           // finished before first run
    expect(isUnread({ ...s, state: 'running' }, {}, 0)).toBe(false)
  })
})

describe('monthly', () => {
  it('keeps the total and splits by calendar month', () => {
    const day = (d: string, usd: number) => ({ day: d, ms: dayMs(d), usd, byFamily: { opus: usd }, tokens: 1 })
    const out = monthly([day('2026-11-30', 2), day('2026-12-01', 3), day('2026-12-31', 4), day('2027-01-01', 5)])
    expect(out.map(m => [m.day, m.usd, m.byFamily.opus])).toEqual([['2026-11', 2, 2], ['2026-12', 7, 7], ['2027-01', 5, 5]])
  })
})
