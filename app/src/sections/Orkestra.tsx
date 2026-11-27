import { useMemo, useState } from 'react'
import { useApp } from '../App'
import { Markdown } from '../components/markdown'
import { Panel, useTip } from '../components/ui'
import { dateTime, duration } from '../lib/format'
import { has, t } from '../lib/i18n'
import type { OrkestraRecord } from '../lib/types'

interface Job { id: string; name: string; chat: string; start: number; end: number; running: boolean; lanes: OrkestraRecord[] }

function jobs(records: OrkestraRecord[], now: number): Job[] {
  const m = new Map<string, Job>()
  for (const r of records) {
    const s = Date.parse(r.startedAt)
    const e = r.bitisAt ? Date.parse(r.bitisAt) : now
    const j = m.get(r.is) ?? { id: r.is, name: r.isAdi || r.is, chat: r.sohbet || '', start: s, end: e, running: false, lanes: [] }
    j.start = Math.min(j.start, s)
    j.end = Math.max(j.end, e)
    j.running ||= r.durum === 'calisiyor'
    j.lanes.push(r)
    m.set(r.is, j)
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
  const [sel, setSel] = useState<OrkestraRecord | null>(null)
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
        const toggle = () => setOpen(isOpen ? null : j.id)
        return (
          <section key={j.id} className={'panel job' + (isOpen ? ' open' : '')}>
            <div className="phead" role="button" tabIndex={0} aria-expanded={isOpen} title={t('or.open')} onClick={toggle}
              onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle() } }}>
              <svg className="chev" viewBox="0 0 16 16"><path d="M6 3.5 10.5 8 6 12.5" /></svg>
              {j.running && <span className="pill accent">{t('or.running')}</span>}
              <b style={{ color: 'var(--ink)' }}>{j.name}</b>
              <div className="r"><span>{j.chat}</span><span>{dateTime(j.start)}</span><span>{j.lanes.length} {t('or.lanes')}</span>
                <span className="mono">{duration((j.end - j.start) / 1000)}</span></div>
            </div>
            {isOpen && (
              <div className="pbody" onMouseLeave={tip.hide}>
                {j.lanes.map(r => {
                  const s = Date.parse(r.startedAt)
                  const e = r.bitisAt ? Date.parse(r.bitisAt) : now
                  const l = ((s - j.start) / span) * 100
                  const w = Math.max(0.6, ((e - s) / span) * 100)
                  return (
                    <div className={'lane' + (sel?.id === r.id ? ' sel' : '')} key={r.id} role="button" tabIndex={0}
                      onClick={() => setSel(sel?.id === r.id ? null : r)}
                      onKeyDown={ev => { if (ev.key === 'Enter') setSel(sel?.id === r.id ? null : r) }}>
                      <div className="ln"><b>{r.lane}{r.tur ? ` · ${r.tur}` : ''} · {r.kaynak}</b><span>{r.model ?? ''}{r.isTuru ? ` · ${has('jt.' + r.isTuru) ? t('jt.' + r.isTuru) : r.isTuru}` : ''}</span></div>
                      <div className="lt">
                        <i className={r.kaynak + (r.durum === 'calisiyor' ? ' run' : '')} style={{ left: `${l}%`, width: `${w}%` }}
                          onMouseMove={ev => tip.show(ev, <span><b>{r.label ?? r.lane}</b> · {duration((e - s) / 1000)}{r.ilkVerdict ? ` · ${r.ilkVerdict}` : ''}</span>)} />
                        <em style={{ left: `calc(${Math.min(l + w, 85)}% + 6px)` }}>{duration((e - s) / 1000)} · {r.durum === 'calisiyor' ? t('or.running') : (r.label?.split('·')[1]?.trim() ?? t('or.done'))}</em>
                      </div>
                    </div>
                  )
                })}
                {sel && j.lanes.includes(sel) ? (
                  <div className="grid2" style={{ marginTop: 12 }}>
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
