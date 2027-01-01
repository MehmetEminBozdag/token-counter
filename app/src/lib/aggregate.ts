// Period rollups over the core snapshot. The core prices every call once with CodeBurn's rules (usage ledger:
// day × tool × model × project × session); this layer only slices those rows, so switching period/tool is instant.
import type { ModelCost, Session, Snapshot, Tool, UsageSession } from './types'

export type PeriodId = 'today' | '7d' | '30d' | 'month' | '6m' | 'all'
export type ToolFilter = 'all' | Tool
export interface Range { from: number; to: number } // ms, [from, to)

const DAY = 86_400_000

export function startOfDay(ms: number): number {
  const d = new Date(ms)
  d.setHours(0, 0, 0, 0)
  return d.getTime()
}

export function dayKey(ms: number): string {
  const d = new Date(ms)
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${m}-${day}`
}

export function dayMs(key: string): number {
  const [y, m, d] = key.split('-').map(Number)
  return new Date(y, m - 1, d).getTime()
}

export function addDays(ms: number, n: number): number {
  const d = new Date(ms)
  d.setDate(d.getDate() + n)
  return d.getTime()
}

/** Same windows as CodeBurn (cli-date.ts): 7D/30D start that many days before today's midnight, 6M at the first
 *  day of the month six months back, Month at the 1st; all end at the end of today. */
export function periodRange(p: PeriodId, now = Date.now()): Range {
  const today = startOfDay(now)
  const to = addDays(today, 1)
  const d = new Date(today)
  switch (p) {
    case 'today': return { from: today, to }
    case '7d': return { from: addDays(today, -7), to }
    case '30d': return { from: addDays(today, -30), to }
    case 'month': return { from: new Date(d.getFullYear(), d.getMonth(), 1).getTime(), to }
    case '6m': return { from: new Date(d.getFullYear(), d.getMonth() - 6, 1).getTime(), to }
    case 'all': return { from: 0, to }
  }
}

/** One ledger bucket: calls of one model in one session on one local day. */
export interface Row {
  ts: number // local midnight of `day`
  day: string
  session: Session
  model: string
  usd: number | null
  requests: number
  input: number
  output: number
  cacheRead: number
  cacheWrite: number
  tokens: number
  activeSec: number
  unpriced: number
  estimated: boolean
  compressed: boolean
  /** From the one-time CodeBurn day-history import (raw log gone). */
  imported: boolean
  /** Git branch the calls ran on; '' = unknown (no repo, detached HEAD, Antigravity, imported history). */
  branch: string
}

function emptyCost(): ModelCost {
  return { usd: 0, requests: 0, input: 0, output: 0, cacheWrite: 0, cacheRead: 0, missing: 0 }
}

export function sessionTime(s: Session): number {
  const t = Date.parse(s.end || s.start)
  return Number.isFinite(t) ? t : 0
}

function stubSession(id: string, u: UsageSession): Session {
  return {
    id, tool: u.tool, source: 'log', title: u.title, project: u.project, projectFrom: 'klasor', start: u.start,
    end: u.end, activeMs: 0, wallMs: 0, apiMs: 0, requests: 0, messages: 0, models: [], modelFrom: null, efforts: [],
    tokens: null, estimatedInput: null, costUSD: 0, costHighUSD: null, costIsRange: false, costNote: null, unpriced: 0,
    coverage: 'tam', priceSource: null, providerCostUSD: null, forkTasks: 0, modelCosts: {}, tasks: [], analysis: null, subagents: null,
  }
}

export interface BuildOpts { includeCompressed: boolean }

/** The Claude app carries a compacted conversation on under a new session id (`continues` in the ledger). The
 *  earlier sessions fold into the latest one, which is the conversation the app opens: old id → that id. When two
 *  sessions claim the same one (a later fork also names its ancestors), the earliest continuation wins. */
export function continuations(sessions: Record<string, UsageSession>): Map<string, string> {
  const claim = new Map<string, string>()
  for (const [sid, m] of Object.entries(sessions)) {
    for (const old of m.continues ?? []) {
      if (old === sid) continue
      const cur = claim.get(old)
      if (!cur || (m.start || '') < (sessions[cur]?.start || '')) claim.set(old, sid)
    }
  }
  const alias = new Map<string, string>()
  for (const old of claim.keys()) {
    let x = old
    for (let i = 0; i < 32 && claim.has(x); i++) x = claim.get(x)!
    if (x !== old && !claim.has(x)) alias.set(old, x)
  }
  return alias
}

/** One detail out of a conversation's sessions (oldest first): tasks in order, times summed, the latest's title. */
function mergeDetails(parts: Session[]): Session {
  const last = parts[parts.length - 1]
  const start = parts.map(p => p.start).filter(Boolean).sort()[0] ?? last.start
  const end = parts.map(p => p.end).filter(Boolean).sort().pop() ?? last.end
  return {
    ...last, start, end,
    title: last.title || parts.find(p => p.title)?.title || '',
    activeMs: parts.reduce((a, p) => a + (p.activeMs || 0), 0),
    apiMs: parts.reduce((a, p) => a + (p.apiMs || 0), 0),
    wallMs: Math.max(0, Date.parse(end) - Date.parse(start)) || last.wallMs,
    messages: parts.reduce((a, p) => a + (p.messages || 0), 0),
    tasks: parts.flatMap(p => p.tasks).sort((a, b) => (a.start ?? 0) - (b.start ?? 0)),
    forkTasks: 0, // the history it repeats was dropped as copies; it is one conversation, not a fork
  }
}

/** Ledger rows joined with the session details (title, tasks, analysis). Session totals are re-derived from the
 *  ledger so every view sums to the same CodeBurn-rule numbers. */
export function buildRows(snap: Snapshot, opts: BuildOpts = { includeCompressed: true }):
  { rows: Row[]; sessions: Map<string, Session>; alias: Map<string, string> } {
  const detail = new Map(snap.sessions.map(s => [s.id, s]))
  const sessions = new Map<string, Session>()
  const rows: Row[] = []
  const usage = snap.usage
  if (!usage) return { rows, sessions, alias: new Map() }
  const alias = continuations(usage.sessions)
  const fold = (id: string | null | undefined) => (id ? alias.get(id) ?? id : null)
  const members = new Map<string, string[]>() // conversation → its sessions, oldest first
  for (const [old, root] of alias) members.set(root, [...(members.get(root) ?? [root]), old])
  for (const [root, ids] of members) {
    ids.sort((a, b) => (usage.sessions[a]?.start || '').localeCompare(usage.sessions[b]?.start || ''))
    const parts = ids.map(id => detail.get(id)).filter((d): d is Session => !!d)
    if (parts.length) detail.set(root, { ...mergeDetails(parts), id: root })
  }
  for (const u of usage.rows) {
    const [day, tool, model, project, rawSid, calls, input, output, cacheWrite, cacheRead, cost, unpriced, flag, branch] = u
    if ((flag === 1 || flag === 2) && !opts.includeCompressed) continue
    if (flag === 3 && opts.includeCompressed) continue
    const sid = fold(rawSid)!
    let s = sessions.get(sid)
    if (!s) {
      const own = usage.sessions[sid] ?? { tool, project, title: '', start: '', end: '' }
      const fam = (members.get(sid) ?? []).map(id => usage.sessions[id]).filter(Boolean)
      const meta = fam.length ? { ...own, start: fam.map(m => m.start).filter(Boolean).sort()[0] ?? own.start,
        end: fam.map(m => m.end).filter(Boolean).sort().pop() ?? own.end } : own
      const d = detail.get(sid)
      s = d
        ? { ...d, tool, project: d.project || meta.project, title: d.title || meta.title, start: meta.start || d.start,
            end: meta.end || d.end, requests: 0, costUSD: 0, costIsRange: false, costHighUSD: null, unpriced: 0,
            tokens: { input: 0, output: 0, cacheWrite: 0, cacheRead: 0, total: 0 }, modelCosts: {} }
        : stubSession(sid, { ...meta, tool, project: meta.project || project })
      s.tokens ??= { input: 0, output: 0, cacheWrite: 0, cacheRead: 0, total: 0 }
      s.forkOf = fold(meta.forkOf) === sid ? null : fold(meta.forkOf)
      s.parent = fold(meta.parent) === sid ? null : fold(meta.parent)
      if (!s.activeMs && meta.activeMs) s.activeMs = meta.activeMs
      sessions.set(sid, s)
    }
    s.requests += calls
    s.costUSD = (s.costUSD ?? 0) + cost
    s.unpriced += unpriced
    const tk = s.tokens!
    tk.input += input; tk.output += output; tk.cacheWrite += cacheWrite; tk.cacheRead += cacheRead
    tk.total += input + output + cacheWrite + cacheRead
    const mc = (s.modelCosts[model] ??= emptyCost())
    mc.usd = (mc.usd ?? 0) + cost; mc.requests += calls; mc.input += input; mc.output += output
    mc.cacheWrite += cacheWrite; mc.cacheRead += cacheRead; mc.missing += unpriced
    rows.push({ ts: dayMs(day), day, session: s, model, usd: cost, requests: calls, input, output, cacheRead, cacheWrite,
      tokens: input + output + cacheRead + cacheWrite, activeSec: 0, unpriced, estimated: model === 'gpt-reserve',
      compressed: flag === 1, imported: flag >= 2, branch: branch ?? '' })
  }
  for (const s of sessions.values()) {
    s.models = Object.entries(s.modelCosts).filter(([m]) => m !== '<synthetic>')
      .sort((a, b) => (b[1].usd ?? 0) - (a[1].usd ?? 0)).map(([m]) => m)
  }
  // Active time comes from the session details (task timings); attach it to that session-day's first row.
  const first = new Map<string, Row>()
  for (const r of rows) { const k = r.session.id + '|' + r.day; if (!first.has(k)) first.set(k, r) }
  for (const s of sessions.values()) {
    for (const t of s.tasks) {
      if (t.start == null || !t.activeSec) continue
      const r = first.get(s.id + '|' + dayKey(t.start * 1000))
      if (r) r.activeSec += t.activeSec
    }
  }
  return { rows, sessions, alias }
}

export function filterRows(rows: Row[], range: Range, tool: ToolFilter): Row[] {
  return rows.filter(r => r.ts >= range.from && r.ts < range.to && (tool === 'all' || r.session.tool === tool))
}

export interface Totals {
  usd: number
  requests: number
  input: number
  output: number
  cacheRead: number
  cacheWrite: number
  tokens: number
  activeSec: number
  unpriced: number
  sessions: number
  activeDays: number
  estimatedShare: number // share of cost from estimated/summary rows
}

export function totals(rows: Row[]): Totals {
  const t: Totals = { usd: 0, requests: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, tokens: 0, activeSec: 0,
    unpriced: 0, sessions: 0, activeDays: 0, estimatedShare: 0 }
  const ses = new Set<string>()
  const days = new Set<string>()
  let est = 0
  for (const r of rows) {
    t.usd += r.usd ?? 0; t.requests += r.requests; t.input += r.input; t.output += r.output
    t.cacheRead += r.cacheRead; t.cacheWrite += r.cacheWrite; t.tokens += r.tokens; t.activeSec += r.activeSec
    t.unpriced += r.unpriced
    if (r.estimated) est += r.usd ?? 0
    ses.add(r.session.id); days.add(r.day)
  }
  t.sessions = ses.size
  t.activeDays = days.size
  t.estimatedShare = t.usd > 0 ? est / t.usd : 0
  t.requests = Math.round(t.requests)
  return t
}

/** CodeBurn's cache hit: reads over reads + fresh input (cache writes are not part of the denominator). */
export function cacheHitRate(t: Pick<Totals, 'input' | 'cacheRead'>): number | null {
  const den = t.input + t.cacheRead
  return den > 0 ? t.cacheRead / den : null
}

export interface DayBucket { day: string; ms: number; usd: number; byFamily: Record<string, number>; tokens: number }

/** Today by local hour (24 buckets), or null when the snapshot has no hourly data for today (e.g. after midnight
 *  before the next refresh). Same compressed-log rule as buildRows. */
export function hourly(snap: Snapshot, tool: ToolFilter, includeCompressed: boolean, familyOf: (model: string) => string): DayBucket[] | null {
  const h = snap.usage?.hourly
  const today = startOfDay(Date.now())
  if (!h || h.day !== dayKey(today)) return null
  const out: DayBucket[] = Array.from({ length: 24 }, (_, i) => ({ day: 'H' + String(i).padStart(2, '0'), ms: today + i * 3_600_000, usd: 0, byFamily: {}, tokens: 0 }))
  for (const [hour, tl, model, , input, output, cacheWrite, cacheRead, cost, z] of h.rows) {
    if ((z === 1 && !includeCompressed) || (tool !== 'all' && tl !== tool)) continue
    const b = out[hour]
    if (!b) continue
    b.usd += cost
    b.tokens += input + output + cacheWrite + cacheRead
    const f = familyOf(model)
    b.byFamily[f] = (b.byFamily[f] ?? 0) + cost
  }
  return out
}

export function daily(rows: Row[], range: Range, familyOf: (model: string) => string): DayBucket[] {
  const firstRow = rows.reduce((m, r) => Math.min(m, r.ts), Infinity)
  const from = range.from > 0 ? range.from : (Number.isFinite(firstRow) ? startOfDay(firstRow) : startOfDay(Date.now()))
  const out: DayBucket[] = []
  const idx = new Map<string, DayBucket>()
  for (let d = from; d < range.to; d = addDays(d, 1)) {
    const b: DayBucket = { day: dayKey(d), ms: d, usd: 0, byFamily: {}, tokens: 0 }
    out.push(b)
    idx.set(b.day, b)
  }
  for (const r of rows) {
    const b = idx.get(r.day)
    if (!b) continue
    const u = r.usd ?? 0
    b.usd += u
    b.tokens += r.tokens
    const f = familyOf(r.model)
    b.byFamily[f] = (b.byFamily[f] ?? 0) + u
  }
  return out
}

/** More daily bars than this do not fit a panel (they were clipped at the right, newest first): show months. */
export const MAX_DAILY = 92

export function monthly(days: DayBucket[]): DayBucket[] {
  const out = new Map<string, DayBucket>()
  for (const d of days) {
    const key = d.day.slice(0, 7)
    let m = out.get(key)
    if (!m) { m = { day: key, ms: d.ms, usd: 0, byFamily: {}, tokens: 0 }; out.set(key, m) }
    m.usd += d.usd
    m.tokens += d.tokens
    for (const [f, v] of Object.entries(d.byFamily)) m.byFamily[f] = (m.byFamily[f] ?? 0) + v
  }
  return [...out.values()]
}

export interface Group { key: string; usd: number; tokens: number; requests: number; unpriced: number; sessions: number; input: number;
  output: number; cacheRead: number; cacheWrite: number; activeSec: number; lastTs: number }

export function groupBy(rows: Row[], keyOf: (r: Row) => string): Group[] {
  const m = new Map<string, Group & { ses: Set<string> }>()
  for (const r of rows) {
    const k = keyOf(r)
    let g = m.get(k)
    if (!g) {
      g = { key: k, usd: 0, tokens: 0, requests: 0, unpriced: 0, sessions: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0,
        activeSec: 0, lastTs: 0, ses: new Set() }
      m.set(k, g)
    }
    g.usd += r.usd ?? 0; g.tokens += r.tokens; g.requests += r.requests; g.input += r.input; g.output += r.output
    g.unpriced += r.unpriced
    g.cacheRead += r.cacheRead; g.cacheWrite += r.cacheWrite; g.activeSec += r.activeSec
    g.lastTs = Math.max(g.lastTs, r.ts)
    g.ses.add(r.session.id)
  }
  return [...m.values()].map(({ ses, ...g }) => ({ ...g, sessions: ses.size, requests: Math.round(g.requests) }))
    .sort((a, b) => b.usd - a.usd || b.tokens - a.tokens)
}

export interface Flow { from: string; to: string; usd: number }

/** Model → project cost matrix for the Sankey. Small links are folded into "Other" on each side. */
export function flows(rows: Row[], fromOf: (r: Row) => string, toOf: (r: Row) => string, maxEach = 8): Flow[] {
  const fromTot = groupBy(rows, fromOf).map(g => g.key)
  const toTot = groupBy(rows, toOf).map(g => g.key)
  const keepFrom = new Set(fromTot.slice(0, maxEach))
  const keepTo = new Set(toTot.slice(0, maxEach))
  const m = new Map<string, Flow>()
  for (const r of rows) {
    const u = r.usd ?? 0
    if (u <= 0) continue
    const f = keepFrom.has(fromOf(r)) ? fromOf(r) : '__other'
    const t = keepTo.has(toOf(r)) ? toOf(r) : '__other'
    const k = f + '\u0000' + t
    const e = m.get(k) ?? { from: f, to: t, usd: 0 }
    e.usd += u
    m.set(k, e)
  }
  return [...m.values()].sort((a, b) => b.usd - a.usd)
}

/** Sessions touched by the filtered rows, newest first, with in-period cost. */
export function sessionsIn(rows: Row[]) {
  const m = new Map<string, { session: Session; usd: number; requests: number; unpriced: number; tokens: number; lastTs: number }>()
  for (const r of rows) {
    const e = m.get(r.session.id) ?? { session: r.session, usd: 0, requests: 0, unpriced: 0, tokens: 0, lastTs: 0 }
    e.usd += r.usd ?? 0
    e.requests += r.requests
    e.unpriced += r.unpriced
    e.tokens += r.tokens
    e.lastTs = Math.max(e.lastTs, r.ts)
    m.set(r.session.id, e)
  }
  return [...m.values()].sort((a, b) => b.lastTs - a.lastTs)
}

export interface Streak { current: number; longest: number }

export function streak(rows: Row[], now = Date.now()): Streak {
  const days = new Set(rows.filter(r => (r.usd ?? 0) > 0 || r.tokens > 0).map(r => r.day))
  let current = 0
  let d = startOfDay(now)
  if (!days.has(dayKey(d))) d = addDays(d, -1) // today not started yet does not break the streak
  while (days.has(dayKey(d))) { current++; d = addDays(d, -1) }
  const sorted = [...days].sort()
  let longest = 0, run = 0, prev = ''
  for (const k of sorted) {
    const p = new Date(k + 'T00:00:00')
    run = prev && dayKey(addDays(p.getTime(), -1)) === prev ? run + 1 : 1
    longest = Math.max(longest, run)
    prev = k
  }
  return { current, longest }
}

/** Month-to-date spend and a linear projection to month end (honest: labelled as projection). */
export function monthPace(rows: Row[], now = Date.now()) {
  const d = new Date(now)
  const monthStart = new Date(d.getFullYear(), d.getMonth(), 1).getTime()
  const nextMonth = new Date(d.getFullYear(), d.getMonth() + 1, 1).getTime()
  const prevStart = new Date(d.getFullYear(), d.getMonth() - 1, 1).getTime()
  // Same elapsed span of the previous month, so a partial month is not compared with a full one.
  const prevCut = Math.min(monthStart, prevStart + (now - monthStart))
  let mtd = 0, prev = 0, requests = 0, unpriced = 0, prevUnpriced = 0
  for (const r of rows) {
    if (r.ts >= monthStart && r.ts < nextMonth) {
      mtd += r.usd ?? 0
      requests += r.requests
      unpriced += r.unpriced
    } else if (r.ts >= prevStart && r.ts < prevCut) {
      prev += r.usd ?? 0
      prevUnpriced += r.unpriced
    }
  }
  const elapsed = Math.max(1, (now - monthStart) / DAY)
  const total = (nextMonth - monthStart) / DAY
  return { mtd, current: { usd: mtd, requests, unpriced }, projected: (mtd / elapsed) * total, prevMonth: prev, prevUnpriced }
}

export interface WasteGroup { id: string; title: string; fix: string; level: string; sessions: number; tokens: number;
  examples: Session[] }

const LEVEL_RANK: Record<string, number> = { yuksek: 3, high: 3, orta: 2, medium: 2, dusuk: 1, low: 1 }

/** Waste signals from sessions in the period. Fork sessions are excluded (their content duplicates the original). */
export function wasteGroups(sessions: Session[]): WasteGroup[] {
  const m = new Map<string, WasteGroup>()
  for (const s of sessions) {
    if (s.forkTasks > 0 || !s.analysis) continue
    for (const w of s.analysis.waste) {
      const g = m.get(w.id) ?? { id: w.id, title: w.title, fix: w.fix, level: w.level, sessions: 0, tokens: 0, examples: [] }
      g.sessions++
      g.tokens += w.tokens
      if ((LEVEL_RANK[w.level] ?? 0) > (LEVEL_RANK[g.level] ?? 0)) g.level = w.level
      if (g.examples.length < 5) g.examples.push(s)
      m.set(w.id, g)
    }
  }
  return [...m.values()].sort((a, b) => (LEVEL_RANK[b.level] ?? 0) - (LEVEL_RANK[a.level] ?? 0) || b.tokens - a.tokens)
}

export interface ModelEfficiency { model: string; editTurns: number; oneShotTurns: number; retries: number; toolCalls: number;
  sessions: number }

export function modelEfficiency(sessions: Session[]): Map<string, ModelEfficiency> {
  const m = new Map<string, ModelEfficiency>()
  for (const s of sessions) {
    if (s.forkTasks > 0 || !s.analysis) continue
    for (const e of s.analysis.efficiency.byModel) {
      const g = m.get(e.model) ?? { model: e.model, editTurns: 0, oneShotTurns: 0, retries: 0, toolCalls: 0, sessions: 0 }
      g.editTurns += e.editTurns; g.oneShotTurns += e.oneShotTurns; g.retries += e.retries; g.toolCalls += e.toolCalls
      g.sessions++
      m.set(e.model, g)
    }
  }
  return m
}

/** Activity heatmap cells for the last `weeks` weeks ending today (Mon-first columns). */
export function heatmap(rows: Row[], weeks = 18, now = Date.now()): { day: string; ms: number; usd: number }[][] {
  const per = new Map<string, number>()
  for (const r of rows) per.set(r.day, (per.get(r.day) ?? 0) + (r.usd ?? 0) + (r.tokens > 0 && !(r.usd) ? 1e-9 : 0))
  const today = startOfDay(now)
  const dow = (new Date(today).getDay() + 6) % 7 // Mon=0
  const start = addDays(today, -(weeks - 1) * 7 - dow)
  const cols: { day: string; ms: number; usd: number }[][] = []
  for (let w = 0; w < weeks; w++) {
    const col = []
    for (let i = 0; i < 7; i++) {
      const ms = addDays(start, w * 7 + i)
      if (ms > today) break
      const k = dayKey(ms)
      col.push({ day: k, ms, usd: per.get(k) ?? 0 })
    }
    cols.push(col)
  }
  return cols
}
