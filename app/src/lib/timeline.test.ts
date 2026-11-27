import { describe, expect, it } from 'vitest'
import { gapThreshold, layoutTasks } from './timeline'

describe('layoutTasks', () => {
  it('compresses a days-long break so the work stays visible', () => {
    const day = 86400
    const segs = layoutTasks([{ start: 0, end: 600 }, { start: 600 + 30 * day, end: 600 + 30 * day + 1200 }])
    const tasks = segs.filter(s => s.kind === 'task')
    const gaps = segs.filter(s => s.kind === 'gap')
    expect(gaps).toHaveLength(1)
    expect(gaps[0].kind === 'gap' && gaps[0].to - gaps[0].from).toBe(30 * day)
    // 1800 s of work + a 90 s break (5 % of work): tasks fill ~95 % of the bar
    expect(tasks.reduce((a, s) => a + s.width, 0)).toBeGreaterThan(90)
    expect(tasks[1].left).toBeCloseTo(((600 + gapThreshold(1800)) / (1800 + gapThreshold(1800))) * 100, 5)
  })

  it('keeps short pauses at real scale', () => {
    const segs = layoutTasks([{ start: 0, end: 100 }, { start: 130, end: 230 }])
    expect(segs.some(s => s.kind === 'gap')).toBe(false)
    expect(segs[1].left).toBeCloseTo((130 / 230) * 100, 5)
  })

  it('handles tasks without an end and empty input', () => {
    expect(layoutTasks([])).toEqual([])
    const segs = layoutTasks([{ start: 10, end: null }])
    expect(segs).toHaveLength(1)
  })
})
