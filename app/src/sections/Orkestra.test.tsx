import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { setLang } from '../lib/i18n'
import type { OrkestraRecord } from '../lib/types'
import { Orkestra } from './Orkestra'

let snap: { generatedAt: string; orkestra: { records: OrkestraRecord[] } }
vi.mock('../App', () => ({ useApp: () => ({ snap }) }))

const lane: OrkestraRecord = {
  id: 'app/job/kayit-A', is: 'job', lane: 'A', kaynak: 'codex',
  startedAt: '2026-12-15T10:00:00Z', durum: 'bekliyor',
}
let el: HTMLDivElement
let root: Root
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  setLang('tr')
  el = document.createElement('div')
  root = createRoot(el)
})
afterEach(() => {
  act(() => root.unmount())
  vi.unstubAllGlobals()
})

function render(...records: OrkestraRecord[]) {
  snap = { generatedAt: '2026-12-15T10:10:00Z', orkestra: { records } }
  act(() => root.render(<Orkestra />))
}

it('pauses active time across multiple waits and refreshes the selected record', () => {
  render({ ...lane, status: 'blocked', waitStartedAt: '2026-12-15T10:03:00Z', waitMs: 60000,
    lastStep: 'Örnek alındı', missing: ['ffmpeg'], evidence: ['örnek.wav'], question: 'Kurulsun mu?' })
  expect(el.textContent).toContain('engellendi · Aktif süre 2:00 · Bekleme 8:00')
  expect(el.textContent).not.toContain('bitti')
  act(() => el.querySelector<HTMLElement>('.lane')!.click())
  for (const detail of ['Örnek alındı', 'ffmpeg', 'örnek.wav', 'Kurulsun mu?']) expect(el.textContent).toContain(detail)
  render({ ...lane, status: 'done', durum: 'bitti', bitisAt: '2026-12-15T10:10:00Z',
    durationMs: 180000, waitMs: 420000, wallMs: 600000, evidence: ['çıktı.wav'] })
  expect(el.textContent).toContain('bitti · Aktif süre 3:00 · Bekleme 7:00')
  expect(el.textContent).toContain('çıktı.wav')
  expect(el.textContent).not.toContain('Kurulsun mu?')
})

it('keeps identical job names in separate projects and supports old records', () => {
  render({ ...lane, status: 'queued', waitStartedAt: lane.startedAt },
    { ...lane, id: 'other/job/kayit-A', durum: 'bitti', bitisAt: '2026-12-15T10:05:00Z' })
  const jobs = el.querySelectorAll('section.job')
  expect(jobs).toHaveLength(2)
  expect(jobs[0].textContent).toContain('kuyrukta · Aktif süre 0:00 · Bekleme 10:00')
  act(() => jobs[1].querySelector<HTMLElement>('.phead')!.click())
  expect(jobs[1].textContent).toContain('bitti · Aktif süre 5:00')
})

it('counts only completed and ongoing work when a limit resets', () => {
  render({ ...lane, status: 'waiting', waitReason: 'limit', waitStartedAt: '2026-12-15T10:02:00Z' })
  expect(el.textContent).toContain('limit yenilenmesini bekliyor · Aktif süre 2:00 · Bekleme 8:00')
  render({ ...lane, status: 'running', durum: 'calisiyor', waitMs: 480000 })
  expect(el.textContent).toContain('çalışıyor · Aktif süre 2:00 · Bekleme 8:00')
  snap = { ...snap, generatedAt: '2026-12-15T10:10:30Z' }
  act(() => root.render(<Orkestra />))
  expect(el.textContent).toContain('çalışıyor · Aktif süre 2:30 · Bekleme 8:00')
})
