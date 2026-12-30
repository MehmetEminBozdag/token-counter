import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { setLang } from '../lib/i18n'
import * as resume from '../lib/resume'
import type { LiveSession } from '../lib/types'
import { AutoTag, LimitCards } from './Limits'

const now = new Date(2026, 11, 15, 2).getTime(), due = now + 3_600_000
const stopped = (status: string, mode: 'ask' | 'always' = 'always', approved: boolean | null = null): LiveSession => ({
  id: 'a', tool: 'codex', title: 'A', project: 'p', state: 'idle', updatedMs: now, endedMs: now, waitingFor: null,
  openable: true, appRead: null, limit: { atMs: now - 1000, resetsMs: due - 90_000, text: '' },
  resume: { mode, approved, dueMs: due, status, detail: null },
})
const settings = { mode: 'always' as const, threshold: 80, approvals: {}, notifyWaiting: true, notifyDone: true, reopenClaude: true }

describe('calling a planned resume off and back on', () => {
  let root: Root, el: HTMLElement
  const show = (s: LiveSession) => act(async () => root.render(<LimitCards list={[s]} limits={[]} settings={settings} />))
  const button = (label: string) => [...el.querySelectorAll('button')].find(b => b.textContent === label)
  beforeEach(() => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
    vi.useFakeTimers()
    vi.setSystemTime(now)
    setLang('tr')
    el = document.createElement('div')
    root = createRoot(el)
  })
  afterEach(() => {
    act(() => root.unmount())
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('cancels in "always" mode, offers it again and disappears when its time comes', async () => {
    const send = vi.spyOn(resume, 'cancelResume').mockResolvedValue(true)
    await show(stopped('waiting'))
    await act(async () => button('İptal et')!.click())
    expect(send).toHaveBeenLastCalledWith('codex', 'a', true)
    expect(el.textContent).toContain('iptal edildi')
    await show(stopped('cancelled'))
    expect(button('İptal et')).toBeUndefined()
    await act(async () => button('Yeniden devam et')!.click())
    expect(send).toHaveBeenLastCalledWith('codex', 'a', false)
    expect(button('İptal et')).toBeDefined()
    await show(stopped('waiting'))
    expect(button('İptal et')).toBeDefined()
    await show(stopped('cancelled'))
    expect(el.querySelector('.lim-row')).not.toBeNull()
    for (let i = 0; i < 62; i++) await act(async () => vi.advanceTimersByTime(60_000))
    expect(el.querySelector('.lim-row')).toBeNull()
  })

  it('waits for the internet, not for a reset, after a lost connection', async () => {
    const cut = (status: string, mode: 'ask' | 'always') => {
      const s = stopped(status, mode)
      return { ...s, limit: { ...s.limit!, kind: 'net' as const, resetsMs: null }, resume: { ...s.resume!, net: true } }
    }
    await show(cut('waiting', 'always'))
    expect(el.textContent).toContain('Yarıda kalan görevler')
    expect(el.textContent).toContain('internet gelince kendiliğinden devam edecek')
    expect(el.textContent).not.toContain('yenilen')
    await show(cut('retry', 'always'))
    expect(el.textContent).toContain('yeniden denenecek')
    await show(cut('waiting', 'ask'))
    expect(button('İnternet gelince devam et')).toBeDefined()
  })

  it('shows the lasting approval with its details and switches it off only where asked to', async () => {
    const off = vi.fn(), row = vi.fn()
    await act(async () => root.render(<div onClick={row}><AutoTag /><AutoTag onOff={off} /></div>))
    const [tag, b] = [...el.querySelectorAll<HTMLElement>('.auto-tag')]
    expect(tag.textContent).toBe('devam açık')
    expect(tag.title).toContain('her kesintide')
    expect(tag.tagName).toBe('EM')
    await act(async () => b.click())
    expect(off).toHaveBeenCalledOnce()
    expect(row).not.toHaveBeenCalled()
  })

  it('says when the Claude app left it for the user', async () => {
    await show({ ...stopped('manual'), tool: 'claude' })
    expect(el.textContent).toContain('Claude uygulaması devam etmedi')
  })

  it('takes the cancel back when the shell refuses it', async () => {
    vi.spyOn(resume, 'cancelResume').mockResolvedValue(false)
    await show(stopped('waiting'))
    await act(async () => button('İptal et')!.click())
    expect(el.textContent).not.toContain('iptal edildi')
  })

  it('"ask" mode: only an approved one can be called off', async () => {
    await show(stopped('waiting', 'ask'))
    expect(button('İptal et')).toBeUndefined()
    expect(button('Hayır')).toBeDefined()
    await show(stopped('waiting', 'ask', true))
    expect(button('İptal et')).toBeDefined()
    expect(button('Hayır')).toBeUndefined()
  })
})
