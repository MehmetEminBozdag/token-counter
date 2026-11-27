// Add-on: conversations that called subagents — Claude Agent/Task, Codex sub-threads, and other agents run from a
// shell (agy, codex exec, claude -p, gemini). Orkestra jobs (/orkestra) are excluded by the core and stay in Orkestra.
import { useMemo, useState } from 'react'
import { useApp } from '../App'
import { Panel } from '../components/ui'
import { applyFilters, DataTable, type Col, type Filters } from '../components/table'
import { compact, dateTime, int, usd } from '../lib/format'
import { t } from '../lib/i18n'
import { modelLabel } from '../lib/models'
import type { Session, SubagentCall } from '../lib/types'
import { ProjectName } from './Sessions'

interface Item { session: Session; usd: number; calls: SubagentCall[]; count: number; subTokens: number; lastTs: number }

const TOOL_ORDER = ['claude', 'codex', 'agy', 'gemini']

function callLabel(c: SubagentCall): string {
  const model = c.model ? ' · ' + (c.tool === 'claude' && !c.model.includes('-') ? c.model : modelLabel(c.model)) : ''
  return `${c.name}${model}`
}

export function CallChip({ c }: { c: SubagentCall }) {
  return (
    <span className="chip sa-chip" title={`${t('tool.' + c.tool)} · ${callLabel(c)} · ${c.count}×`}>
      <i className={'mdot t-' + c.tool} />{callLabel(c)}<b className="mono">×{c.count}</b>
    </span>
  )
}

export function Subagents() {
  const { rows, go } = useApp()
  const [filters, setFilters] = useState<Filters>({})

  const items = useMemo(() => {
    const m = new Map<string, Item>()
    for (const r of rows) {
      const sa = r.session.subagents
      if (!sa || (!sa.calls.length && !sa.threads)) continue
      const e = m.get(r.session.id) ?? { session: r.session, usd: 0, calls: sa.calls, count: sa.calls.reduce((a, c) => a + c.count, 0),
        subTokens: sa.tokens, lastTs: Date.parse(r.session.end) || 0 }
      e.usd += r.usd ?? 0
      m.set(r.session.id, e)
    }
    return [...m.values()]
  }, [rows])

  const byTool = useMemo(() => {
    const c = new Map<string, number>()
    for (const x of items) for (const k of x.calls) c.set(k.tool, (c.get(k.tool) ?? 0) + k.count)
    return [...c.entries()].sort((a, b) => TOOL_ORDER.indexOf(a[0]) - TOOL_ORDER.indexOf(b[0]))
  }, [items])

  const cols = useMemo<Col<Item>[]>(() => [
    { id: 'title', label: t('nav.sessions'), kind: 'text', filter: false, width: '23%', value: x => x.session.title, className: 'title',
      title: x => x.session.title,
      render: x => <span className="cell"><i className={'mdot t-' + x.session.tool} title={t('tool.' + x.session.tool)} />{x.session.title ? <span>{x.session.title}</span> : <span className="dim">{t('se.untitled')}</span>}</span> },
    { id: 'project', label: t('project'), kind: 'cat', width: '12%', value: x => x.session.project || '—', className: 'title',
      render: x => <ProjectName name={x.session.project} />, catLabel: v => <ProjectName name={v} /> },
    { id: 'agents', label: t('sa.agents'), kind: 'cat', width: '25%', className: 'title',
      value: x => [...new Set(x.calls.map(c => t('tool.' + c.tool)))].join(', ') || '—',
      render: x => <span className="sa-chips">{x.calls.slice(0, 4).map(c => <CallChip key={c.tool + c.name + c.model} c={c} />)}
        {x.calls.length > 4 && <span className="dim">+{x.calls.length - 4}</span>}</span> },
    { id: 'calls', label: t('sa.calls'), kind: 'num', width: '7%', value: x => x.count, render: x => int(x.count), fmt: v => int(v) },
    { id: 'subTokens', label: t('sa.subTokens'), kind: 'num', width: '12%', value: x => x.subTokens, render: x => x.subTokens ? compact(x.subTokens) : <span className="dim">—</span>, fmt: v => compact(v) },
    { id: 'cost', label: t('sa.total'), kind: 'num', width: '11%', value: x => x.usd, render: x => usd(x.usd), fmt: v => usd(v) },
    { id: 'last', label: t('se.last'), kind: 'num', width: '10%', value: x => x.lastTs, render: x => <span className="dim">{dateTime(x.lastTs)}</span> },
  ], [])

  const shown = useMemo(() => applyFilters(items, cols, filters), [items, cols, filters])
  const nFilters = Object.keys(filters).length

  return (
    <div className="body">
      <div>
        <div style={{ fontSize: 15, fontWeight: 620 }}>{t('sa.title')}</div>
        <p className="note">{t('sa.lede')}</p>
      </div>
      <div className="row wrap toolbar">
        {byTool.map(([tool, n]) => <span key={tool} className="chip"><i className={'mdot t-' + tool} />{t('tool.' + tool)}<b className="mono">{int(n)}</b></span>)}
        {nFilters > 0 && <button className="link" onClick={() => setFilters({})}>{t('tbl.clear')} ({nFilters})</button>}
        <span className="note">{shown.length} {t('sessions').toLowerCase()} · {usd(shown.reduce((a, x) => a + x.usd, 0))}</span>
      </div>
      <Panel flush>
        {items.length === 0 ? <div className="empty">{t('sa.empty')}</div> : (
          <div className="tbl-wrap">
            <DataTable rows={items} cols={cols} rowKey={x => x.session.id} fixed filters={filters} onFilters={setFilters}
              initialSort={{ id: 'last', dir: 'desc' }} onRowClick={x => go('sessions', x.session.id)} />
          </div>
        )}
      </Panel>
      <p className="note">{t('sa.note')}</p>
    </div>
  )
}
