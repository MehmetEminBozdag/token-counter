import { useMemo } from 'react'
import { useApp } from '../App'
import { RankList, Sankey, StackedBars } from '../components/charts'
import { Panel } from '../components/ui'
import { daily, hourly, flows, groupBy, totals } from '../lib/aggregate'
import { compact, duration, pct, usageCost } from '../lib/format'
import { t } from '../lib/i18n'
import { familyOf, modelLabel, projectColor } from '../lib/models'

export function Spend() {
  const { rows, range, go, period, snap, tool, includeCompressed } = useApp()
  const tot = useMemo(() => totals(rows), [rows])
  const days = useMemo(() => daily(rows, range, m => familyOf(m).id), [rows, range])
  const hours = useMemo(() => (period === 'today' ? hourly(snap, tool, includeCompressed, m => familyOf(m).id) : null), [period, snap, tool, includeCompressed])
  const projects = useMemo(() => groupBy(rows, r => r.session.project || '—'), [rows])
  const tools = useMemo(() => groupBy(rows, r => r.session.tool), [rows])
  const efforts = useMemo(() => groupBy(rows, r => r.session.efforts[0] ?? '—'), [rows])
  const flow = useMemo(() => flows(rows, r => r.model, r => r.session.project || '—'), [rows])
  // Branch lens (CodeBurn "By branch"): keyed by project + branch so two projects' `main` never merge. Only rows with a
  // known branch take part; the rest is shown as coverage instead of one unknown bucket that would dwarf real branches.
  const branched = useMemo(() => rows.filter(r => r.branch), [rows])
  const branches = useMemo(() => groupBy(branched, r => (r.session.project || '—') + '\u0000' + r.branch), [branched])
  const branchShare = tot.usd ? totals(branched).usd / tot.usd : 0

  if (!rows.length) return <div className="body"><Panel><div className="empty">{t('none.period')}</div></Panel></div>
  return (
    <div className="body">
      <div className="grid2">
        <Panel title={t(hours ? 'sp.hourlyByModel' : 'sp.dailyByModel')} right={<span>{usageCost(tot)}</span>}>
          <StackedBars days={hours ?? days} hours={!!hours} height={190} />
        </Panel>
        <Panel title={t('sp.byProject')} right={<span>{projects.length}</span>}>
          <div className="scroll">
            <RankList max={30} onClick={k => go('sessions', undefined, k)}
              items={projects.map(g => ({ key: g.key, label: g.key, value: g, color: projectColor(g.key),
                sub: `${g.sessions} ${t('sessions').toLowerCase()} · ${compact(g.tokens)} tok · ${duration(g.activeSec)}` }))} />
          </div>
        </Panel>
      </div>
      <Panel title={t('sp.flow')} right={<span>{t('model')} → {t('project')}</span>}>
        <Sankey flows={flow} fromLabel={modelLabel} toLabel={k => k} fromClass={k => familyOf(k).cls} toColor={projectColor} />
      </Panel>
      <Panel title={t('sp.byBranch')} right={<span title={t('sp.branchCoverage.note')}>{t('sp.branchCoverage', { p: pct(branchShare) })}</span>}>
        {branches.length === 0 ? <div className="empty">{t('sp.noBranch')}</div> : (
          <div className="scroll">
            <RankList max={30} onClick={k => go('sessions', undefined, k.split('\u0000')[0])}
              items={branches.map(g => {
                const [project, branch] = g.key.split('\u0000')
                return { key: g.key, label: branch, value: g, color: projectColor(project),
                  sub: `${project} · ${g.sessions} ${t('sessions').toLowerCase()} · ${compact(g.tokens)} tok` }
              })} />
          </div>
        )}
      </Panel>
      <div className="grid2">
        <Panel title={t('sp.byTool')}>
          {tools.map(g => (
            <div className="li" key={g.key}>
              <i className={'mdot t-' + g.key} />
              <div className="lx"><b>{t('tool.' + g.key)}</b><span>{g.sessions} {t('sessions').toLowerCase()} · {compact(g.tokens)} tok · {duration(g.activeSec)}</span></div>
              <span className="val">{usageCost(g)}<small>{pct(tot.unpriced ? null : tot.usd ? g.usd / tot.usd : 0)}</small></span>
            </div>
          ))}
        </Panel>
        <Panel title="Effort">
          {efforts.map(g => (
            <div className="li" key={g.key}>
              <div className="lx"><b>{g.key}</b><span>{g.sessions} {t('sessions').toLowerCase()} · {compact(g.tokens)} tok</span></div>
              <span className="val">{usageCost(g)}<small>{pct(tot.unpriced ? null : tot.usd ? g.usd / tot.usd : 0)}</small></span>
            </div>
          ))}
        </Panel>
      </div>
    </div>
  )
}
