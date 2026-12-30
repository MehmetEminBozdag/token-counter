import { useMemo, useState } from 'react'
import { useApp } from '../App'
import { Markdown } from '../components/markdown'
import { Panel, useTip } from '../components/ui'
import { clock, dateTime } from '../lib/format'
import { has, t } from '../lib/i18n'
import type { OrkestraRecord } from '../lib/types'

type Status = NonNullable<OrkestraRecord['status']>
interface Job { id: string; project: string; name: string; chat: string; start: number; end: number; lanes: OrkestraRecord[] }

function statusOf(r: OrkestraRecord): Status {
  if (r.status) return r.status
  if (r.durum === 'calisiyor') return 'running'
  if (r.durum === 'bekliyor') return 'waiting'
  return r.exitCode ? 'failed' : 'done'
}

function laneTimes(r: OrkestraRecord, now: number) {
  const start = Date.parse(r.startedAt)
  const end = r.bitisAt ? Date.parse(r.bitisAt) : now
  const wall = Math.max(0, end - start)
  const waitingSince = r.waitStartedAt && !r.bitisAt ? Date.parse(r.waitStartedAt) : NaN
  const ongoing = Number.isFinite(waitingSince) ? Math.max(0, end - waitingSince) : 0
  const wait = Math.min(wall, Math.max(0, r.waitMs ?? 0) + ongoing)
  const active = r.bitisAt && r.durationMs != null ? Math.max(0, r.durationMs) : wall - wait
  return { start, end, active, wait }
}

const time = (ms: number) => clock(ms / 1000)
const details = (value: unknown) => Array.isArray(value) ? value.join(' · ') : typeof value === 'string' ? value : ''

function jobs(records: OrkestraRecord[], now: number): Job[] {
  const m = new Map<string, Job>()
  for (const r of records) {
    const s = Date.parse(r.startedAt)
    const e = r.bitisAt ? Date.parse(r.bitisAt) : now
    if (!Number.isFinite(s) || !Number.isFinite(e)) continue
    // Snapshot ids are <project>/<job>/<record>. Old demo records may only have a lane id.
    const dir = r.id.substring(0, r.id.lastIndexOf('/'))
    const project = dir.substring(0, dir.lastIndexOf('/'))
    const id = project ? dir : r.is
    const j = m.get(id) ?? { id, project, name: r.isAdi || r.is, chat: r.sohbet || '', start: s, end: e, lanes: [] }
    j.start = Math.min(j.start, s)
    j.end = Math.max(j.end, e)
    j.lanes.push(r)
    m.set(id, j)
  }
  // the chef (şef) always on top, then the lanes in start order
  const chef = (r: OrkestraRecord) => (r.kaynak === 'sef' ? 0 : 1)
  for (const j of m.values()) j.lanes.sort((a, b) => chef(a) - chef(b) || Date.parse(a.startedAt) - Date.parse(b.startedAt) || a.lane.localeCompare(b.lane))
  return [...m.values()].sort((a, b) => b.start - a.start)
}

export function Orkestra() {
  const { snap } = useApp()
  const tip = useTip()
  const now = Date.parse(snap.generatedAt)
  const list = useMemo(() => jobs(snap.orkestra.records, now), [snap, now])
  const [open, setOpen] = useState<string | null>(list[0]?.id ?? null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  return (
    <div className="body">
      <div>
        <div style={{ fontSize: 15, fontWeight: 620 }}>{t('or.title')}</div>
        <p className="note">{t('or.lede')}</p>
      </div>
      {list.length === 0 && <Panel><div className="empty">{t('or.empty')}</div></Panel>}
      {list.map(j => {
        const span = Math.max(1, j.end - j.start)
        const isOpen = open === j.id
        const sel = j.lanes.find(r => r.id === selectedId)
        const steps = details(sel?.steps)
        const states = new Set(j.lanes.map(statusOf))
        const toggle = () => setOpen(isOpen ? null : j.id)
        return (
          <section key={j.id} className={'panel job' + (isOpen ? ' open' : '')}>
            <div className="phead" role="button" tabIndex={0} aria-expanded={isOpen} title={t('or.open')} onClick={toggle}
              onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle() } }}>
              <svg className="chev" viewBox="0 0 16 16"><path d="M6 3.5 10.5 8 6 12.5" /></svg>
              {[...states].filter(s => s !== 'done').map(s => (
                <span key={s} className={'pill ' + (s === 'running' ? 'accent' : s === 'failed' || s === 'blocked' ? 'bad' : 'warn')}>{t('or.' + s)}</span>
              ))}
              <b style={{ color: 'var(--ink)' }}>{j.name}</b>
              <div className="r"><span>{[j.project, j.chat !== j.project && j.chat].filter(Boolean).join(' · ')}</span><span>{dateTime(j.start)}</span><span>{j.lanes.length} {t('or.lanes')}</span>
                <span className="mono">{t('or.wall')} {time(j.end - j.start)}</span></div>
            </div>
            {isOpen && (
              <div className="pbody" onMouseLeave={tip.hide}>
                {j.lanes.map(r => {
                  const { start, end, active, wait } = laneTimes(r, now)
                  const state = statusOf(r)
                  const waiting = state === 'waiting' && (r.waitReason === 'limit' || r.waitReason === 'onay')
                  const label = state === 'done' ? r.label?.split('·')[1]?.trim() || t('or.done') : t('or.' + (waiting ? r.waitReason : state))
                  const summary = [label, t('active') + ' ' + time(active), wait > 0 && t('or.wait') + ' ' + time(wait)].filter(Boolean).join(' · ')
                  const select = () => setSelectedId(sel?.id === r.id ? null : r.id)
                  return (
                    <div className={'lane' + (sel?.id === r.id ? ' sel' : '')} key={r.id} role="button" tabIndex={0}
                      aria-expanded={sel?.id === r.id} onClick={select}
                      onKeyDown={ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select() } }}>
                      <div className="ln"><b>{r.lane}{r.tur ? ` · ${r.tur}` : ''} · {r.kaynak}</b><span>{r.model ?? ''}{r.isTuru ? ` · ${has('jt.' + r.isTuru) ? t('jt.' + r.isTuru) : r.isTuru}` : ''}</span></div>
                      <div>
                        <div className="note mono">{summary}</div>
                        <div className="lt" style={{ height: 13 }}>
                          <i className={r.kaynak + (state === 'running' ? ' run' : '')}
                            style={{ left: `${((start - j.start) / span) * 100}%`, width: `${Math.max(0, end - start) / span * 100}%`,
                              opacity: active === 0 && wait > 0 ? 0.3 : 1 }}
                            onMouseMove={ev => tip.show(ev, <span><b>{r.lane}</b> · {t('or.wall')} {time(end - start)}{r.ilkVerdict ? ` · ${r.ilkVerdict}` : ''}</span>)}
                            onMouseLeave={tip.hide} />
                        </div>
                      </div>
                    </div>
                  )
                })}
                {sel ? (
                  <div className="grid2" style={{ marginTop: 12 }}>
                    {(sel.question || sel.missing?.length || sel.lastStep || steps || sel.evidence?.length) ? (
                      <div style={{ gridColumn: '1 / -1', overflowWrap: 'anywhere' }}>
                        {sel.missing?.length ? <div><b>{t('or.missing')}</b> · {details(sel.missing)}</div> : null}
                        {sel.question && <div><b>{t('or.question')}</b> · {sel.question}</div>}
                        {(steps || sel.lastStep) && <div><b>{t(steps ? 'or.steps' : 'or.step')}</b> · {steps || sel.lastStep}</div>}
                        {sel.evidence?.length ? <div><b>{t('or.evidence')}</b> · {details(sel.evidence)}</div> : null}
                      </div>
                    ) : null}
                    <div><div className="lbl dim">{t('or.brief')} · {sel.lane}</div><div className="doc md-doc">{sel.prompt ? <Markdown text={sel.prompt} /> : '—'}</div></div>
                    <div><div className="lbl dim">{t('or.report')}</div><div className="doc md-doc">{sel.reply ? <Markdown text={sel.reply} /> : '—'}</div></div>
                  </div>
                ) : <p className="note" style={{ marginTop: 8 }}>{t('or.pickLane')}</p>}
              </div>
            )}
          </section>
        )
      })}
    </div>
  )
}
