// Task bar layout for one conversation. Real time would squash the work into slivers when a conversation is
// picked up again days later, so long idle stretches are drawn as a narrow fixed-width break (hover shows the
// real elapsed time); short pauses keep their real proportion.

export interface TimedTask { start: number; end: number | null }   // seconds (epoch)

export type Seg<T> =
  | { kind: 'task'; task: T; left: number; width: number }                       // left/width in %
  | { kind: 'gap'; from: number; to: number; left: number; width: number }

/** Idle longer than this becomes a break: 5 % of the time spent in tasks, between 1 and 10 minutes. */
export function gapThreshold(work: number): number {
  return Math.min(600, Math.max(60, work * 0.05))
}

export function layoutTasks<T extends TimedTask>(tasks: T[]): Seg<T>[] {
  const list = tasks.filter(x => x.start != null).sort((a, b) => a.start - b.start)
  if (!list.length) return []
  const work = list.reduce((a, x) => a + Math.max(0, (x.end ?? x.start) - x.start), 0)
  const cap = gapThreshold(work)
  // virtual time: task spans keep their length, a break counts as `cap`
  const raw: ({ kind: 'task'; task: T; v0: number; v1: number } | { kind: 'gap'; from: number; to: number; v0: number; v1: number })[] = []
  let v = 0
  let cursor = list[0].start
  for (const x of list) {
    const s = x.start
    const e = Math.max(x.end ?? s, s)
    if (s > cursor) {
      const idle = s - cursor
      if (idle > cap) {
        raw.push({ kind: 'gap', from: cursor, to: s, v0: v, v1: v + cap })
        v += cap
      } else v += idle
      cursor = s
    }
    const v0 = v - (cursor - s)   // overlapping task (rare): start where it really started
    raw.push({ kind: 'task', task: x, v0, v1: v0 + (e - s) })
    if (e > cursor) { v += e - cursor; cursor = e }
  }
  const total = Math.max(v, 1)
  return raw.map(r => {
    const left = (r.v0 / total) * 100
    const width = ((r.v1 - r.v0) / total) * 100
    return r.kind === 'task' ? { kind: 'task', task: r.task, left, width } : { kind: 'gap', from: r.from, to: r.to, left, width }
  })
}
