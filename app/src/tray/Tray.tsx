// Menu-bar popover, CodeBurn-style: usage for a period plus the latest conversations with their live state.
// Running → spinner · waiting for the user's answer → spinning orange ring · finished and not yet read → blue dot.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import logoMark from '../assets/logo-transparent.png'
import { buildRows, type PeriodId, type Row, type ToolFilter } from '../lib/aggregate'
import { loadSnapshot } from '../lib/data'
import { ago, clock } from '../lib/format'
import { t } from '../lib/i18n'
import { useLiveSessions } from '../lib/live'
import type { Limit, LiveSession, LiveSub } from '../lib/types'
import { useResumeSettings } from '../lib/resume'
import { AutoTag, LimitCards } from './Limits'
import { Calendar, Forecast, Hero, Models, PERIODS, Pills, Projects, Tips, TOOLS, Trend, useUsage } from './Usage'

type Invoke = (cmd: string, args?: Record<string, unknown>) => Promise<unknown>

async function tauri(): Promise<{ invoke: Invoke; listen: (ev: string, cb: (p: unknown) => void) => Promise<() => void> } | null> {
  if (!(window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__) return null
  const [{ invoke }, { listen }] = await Promise.all([import('@tauri-apps/api/core'), import('@tauri-apps/api/event')])
  return { invoke: invoke as Invoke, listen: (ev, cb) => listen(ev, e => cb(e.payload)) }
}

const READ_KEY = 'tc.readAt'
const BASE_KEY = 'tc.readBaseline'

function readMap(): Record<string, number> {
  try { return JSON.parse(localStorage.getItem(READ_KEY) || '{}') as Record<string, number> } catch { return {} }
}
function baseline(): number {
  try {
    const v = Number(localStorage.getItem(BASE_KEY))
    if (v > 0) return v
    const now = Date.now()
    localStorage.setItem(BASE_KEY, String(now)) // first run: earlier finished turns do not light up
    return now
  } catch { return Date.now() }
}

/** Unread = the last turn finished and nobody has looked at it: neither in its own app (Claude desktop focus,
 *  Codex read receipts) nor by clicking it here. */
export function isUnread(s: LiveSession, read: Record<string, number>, base: number): boolean {
  if (s.state !== 'done' || s.endedMs == null || s.appRead === true) return false
  return s.endedMs > Math.max(read[s.id] ?? 0, base)
}

export function StatusIcon({ s, unread }: { s: LiveSession; unread: boolean }) {
  if (s.state === 'waiting') return <span className="st st-wait" title={t('tr.waiting')} />
  if (s.state === 'running') return <span className="st st-run" title={t('tr.running')} />
  if (unread) return <span className="st st-unread" title={t('tr.unread')} />
  return <span className={'st ' + (s.state === 'done' ? 'st-done' : 'st-idle')} />
}

type Chip = 'chats' | 'trend' | 'calendar' | 'forecast'
const CHIPS: Chip[] = ['chats', 'trend', 'calendar', 'forecast']

function pref<T extends string>(k: string, ok: readonly T[], d: T): T {
  try { const v = localStorage.getItem(k) as T | null; return v && ok.includes(v) ? v : d } catch { return d }
}
function setPref(k: string, v: string) { try { localStorage.setItem(k, v) } catch { /* ignore */ } }

/** One scrolling page like CodeBurn's menu bar window; the chip row switches the panel under the period picker. */
export function Tray() {
  const list = useLiveSessions()
  const [read, setRead] = useState<Record<string, number>>(readMap)
  const [base] = useState(baseline)
  const [rows, setRows] = useState<Row[] | null>(null)
  const [version, setVersion] = useState('')
  const [busy, setBusy] = useState(false)
  const loading = useRef(false)
  const [period, setPeriod] = useState<PeriodId>(() => pref('tc.tray.period', PERIODS, '30d'))
  const [tool, setTool] = useState<ToolFilter>(() => pref('tc.tray.tool', TOOLS, 'all'))
  const [chip, setChip] = useState<Chip>(() => pref('tc.tray.chip', CHIPS, 'chats'))
  const [openSubs, setOpenSubs] = useState<string | null>(null)
  const [limits, setLimits] = useState<Limit[]>([])
  const [opened, setOpened] = useState(0)
  // where the menu-bar icon is, from the window's left edge; null = no arrow (bottom taskbar)
  const [arrow, setArrow] = useState<number | null>(() => (window as unknown as { __TC_ARROW__?: number }).__TC_ARROW__ ?? null)
  const [resumeSettings] = useResumeSettings(opened)
  const [, tick] = useState(0)
  const u = useUsage(rows, period, tool)

  const loadRows = useCallback(() => {
    // Opening and the periodic refresh can overlap. The Rust shell serializes every snapshot request.
    if (loading.current) return
    loading.current = true
    setBusy(true)
    loadSnapshot(false).then(snap => {
      let zst = true
      try { zst = localStorage.getItem('tc.zst') !== 'off' } catch { /* default on */ }
      setRows(buildRows(snap, { includeCompressed: zst }).rows)
      setVersion(snap.version)
      setLimits(snap.limits ?? [])
    }).catch(() => { /* keep the last figures */ }).finally(() => { loading.current = false; setBusy(false) })
  }, [])

  useEffect(() => {
    let disposed = false
    let off: (() => void) | undefined
    void tauri().then(async api => {
      if (!api || disposed) return
      off = await api.listen('tc:popover-shown', x => { setArrow(typeof x === 'number' ? x : null); setRead(readMap()); setOpened(x => x + 1); loadRows() })
      if (disposed) off()
    }).catch(() => { /* The usage view is still available without popover events. */ })
    loadRows()
    const i = window.setInterval(() => { if (!document.hidden) tick(x => x + 1) }, 30_000)
    const j = window.setInterval(() => { if (!document.hidden) loadRows() }, 5 * 60_000)
    return () => { disposed = true; off?.(); window.clearInterval(i); window.clearInterval(j) }
  }, [loadRows])

  const save = (m: Record<string, number>) => {
    setRead(m)
    try {
      const keep = Object.entries(m).sort((a, b) => b[1] - a[1]).slice(0, 300)
      localStorage.setItem(READ_KEY, JSON.stringify(Object.fromEntries(keep)))
    } catch { /* ignore */ }
  }
  /** Opens the conversation in its own app (Claude desktop, Codex); otherwise in Token Counter. */
  const open = (s?: LiveSession) => {
    if (s?.endedMs) save({ ...read, [s.id]: s.endedMs })
    void tauri().then(async api => {
      if (!api) return
      if (s?.openable && await api.invoke('open_session', { tool: s.tool, id: s.id }).catch(() => false)) return
      await api.invoke('open_main', { session: s?.id ?? null })
    })
  }
  const shown = useMemo(() => (list ?? []).filter(s => tool === 'all' || s.tool === tool), [list, tool])
  const markAll = () => {
    const m = { ...read }
    for (const s of shown) if (s.endedMs && isUnread(s, read, base)) m[s.id] = s.endedMs
    save(m)
  }
  const counts = useMemo(() => {
    const c = { running: 0, waiting: 0, unread: 0 }
    for (const s of shown) {
      if (s.state === 'running') c.running++
      else if (s.state === 'waiting') c.waiting++
      else if (isUnread(s, read, base)) c.unread++
    }
    return c
  }, [shown, read, base])

  return (
    <>
    {arrow != null && <i className="tray-arrow" style={{ left: arrow }} aria-hidden="true" />}
    <div className={'tray cb' + (arrow != null ? ' pointed' : '')}>
      <header className="cb-top">
        <div className="cb-brand"><b>Token Counter</b><span>{t('cb.tagline')}</span></div>
        <img className="cb-logo" src={logoMark} alt="" draggable={false} />
      </header>
      <div className="cb-scroll">
        {u ? <>
          <Pills u={u} tool={tool} onTool={v => { setTool(v); setPref('tc.tray.tool', v) }} />
          <Hero u={u} period={period} />
          <div className="cb-seg">
            {PERIODS.map(p => (
              <button key={p} className={period === p ? 'on' : ''} title={t(`p.${p}.long`)}
                onClick={() => { setPeriod(p); setPref('tc.tray.period', p) }}>{t('p.' + p)}</button>
            ))}
          </div>
          <div className="cb-chips">
            {CHIPS.map(c => (
              <button key={c} className={chip === c ? 'on' : ''} onClick={() => { setChip(c); setPref('tc.tray.chip', c) }}>
                {t('cb.chip.' + c)}{c === 'chats' && counts.waiting + counts.unread > 0 && <span className="tab-n">{counts.waiting + counts.unread}</span>}
              </button>
            ))}
          </div>
          {chip === 'trend' && <Trend u={u} />}
          {chip === 'calendar' && <Calendar u={u} />}
          {chip === 'forecast' && <Forecast u={u} />}
        </> : <div className="cb-empty">{t('loading')}</div>}
        {chip === 'chats' && (
          <div className="cb-panel cb-chats">
            <div className="row cb-chats-h">
              {counts.waiting > 0 && <span className="tag-w"><span className="st st-wait" />{counts.waiting} {t('tr.waiting')}</span>}
              {counts.running > 0 && <span><span className="st st-run" />{counts.running} {t('tr.running')}</span>}
              {counts.unread > 0 && <span><span className="st st-unread" />{counts.unread} {t('tr.unread')}</span>}
              {counts.waiting + counts.running + counts.unread === 0 && <span className="dim">{t('tr.quiet')}</span>}
              <span className="sp" />
              {counts.unread > 0 && <button className="link" onClick={markAll}>{t('tr.markAll')}</button>}
            </div>
            {list != null && <LimitCards list={shown} limits={limits} settings={resumeSettings} />}
            {list == null && <div className="cb-empty">{t('loading')}</div>}
            {list != null && shown.length === 0 && <div className="cb-empty">{t('tr.none')}</div>}
            {shown.map(s => {
              const unread = isUnread(s, read, base)
              const subs = s.subs ?? []
              const parent = s.parent ? list?.find(x => x.id === s.parent) : undefined
              return (
                <div key={s.tool + s.id}>
                  <button className={'tray-row' + (unread ? ' unread' : '') + (s.state === 'waiting' ? ' wait' : '')}
                    onClick={() => open(s)} title={s.openable ? t('tr.openIn', { app: t('tool.' + s.tool) }) : s.title}>
                    <StatusIcon s={s} unread={unread} />
                    <span className="tray-x">
                      <span className="tray-name"><b>{s.title || t('se.untitled')}</b>{s.autoResume && <AutoTag />}</span>
                      <span><i className={'mdot t-' + s.tool} />{s.project || '—'} · {stateText(s, unread)} · {s.state === 'running' && s.turnMs != null
                        ? <RunningTime s={s} /> : timeText(s)}
                        {parent && <> · ↳ {parent.title || t('se.untitled')}</>}</span>
                    </span>
                  </button>
                  {subs.length > 0 && (
                    <button className="tray-subs-h" aria-expanded={openSubs === s.id}
                      onClick={() => setOpenSubs(openSubs === s.id ? null : s.id)}>
                      <svg viewBox="0 0 16 16"><path d={openSubs === s.id ? 'M3.5 6 8 10.5 12.5 6' : 'M6 3.5 10.5 8 6 12.5'} /></svg>
                      {t('tr.subs', { n: subs.length })}
                      {subs.some(isBusy) && <> · <span className="st st-run" /> {t('tr.subsBusy', { n: subs.filter(isBusy).length })}</>}
                    </button>
                  )}
                  {/* working ones stay visible while the list is collapsed */}
                  {subs.filter(c => openSubs === s.id || isBusy(c)).map(c => (
                    <button key={c.tool + c.id} className={'tray-sub' + (isBusy(c) ? ' busy' : '')} title={c.title}
                      onClick={() => open(c.kind === 'agent' ? s : { ...s, id: c.id, tool: c.tool, title: c.title, openable: false, endedMs: null, subs: [] })}>
                      {isBusy(c) ? <span className={'st ' + (c.state === 'waiting' ? 'st-wait' : 'st-run')} /> : <i className={'mdot t-' + c.tool} />}
                      <span className="tray-sub-t">{c.title || t('se.untitled')}</span>
                      <span className="tray-sub-m"><i className={'mdot t-' + c.tool} /> {t('tu.' + c.tool)} · {t('tr.sub.' + c.kind)} · {isBusy(c) ? t(c.state === 'waiting' ? 'tr.waiting' : 'tr.running') : ago(c.updatedMs)}</span>
                    </button>
                  ))}
                </div>
              )
            })}
          </div>
        )}
        {u && <><Models u={u} /><Projects u={u} /><Tips u={u} /></>}
      </div>
      <footer className="cb-bar-f">
        <button className="cb-ib" title={t('refresh')} onClick={loadRows} disabled={busy}>
          <svg viewBox="0 0 24 24" className={busy ? 'spin' : ''}><path d="M20 11a8 8 0 1 0-2.3 5.7" /><path d="M20 4v7h-7" /></svg></button>
        <button className="cb-ib" title={t('tr.quit')} onClick={() => void tauri().then(api => api?.invoke('quit'))}>
          <svg viewBox="0 0 24 24"><path d="M12 3v9" /><path d="M6.3 6.3a8 8 0 1 0 11.4 0" /></svg></button>
        <span className="sp" />
        {version && <span className="cb-ver">v{version}</span>}
        <button className="cb-full" onClick={() => open()}>
          <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M7 9l3 3-3 3M12 15h5" /></svg>{t('cb.full')}</button>
      </footer>
    </div>
    </>
  )
}

/** Only the clock changes each second. Leave usage calculations and other conversations untouched. */
function RunningTime({ s }: { s: LiveSession }) {
  const [, tick] = useState(0)
  useEffect(() => {
    const timer = window.setInterval(() => { if (!document.hidden) tick(x => x + 1) }, 1000)
    return () => window.clearInterval(timer)
  }, [])
  return timeText(s)
}

/** Running: how long the agent has worked since the user's last input (ticking). Finished: when, then how long
 *  that task took. Otherwise (or when the input time is unknown): when it was last active. */
export function timeText(s: LiveSession): string {
  const turn = s.turnMs
  if (turn != null && s.state === 'running') return clock((Date.now() - turn) / 1000)
  if (turn != null && s.state === 'done' && !s.limit && s.endedMs != null && s.endedMs >= turn) return `${ago(s.updatedMs)} · ${clock((s.endedMs - turn) / 1000)}`
  return ago(s.updatedMs)
}

const isBusy = (c: LiveSub) => c.state === 'running' || c.state === 'waiting'

function stateText(s: LiveSession, unread: boolean): string {
  if (s.state === 'idle' && s.waitingFor === 'auto_resume') return t('tr.queued')
  if (s.state === 'waiting') return s.waitingFor && /approval/i.test(s.waitingFor) ? t('tr.approval') : t('tr.question')
  if (s.state === 'running') return t('tr.running')
  if (s.state === 'done' && s.limit) return t(s.limit.kind === 'net' ? 'tr.cut' : 'tr.limited')
  if (s.state === 'done') return unread ? t('tr.unread') : t('tr.done')
  return t('tr.idle')
}
