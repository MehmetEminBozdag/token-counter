import { act, StrictMode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as data from '../lib/data'
import * as aggregate from '../lib/aggregate'
import { usd } from '../lib/format'
import { setLang } from '../lib/i18n'
import type { LiveSession, Snapshot, UsageRow } from '../lib/types'
import { timeText, Tray } from './Tray'

const now = new Date(2026, 11, 14, 10).getTime()
const done: LiveSession = {
  id: 'a', tool: 'claude', title: 'A', project: 'p', state: 'done', updatedMs: now, endedMs: now,
  waitingFor: null, openable: true, appRead: false,
}
const running: LiveSession = { ...done, id: 'b', tool: 'codex', title: 'B', state: 'running', turnMs: now - 6000, endedMs: null }
const empty = { sessions: [], limits: [], usage: { rows: [], sessions: {} } } as unknown as Snapshot

describe('finished row time', () => {
  it('says when it ended and how long the task took, unless it stopped on the limit', () => {
    vi.useFakeTimers()
    vi.setSystemTime(now)
    const s = { ...done, turnMs: now - 185_000 }
    expect(timeText(s)).toMatch(/ · 3:05$/)
    expect(timeText({ ...s, limit: { kind: 'limit', atMs: now, resetsMs: null, text: '' } })).not.toContain('3:05')
    vi.useRealTimers()
  })
})

describe('tray refresh and tool filters', () => {
  let root: Root, el: HTMLElement
  beforeEach(() => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    vi.useFakeTimers()
    vi.setSystemTime(now)
    localStorage.setItem('tc.readBaseline', String(now - 60_000))
    vi.stubGlobal('__TC_LIVE__', [done, running, { ...done, id: 'c', tool: 'codex' }])
    vi.stubGlobal('__TC_SNAPSHOT__', empty)
    el = document.createElement('div')
    root = createRoot(el)
  })
  afterEach(() => {
    act(() => root.unmount())
    localStorage.clear()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('updates the running clock without re-reading usage rows', async () => {
    await act(async () => root.render(<Tray />))
    const calls = vi.spyOn(aggregate, 'filterRows')
    expect(el.querySelector('.st-run + .tray-x')?.textContent).toContain('0:06')
    act(() => vi.advanceTimersByTime(1000))
    expect(el.querySelector('.st-run + .tray-x')?.textContent).toContain('0:07')
    expect(calls).not.toHaveBeenCalled()
  })

  it('keeps counts and mark-all-read scoped to visible conversations', async () => {
    localStorage.setItem('tc.tray.tool', 'claude')
    await act(async () => root.render(<Tray />))
    expect(el.querySelectorAll('.tray-row')).toHaveLength(1)
    expect(el.querySelector('.cb-chats-h .st-run')).toBeNull()
    expect(el.querySelector('.tab-n')?.textContent).toBe('1')
    act(() => el.querySelector<HTMLButtonElement>('.cb-chats-h .link')!.click())
    expect(JSON.parse(localStorage.getItem('tc.readAt')!)).toEqual({ a: now })
    act(() => el.querySelector<HTMLButtonElement>('.cb-pill')!.click())
    expect(el.querySelectorAll('.tray-row.unread')).toHaveLength(1)
  })

  it('coalesces overlapping loads and skips the periodic scan while hidden', async () => {
    const load = vi.spyOn(data, 'loadSnapshot')
    await act(async () => root.render(<StrictMode><Tray /></StrictMode>))
    expect(load).toHaveBeenCalledTimes(1)
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    await act(async () => vi.advanceTimersByTime(300_000))
    expect(load).toHaveBeenCalledTimes(1)
    hidden.mockReturnValue(false)
    await act(async () => vi.advanceTimersByTime(300_000))
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('distinguishes missing, partial, zero and empty prices for the selected period and tool', async () => {
    setLang('tr')
    localStorage.setItem('tc.tray.period', 'today')
    const rows: UsageRow[] = [
      ['2026-12-14', 'codex', 'new', 'x', 'c', 2, 20, 0, 0, 0, 0, 2, 0],
      ['2026-12-14', 'claude', 'mixed', 'y', 'a', 2, 30, 0, 0, 0, 12, 1, 0],
      ['2026-12-14', 'claude', 'free', 'z', 'b', 1, 10, 0, 0, 0, 0, 0, 0],
      ['2026-12-13', 'codex', 'known', 'x', 'c', 3, 30, 0, 0, 0, 42, 0, 0],
    ]
    vi.stubGlobal('__TC_SNAPSHOT__', { ...empty, usage: { ...empty.usage, rows } })
    await act(async () => root.render(<Tray />))
    const amounts = (sel: string) => Array.from(el.querySelectorAll(sel), node => node.textContent)
    const known = '≥' + usd(12)
    expect(amounts('.cb-pill b')).toEqual([known, known, '—', usd(0)])
    expect(amounts('.cb-amount')).toEqual([known])
    expect(el.querySelector('.cb-hero')?.textContent).toContain('3 isteğin fiyatı bilinmiyor')
    expect(amounts('.cb-li .cb-v')).toEqual([known, '—', usd(0), known, '—', usd(0)])
    act(() => el.querySelectorAll<HTMLButtonElement>('.cb-pill')[2].click())
    expect(amounts('.cb-amount')).toEqual(['—'])
    expect(amounts('.cb-li .cb-v')).toEqual(['—', '—'])
    act(() => el.querySelectorAll<HTMLButtonElement>('.cb-chips button')[3].click())
    expect(el.querySelector('.cb-panel')?.textContent).toContain('2 isteğin fiyatı bilinmiyor')
    expect(el.querySelector('.cb-meter')).toBeNull()
    act(() => el.querySelectorAll<HTMLButtonElement>('.cb-pill')[3].click())
    expect(amounts('.cb-amount')).toEqual([usd(0)])
    expect(el.querySelector('.cb-hero')?.textContent).not.toContain('fiyatı bilinmiyor')
  })
})
