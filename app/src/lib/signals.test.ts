import { describe, expect, it } from 'vitest'
import { limitStops, longChats, smallOnExpensive, unusedWindows } from './signals'
import { dayMs } from './aggregate'
import type { Session } from './types'

const all = { from: 0, to: Number.MAX_SAFE_INTEGER }

describe('signals', () => {
  it('averages only finished windows of the last two weeks', () => {
    const now = 100 * 86_400_000
    const at = (days: number) => (now - days * 86_400_000) / 1000
    const w = (resetsAt: number, usedPercent: number) => ({ tool: 'codex' as const, minutes: 300, resetsAt, usedPercent })
    const u = unusedWindows([w(at(1), 20), w(at(2), 100), w(at(30), 0), w(at(-1), 0)], 'codex', 300, now)!
    expect([u.list.length, u.used, u.unused, u.full]).toEqual([2, 60, 40, 1])
  })
  it('sums long requests per conversation, folding continued sessions', () => {
    const r = longChats([['2027-01-01', 'claude', 'a', 2, 1], ['2027-01-01', 'claude', 'b', 3, 2], ['2027-01-01', 'codex', 'c', 1, 9]],
      all, 'claude', dayMs, id => (id === 'a' ? 'b' : id))
    expect(r.list).toEqual([{ id: 'b', usd: 3, calls: 5 }])
  })
  it('picks short conversations on expensive models and counts stops by project', () => {
    const s = (id: string, model: string, requests: number) => ({ usd: 2, requests, session: { id, tool: 'claude', models: [model], tokens: { output: 10 } } as unknown as Session })
    const small = smallOnExpensive([s('1', 'claude-opus-5-6', 3), s('2', 'claude-sonnet-5-6', 3), s('3', 'claude-fable-5-2', 40)])
    expect([small.list.map(x => x.session.id), small.saving]).toEqual([['1'], 1])
    const stops = limitStops([[1, 'claude', 'a', 'x'], [3, 'codex', 'b', 'y'], [2, 'claude', 'c', 'y']], all, 'all')
    expect([stops.list[0][0], stops.projects]).toEqual([3, [['y', 2], ['x', 1]]])
  })
})
