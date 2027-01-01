// What the signal panels and the plan cards show, from the ledger's signal data. Pure, so it can be tested.
import type { Range, ToolFilter } from './aggregate'
import type { PastWindow, Session, Signals } from './types'

interface SessionCost { session: Session; usd: number; requests: number }

const within = (toolFilter: ToolFilter, tool: string) => toolFilter === 'all' || toolFilter === tool

/** Finished limit windows of the last `days` days: how much of each was used before it reset. */
export function unusedWindows(windows: PastWindow[], tool: string, minutes: number, now = Date.now(), days = 14) {
  const list = windows.filter(w => w.tool === tool && w.minutes === minutes && w.resetsAt * 1000 <= now && w.resetsAt * 1000 > now - days * 86_400_000)
    .sort((a, b) => b.resetsAt - a.resetsAt)
  if (!list.length) return null
  const used = list.reduce((a, w) => a + Math.min(100, w.usedPercent), 0) / list.length
  return { list, used, unused: 100 - used, full: list.filter(w => w.usedPercent >= 100).length, estimated: list.some(w => w.estimated) }
}

/** Conversations by what they spent on requests carrying a very large context. */
export function longChats(long: Signals['long'], range: Range, tool: ToolFilter, dayMs: (d: string) => number, fold: (id: string) => string) {
  const m = new Map<string, { id: string; usd: number; calls: number }>()
  for (const [day, t, sid, calls, usd] of long) {
    const ts = dayMs(day)
    if (ts < range.from || ts >= range.to || !within(tool, t)) continue
    const id = fold(sid)
    const e = m.get(id) ?? { id, usd: 0, calls: 0 }
    e.usd += usd; e.calls += calls
    m.set(id, e)
  }
  const list = [...m.values()].sort((a, b) => b.usd - a.usd)
  return { list, usd: list.reduce((a, x) => a + x.usd, 0) }
}

export const SMALL_CALLS = 15
export const SMALL_OUTPUT = 15_000
/** Short conversations run on the expensive Claude models (Opus, Fable): Sonnet costs about half per token or less. */
export function smallOnExpensive(sessions: SessionCost[]) {
  const list = sessions.filter(s => s.session.tool === 'claude' && s.requests > 0 && s.requests <= SMALL_CALLS && (s.session.tokens?.output ?? 0) <= SMALL_OUTPUT
    && /opus|fable/.test(s.session.models[0] ?? '')).sort((a, b) => b.usd - a.usd)
  const usd = list.reduce((a, s) => a + s.usd, 0)
  return { list, usd, saving: usd / 2 }
}

/** Limit stops of the period, newest first, and which projects hit the limit most. */
export function limitStops(stops: Signals['stops'], range: Range, tool: ToolFilter) {
  const list = stops.filter(([ms, t]) => ms >= range.from && ms < range.to && within(tool, t)).sort((a, b) => b[0] - a[0])
  const by = new Map<string, number>()
  for (const s of list) by.set(s[3], (by.get(s[3]) ?? 0) + 1)
  return { list, projects: [...by.entries()].sort((a, b) => b[1] - a[1]) }
}
