import { useMemo, useState } from 'react'
import { useApp } from '../App'
import { Panel, Seg } from '../components/ui'
import { DataTable, type Col } from '../components/table'
import { cacheHitRate, groupBy, modelEfficiency, sessionsIn, totals, type Group } from '../lib/aggregate'
import { compact, int, pct, usageCost, usd } from '../lib/format'
import { t } from '../lib/i18n'
import { familyOf, modelLabel } from '../lib/models'
import { ProjectName } from './Sessions'

type By = 'model' | 'effort' | 'project'
interface Item { key: string; model: string; sub: string; g: Group; oneShot: number | null; oneShotNote: string }

export function Models() {
  const { rows } = useApp()
  const [by, setBy] = useState<By>('model')
  const tot = useMemo(() => totals(rows), [rows])
  const eff = useMemo(() => modelEfficiency(sessionsIn(rows).map(s => s.session)), [rows])
  const items = useMemo<Item[]>(() => {
    const subOf = (r: (typeof rows)[number]) => (by === 'effort' ? r.session.efforts[0] ?? '—' : by === 'project' ? r.session.project || '—' : '')
    return groupBy(rows, r => r.model + '\u0000' + subOf(r)).filter(g => g.tokens > 0 || g.usd > 0 || g.unpriced > 0).map(g => {
      const [model, sub] = g.key.split('\u0000')
      const e = by === 'model' ? eff.get(model) : undefined
      return { key: g.key, model, sub, g, oneShot: e && e.editTurns ? e.oneShotTurns / e.editTurns : null,
        oneShotNote: e ? `${e.oneShotTurns}/${e.editTurns}` : '' }
    })
  }, [rows, by, eff])
  const nModels = new Set(items.map(i => i.model)).size

  const cols = useMemo<Col<Item>[]>(() => {
    const c: Col<Item>[] = [
      { id: 'model', label: t('model'), kind: 'cat', value: x => modelLabel(x.model),
        render: x => <span className="cell"><i className={'mdot ' + familyOf(x.model).cls} /><span>{modelLabel(x.model)}</span><span className="tag">{x.model}</span></span>,
        catLabel: v => v },
    ]
    if (by !== 'model') c.push({ id: 'sub', label: by === 'effort' ? 'Effort' : t('project'), kind: 'cat', value: x => x.sub,
      render: x => (by === 'project' ? <ProjectName name={x.sub} /> : x.sub), catLabel: v => (by === 'project' ? <ProjectName name={v} /> : v) })
    c.push(
      { id: 'calls', label: t('calls'), kind: 'num', value: x => x.g.requests, render: x => int(x.g.requests), fmt: int },
      { id: 'input', label: t('input'), kind: 'num', value: x => x.g.input, render: x => compact(x.g.input), fmt: compact },
      { id: 'output', label: t('output'), kind: 'num', value: x => x.g.output, render: x => compact(x.g.output), fmt: compact },
      { id: 'cacheWrite', label: t('cacheWrite'), kind: 'num', value: x => x.g.cacheWrite, render: x => compact(x.g.cacheWrite), fmt: compact },
      { id: 'cacheRead', label: t('cacheRead'), kind: 'num', value: x => x.g.cacheRead, render: x => compact(x.g.cacheRead), fmt: compact },
      { id: 'hit', label: t('cacheHit'), kind: 'num', value: x => cacheHitRate(x.g), render: x => pct(cacheHitRate(x.g)), fmt: v => pct(v) },
      { id: 'usd', label: t('cost'), kind: 'num', value: x => x.g.unpriced && x.g.unpriced === x.g.requests ? null : x.g.usd,
        render: x => usageCost(x.g), fmt: v => usd(v) },
      { id: 'per', label: t('mo.costPerCall'), kind: 'num', value: x => (x.g.requests && !x.g.unpriced ? x.g.usd / x.g.requests : null),
        render: x => <span className="dim">{x.g.requests && !x.g.unpriced ? usd(x.g.usd / x.g.requests, 3) : '—'}</span>, fmt: v => usd(v, 3) },
    )
    if (by === 'model') c.push({ id: 'oneShot', label: t('ov.oneShot'), kind: 'num', value: x => x.oneShot,
      render: x => <span title={x.oneShotNote}>{x.oneShot == null ? '—' : pct(x.oneShot)}</span> })
    return c
  }, [by])

  return (
    <div className="body">
      <div className="row wrap">
        <Seg value={by} onChange={setBy} options={[
          { id: 'model', label: t('mo.byModel') }, { id: 'effort', label: 'Effort' }, { id: 'project', label: t('project') },
        ]} />
        <span className="note">{t('apiEq.note')}</span>
      </div>
      <Panel flush title={t('mo.count', { n: nModels })} right={<span>{usageCost(tot)}</span>}>
        <div className="tbl-wrap">
          <DataTable key={by} rows={items} cols={cols} rowKey={x => x.key} initialSort={{ id: 'usd', dir: 'desc' }} />
        </div>
      </Panel>
    </div>
  )
}
