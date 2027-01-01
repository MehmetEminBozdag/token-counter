import { useMemo, useState } from 'react'
import { useApp } from '../App'
import { Panel, Seg } from '../components/ui'
import { DataTable, type Col } from '../components/table'
import type { Session } from '../lib/types'
import { ProjectName } from './Sessions'
import { sessionsIn, wasteGroups } from '../lib/aggregate'
import { compact, pct } from '../lib/format'
import { has, t, tl } from '../lib/i18n'
import { SignalPanels } from './Signals'

export function wasteTitle(id: string, fallback: string): string {
  return has('w.' + id) ? t('w.' + id) : fallback
}
function wasteFix(id: string, fallback: string): string {
  return has(`w.${id}.fix`) ? t(`w.${id}.fix`) : fallback
}

interface Heavy { s: Session; total: number; toolShare: number }
const heavyCols = (): Col<Heavy>[] => [
  { id: 'title', label: t('nav.sessions'), kind: 'text', filter: false, value: x => x.s.title, className: 'title',
    render: x => <span className="cell"><i className={'mdot t-' + x.s.tool} /><span>{x.s.title || '—'}</span></span> },
  { id: 'project', label: t('project'), kind: 'cat', value: x => x.s.project || '—', render: x => <ProjectName name={x.s.project} />,
    catLabel: v => <ProjectName name={v} /> },
  { id: 'ctx', label: t('se.context'), kind: 'num', value: x => x.total, render: x => '~' + compact(x.total), fmt: compact },
  { id: 'toolShare', label: t('tool') + ' %', kind: 'num', value: x => x.toolShare, render: x => pct(x.toolShare) },
]

export function Optimize() {
  const { rows, go } = useApp()
  const [tab, setTab] = useState<'waste' | 'context'>('waste')
  const [open, setOpen] = useState<string | null>(null)
  const sessions = useMemo(() => sessionsIn(rows).map(s => s.session), [rows])
  const groups = useMemo(() => wasteGroups(sessions), [sessions])
  const heavy = useMemo(() => sessions.filter(s => s.analysis && s.forkTasks === 0).map(s => {
    const parts = s.analysis!.context.parts
    const total = parts.reduce((a, p) => a + p.tokens, 0)
    const tool = parts.filter(p => /tool|arac/i.test(p.id)).reduce((a, p) => a + p.tokens, 0)
    return { s, total, toolShare: total ? tool / total : 0 }
  }).filter(x => x.total > 0), [sessions])
  const analysed = sessions.filter(s => s.analysis).length
  const cols = useMemo(heavyCols, [])

  return (
    <div className="body">
      <div className="row wrap">
        <Seg value={tab} onChange={setTab} options={[
          { id: 'waste', label: `${t('ov.waste')} · ${groups.length}` },
          { id: 'context', label: t('op.contextHeavy') },
        ]} />
        <span className="note">{analysed} / {sessions.length} {tl('sessions')} · {t('op.forks')}</span>
      </div>
      {tab === 'waste' ? (<>
        <SignalPanels />
        <Panel title={`${groups.length} ${t('op.findings')}`} right={<span>{t('op.signal')}</span>} flush>
          {groups.length === 0 && <div className="empty">{t('none.period')}</div>}
          {groups.map(g => (
            <div className="finding" key={g.id}>
              <button onClick={() => setOpen(open === g.id ? null : g.id)} aria-expanded={open === g.id}>
                <span className={'pill ' + (g.level === 'yuksek' ? 'bad' : g.level === 'orta' ? 'warn' : '')}>{t('op.level.' + g.level)}</span>
                <span className="ft">{wasteTitle(g.id, g.title)}</span>
                <span className="dim mono">{g.sessions} {t('op.sessions')}</span>
                <span className="mono">~{compact(g.tokens)} tok</span>
              </button>
              {open === g.id && (
                <div className="fb">
                  <div className="fix"><b>{t('op.fix')}:</b> {wasteFix(g.id, g.fix)}</div>
                  <div style={{ marginTop: 10 }} className="lbl dim">{t('op.examples')}</div>
                  {g.examples.map(s => (
                    <div className="li click" key={s.id} onClick={() => go('sessions', s.id)}>
                      <i className={'mdot t-' + s.tool} />
                      <div className="lx"><b>{s.title}</b><span>{s.project}</span></div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </Panel>
      </>) : (
        <Panel title={t('op.contextHeavy')} right={<span>{t('se.context.note')}</span>} flush>
          <div className="tbl-wrap">
            <DataTable rows={heavy} cols={cols} rowKey={x => x.s.id} initialSort={{ id: 'ctx', dir: 'desc' }}
              onRowClick={x => go('sessions', x.s.id)} />
          </div>

        </Panel>
      )}
    </div>
  )
}
