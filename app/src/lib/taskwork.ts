// A task's working time with everything it started: its Claude subagents (already inside the task from the core) and
// headless runs nested under the conversation (lanes, codex exec, claude -p — separate sessions in the ledger).
// Working spans are merged, so an agent that ran while the conversation waited for it counts once.
import type { Session, Task } from './types'

export interface WorkAgent { name: string; tool: string; kind: 'agent' | 'run'; model: string; start: number
  activeSec: number; tokens: number; costUSD: number | null }

export interface TaskWork { task: Task; activeSec: number; ownActiveSec: number; agents: WorkAgent[]
  /** tokens / cost including the headless runs (Claude subagents are already in the task's own numbers) */
  tokens: number; costUSD: number | null }

/** A headless run as the family list knows it: its session plus its ledger totals. */
export interface RunInfo { session: Session; activeSec: number; tokens: number; usd: number }

type Span = [number, number]

export function merge(spans: Span[]): Span[] {
  const out: Span[] = []
  for (const [a, b] of [...spans].sort((x, y) => x[0] - y[0])) {
    if (b <= a) continue
    const last = out[out.length - 1]
    if (last && a <= last[1]) last[1] = Math.max(last[1], b)
    else out.push([a, b])
  }
  return out
}

const total = (spans: Span[]) => spans.reduce((a, [s, e]) => a + (e - s), 0)

/** Working spans of a run: its own tasks' spans, else its first→last call (a lane works without pause). */
function runSpans(r: RunInfo): Span[] {
  const own = r.session.tasks.flatMap(t => t.busy ?? (t.start != null ? [[t.start, t.start + t.activeSec] as Span] : []))
  // An explicit [] is measured zero work, e.g. a failed resume followed by hours of waiting.
  if (total(own) > 0 || r.session.tasks.some(t => t.busy != null)) return own
  const s = Date.parse(r.session.start) / 1000, e = Date.parse(r.session.end) / 1000
  return Number.isFinite(s) && Number.isFinite(e) && e > s ? [[s, e]] : []
}

/** A run's working time: its own active time, else its merged working spans. */
export function runActiveSec(r: RunInfo): number {
  return r.activeSec || Math.round(total(merge(runSpans(r))))
}

/** The tasks of `s` with their subagents and the runs it started (each run joins the last task that began before it). */
export function taskWork(s: Session, runs: RunInfo[] = []): { tasks: TaskWork[]; unplaced: RunInfo[] } {
  const tasks = s.tasks.filter(t => t.start != null).sort((a, b) => (a.start as number) - (b.start as number))
  const byTask = new Map<Task, RunInfo[]>()
  const unplaced: RunInfo[] = []
  for (const r of runs) {
    const st = Date.parse(r.session.start) / 1000
    const t = [...tasks].reverse().find(x => (x.start as number) <= st + 5)
    if (t) byTask.set(t, [...(byTask.get(t) ?? []), r])
    else unplaced.push(r)
  }
  return {
    unplaced,
    tasks: tasks.map(t => {
      const own: Span[] = t.busy ?? [[t.start as number, (t.start as number) + (t.ownActiveSec ?? t.activeSec)]]
      const rs = byTask.get(t) ?? []
      const spans = merge([...own, ...rs.flatMap(runSpans)])
      const agents: WorkAgent[] = [
        ...(t.agents ?? []).map(a => ({ name: a.name, tool: 'claude', kind: 'agent' as const, model: a.model,
          start: a.start ?? (t.start as number), activeSec: a.activeSec, tokens: a.tokens, costUSD: a.costUSD })),
        ...rs.map(r => ({ name: r.session.title, tool: r.session.tool, kind: 'run' as const, model: r.session.models[0] ?? '',
          start: Date.parse(r.session.start) / 1000, activeSec: runActiveSec(r),
          tokens: r.tokens, costUSD: r.usd })),
      ].sort((a, b) => a.start - b.start)
      return {
        task: t,
        // never below the core's figure (spans may be missing in an older cache)
        activeSec: Math.max(t.activeSec, Math.round(total(spans))),
        ownActiveSec: t.ownActiveSec ?? t.activeSec,
        agents,
        tokens: (t.tokens ?? 0) + rs.reduce((a, r) => a + r.tokens, 0),
        costUSD: t.costUSD == null && !rs.length ? null : (t.costUSD ?? 0) + rs.reduce((a, r) => a + r.usd, 0),
      }
    }),
  }
}

/** Active time of a conversation with its runs (tasks' merged time + runs that fit no task). */
export function familyActiveSec(s: Session, runs: RunInfo[]): number {
  if (!s.tasks.some(t => t.start != null)) return s.activeMs / 1000 + runs.reduce((a, r) => a + r.activeSec, 0)
  const { tasks, unplaced } = taskWork(s, runs)
  return tasks.reduce((a, x) => a + x.activeSec, 0) + unplaced.reduce((a, r) => a + runActiveSec(r), 0)
}
