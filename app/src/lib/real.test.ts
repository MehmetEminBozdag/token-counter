// Optional local check against a real snapshot (never committed data): TC_REAL_SNAPSHOT=/path/snapshot.json pnpm test
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { buildRows, totals } from './aggregate'
import type { Snapshot } from './types'

const p = process.env.TC_REAL_SNAPSHOT
describe.skipIf(!p)('real snapshot', () => {
  it('row totals equal the ledger and the merged sessions', () => {
    const snap = JSON.parse(readFileSync(p as string, 'utf8')) as Snapshot
    const want = snap.usage.rows.reduce((a, r) => a + (r[12] === 3 ? 0 : r[10]), 0) // default mode: flag 3 is the CodeBurn-mode twin
    const { rows, sessions } = buildRows(snap)
    expect(totals(rows).usd).toBeCloseTo(want, 4)
    expect([...sessions.values()].reduce((a, s) => a + (s.costUSD ?? 0), 0)).toBeCloseTo(want, 4)
  })
})
