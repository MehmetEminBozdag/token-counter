// Panels above the findings: unused limit, long conversations, model choice, limit stops.
import { useMemo } from 'react'
import { useApp } from '../App'
import { Meter, Panel } from '../components/ui'
import { dayMs, sessionsIn, totals } from '../lib/aggregate'
import { dateTime, pct, usd } from '../lib/format'
import { t } from '../lib/i18n'
import { limitStops, longChats, SMALL_CALLS, smallOnExpensive, unusedWindows } from '../lib/signals'
import { modelLabel } from '../lib/models'
import type { Session } from '../lib/types'

export const WINDOWS: { tool: 'claude' | 'codex'; minutes: number; label: string }[] = [
  { tool: 'claude', minutes: 300, label: 'pl.w.5h' }, { tool: 'claude', minutes: 10080, label: 'pl.w.weekly' }, { tool: 'codex', minutes: 300, label: 'pl.w.5h' },
  { tool: 'codex', minutes: 10080, label: 'pl.w.weekly' },
]

function SessionRow({ s, right, sub }: { s: Session; right: string; sub: string }) {
  const { go } = useApp()
  return (
    <div className="li click" onClick={() => go('sessions', s.id)}>
      <i className={'mdot t-' + s.tool} />
      <div className="lx"><b title={s.title}>{s.title || t('se.untitled')}</b><span>{s.project} · {sub}</span></div>
      <span className="val">{right}</span>
    </div>
  )
}

export function SignalPanels() {
  const { rows, sessions, alias, range, tool, snap } = useApp()
  const data = snap.usage?.signals
  const bySession = useMemo(() => sessionsIn(rows), [rows])
  const total = useMemo(() => totals(rows).usd, [rows])
  const long = useMemo(() => longChats(data?.long ?? [], range, tool, dayMs, id => alias.get(id) ?? id), [data, range, tool, alias])
  const small = useMemo(() => smallOnExpensive(bySession), [bySession])
  const stops = useMemo(() => limitStops(data?.stops ?? [], range, tool), [data, range, tool])
  const unused = WINDOWS.filter(w => tool === 'all' || w.tool === tool)
    .map(w => ({ ...w, u: unusedWindows(data?.windows ?? [], w.tool, w.minutes) })).filter(w => w.u)
  return (
    <>
      <div className="grid2">
        <Panel title={t('sg.unused')} right={<span>{t('sg.14d')}</span>}>
          {unused.length === 0 && <div className="empty">{t('none.period')}</div>}
          {unused.map(w => (
            <div key={w.tool + w.minutes}>
              <Meter label={<span className="row"><i className={'mdot t-' + w.tool} />{t('tool.' + w.tool)} · {t(w.label)}{w.u!.estimated && <span className="tag">{t('pl.estimated')}</span>}</span>}
                value={t('sg.unusedPct', { p: Math.round(w.u!.unused) })} ratio={w.u!.used / 100} />
              <p className="note">{t('sg.windows', { n: w.u!.list.length, f: w.u!.full })} · {w.u!.list.slice(0, 3).map(x =>
                `${dateTime(x.resetsAt * 1000)}: ${t('sg.leftPct', { p: Math.max(0, Math.round(100 - x.usedPercent)) })}`).join(' · ')}</p>
            </div>
          ))}
        </Panel>
        <Panel title={t('sg.stops')} right={<span>{stops.list.length}</span>}>
          {stops.list.length === 0 && <div className="empty">{t('sg.noStops')}</div>}
          {stops.projects.slice(0, 4).map(([p, n]) => (
            <Meter key={p} label={p} value={t('sg.times', { n })} ratio={n / stops.projects[0][1]} />
          ))}
          {stops.list.slice(0, 4).map(([ms, tl, sid, project]) => {
            const s = sessions.get(alias.get(sid) ?? sid)
            return s ? <SessionRow key={ms + sid} s={s} right={dateTime(ms)} sub={t('tool.' + tl)} />
              : <div className="li" key={ms + sid}><i className={'mdot t-' + tl} /><div className="lx"><b>{project}</b></div><span className="val">{dateTime(ms)}</span></div>
          })}
        </Panel>
      </div>
      <div className="grid2">
        <Panel title={t('sg.long')} right={<span>{usd(long.usd)} · {pct(total ? long.usd / total : 0)}</span>}>
          <p className="note">{t('sg.long.note')}</p>
          {long.list.slice(0, 5).map(x => {
            const s = sessions.get(x.id)
            return s ? <SessionRow key={x.id} s={s} right={usd(x.usd)} sub={t('sg.bigCalls', { n: x.calls })} /> : null
          })}
        </Panel>
        <Panel title={t('sg.small')} right={<span>{small.list.length > 0 && `${usd(small.usd)}`}</span>}>
          {small.list.length === 0 ? <div className="empty">{t('sg.noSmall')}</div>
            : <p className="note">{t('sg.small.note', { n: small.list.length, c: SMALL_CALLS, save: usd(small.saving) })}</p>}
          {small.list.slice(0, 5).map(x => <SessionRow key={x.session.id} s={x.session} right={usd(x.usd)}
            sub={`${modelLabel(x.session.models[0])} · ${t('sg.calls', { n: x.requests })}`} />)}
        </Panel>
      </div>
    </>
  )
}
