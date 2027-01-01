// Menu-bar usage blocks, laid out like CodeBurn's menu bar window: provider pills, period total, period picker,
// chart chips (Trend / Calendar / Forecast), then Models, Projects and Tips. Same CodeBurn-rule numbers as the app.
import { useMemo } from 'react'
import { Heatmap, StackedBars } from '../components/charts'
import { addDays, cacheHitRate, daily, filterRows, groupBy, heatmap, modelEfficiency, monthPace, periodRange, sessionsIn,
  startOfDay, streak, totals, wasteGroups, type PeriodId, type Row, type ToolFilter } from '../lib/aggregate'
import { compact, dateShort, int, pct, usageCost, usd } from '../lib/format'
import { t, tl } from '../lib/i18n'
import { familyOf, modelLabel, projectColor } from '../lib/models'
import { wasteTitle } from '../sections/Optimize'

export const PERIODS: PeriodId[] = ['today', '7d', '30d', 'month', '6m', 'all']
export const TOOLS: ToolFilter[] = ['all', 'claude', 'codex', 'antigravity']

/** Everything the usage blocks need for one (period, tool) choice. */
export function useUsage(all: Row[] | null, period: PeriodId, tool: ToolFilter) {
  const today = startOfDay(Date.now())
  return useMemo(() => {
    if (!all) return null
    const range = periodRange(period, today)
    const inPeriod = filterRows(all, range, 'all')
    const toolRows = tool === 'all' ? all : all.filter(r => r.session.tool === tool)
    const rows = tool === 'all' ? inPeriod : inPeriod.filter(r => r.session.tool === tool)
    const byTool = new Map(groupBy(inPeriod, r => r.session.tool).map(g => [g.key, g]))
    const tot = totals(rows)
    const allTools = tool === 'all' ? tot : totals(inPeriod)
    // Avoid a misleading "spend dropped" hint if a newer model has no price.
    const week = totals(filterRows(toolRows, { from: addDays(today, -6), to: addDays(today, 1) }, 'all'))
    const prior = totals(filterRows(toolRows, { from: addDays(today, -13), to: addDays(today, -6) }, 'all'))
    const delta = prior.usd > 0 && !week.unpriced && !prior.unpriced ? week.usd / prior.usd - 1 : null
    // Trend window: the period itself, except Today (last 14 days) and All (last 90 days), like CodeBurn.
    const span = period === 'today' ? 14 : period === 'all' ? 90 : Math.round((range.to - range.from) / 86_400_000)
    const from = period === 'today' || period === 'all' ? addDays(today, -(span - 1)) : range.from
    const win = { from, to: range.to }
    const trendRows = filterRows(toolRows, win, 'all')
    const days = daily(trendRows, win, m => familyOf(m).id)
    const prev = totals(filterRows(toolRows, { from: addDays(from, -span), to: from }, 'all'))
    const trendTotal = totals(trendRows)
    const active = days.filter(d => d.usd > 0)
    const sessions = sessionsIn(rows).map(s => s.session)
    let edits = 0, oneShot = 0
    for (const m of modelEfficiency(sessions).values()) { edits += m.editTurns; oneShot += m.oneShotTurns }
    return {
      tot, allTools, byTool, delta,
      trend: { days, span, total: trendTotal, prev, avg: active.length ? trendTotal.usd / active.length : 0,
        peak: days.reduce((m, d) => (d.usd > m.usd ? d : m), days[0]), yesterday: days.find(d => d.ms === addDays(today, -1)) },
      models: groupBy(rows, r => r.model).filter(g => g.usd > 0 || g.tokens > 0 || g.unpriced > 0),
      projects: groupBy(rows, r => r.session.project || '—').slice(0, 6),
      pace: monthPace(toolRows),
      heat: heatmap(toolRows, 15),
      streak: streak(toolRows),
      oneShot: edits ? oneShot / edits : null,
      waste: wasteGroups(sessions),
    }
  }, [all, period, tool, today])
}

type U = NonNullable<ReturnType<typeof useUsage>>

export function Pills({ u, tool, onTool }: { u: U; tool: ToolFilter; onTool: (t: ToolFilter) => void }) {
  return (
    <div className="cb-pills">
      {TOOLS.map(k => (
        <button key={k} className={'cb-pill' + (tool === k ? ' on' : '')} onClick={() => onTool(k)}>
          <span>{k !== 'all' && <i className={'mdot t-' + k} />}{t('tu.' + k)}</span>
          <b className="mono">{usageCost(k === 'all' ? u.allTools : u.byTool.get(k))}</b>
        </button>
      ))}
    </div>
  )
}

export function Hero({ u, period }: { u: U; period: PeriodId }) {
  return (
    <div className="cb-hero">
      <div className="cb-h"><span className="cb-dot" />{t(`p.${period}.long`)}</div>
      <div className="cb-hrow">
        <div className="cb-amount">{usageCost(u.tot)}</div>
        <div className="cb-side"><b className="mono">{int(u.tot.requests)}</b> {tl('calls')}<br />
          <span>{t('cb.atLeast', { n: int(u.tot.sessions) })}</span></div>
      </div>
      {u.tot.unpriced > 0 && <div className="cb-sub">{t('cb.missingPrice', { n: int(u.tot.unpriced) })}</div>}
    </div>
  )
}

export function Trend({ u }: { u: U }) {
  const { total, prev } = u.trend
  const vs = prev.usd > 0 && !prev.unpriced && !total.unpriced ? total.usd / prev.usd - 1 : null
  return (
    <div className="cb-panel">
      <div className="row"><span className="cb-sub">{t('tu.lastDays', { n: u.trend.span })}</span><span className="sp" />
        {vs != null && <span className={'cb-vs ' + (vs >= 0 ? 'up' : 'down')}>{vs >= 0 ? '↗' : '↘'} {vs >= 0 ? '+' : ''}{pct(vs)} {t('tu.vsPrior', { n: u.trend.span })}</span>}</div>
      <div className="cb-big">{usageCost(total)}</div>
      {total.unpriced > 0 && <div className="cb-sub">{t('cb.missingPrice', { n: int(total.unpriced) })}</div>}
      <StackedBars days={u.trend.days} height={104} />
      <div className="cb-stats">
        <div><span>{t('tu.avg')}</span><b>{u.trend.total.unpriced ? '≥' : ''}{usd(u.trend.avg)}</b></div>
        <div><span>{t('peak')}</span><b>{u.trend.peak && u.trend.peak.usd > 0 ? (total.unpriced ? '≥' : '') + usd(u.trend.peak.usd) : '—'}</b>
          {u.trend.peak && u.trend.peak.usd > 0 && <em>{dateShort(u.trend.peak.ms)}</em>}</div>
        <div><span>{t('yesterday')}</span><b>{(total.unpriced ? '≥' : '') + usd(u.trend.yesterday?.usd ?? 0)}</b></div>
      </div>
    </div>
  )
}

export function Calendar({ u }: { u: U }) {
  return (
    <div className="cb-panel">
      <div className="row"><span className="cb-sub">{t('cb.calendar.lede')}</span><span className="sp" />
        <span className="cb-sub">{t('ov.longest')}: {u.streak.longest}</span></div>
      <div className="cb-heat"><Heatmap cols={u.heat} /></div>
      <div className="cb-stats">
        <div><span>{t('cb.streak')}</span><b>{u.streak.current} {t('cb.days')}</b></div>
        <div><span>{t('ov.activeDays')}</span><b>{u.tot.activeDays}</b></div>
        <div><span>{t('tu.avg')}</span><b>{u.trend.total.unpriced ? '≥' : ''}{usd(u.trend.avg)}</b></div>
      </div>
    </div>
  )
}

export function Forecast({ u }: { u: U }) {
  const p = u.pace
  if (p.current.unpriced) return <div className="cb-panel">
    <div className="cb-sub">{t('ov.mtd')}</div>
    <div className="cb-big">{usageCost(p.current)}</div>
    <div className="cb-sub">{t('cb.missingPrice', { n: int(p.current.unpriced) })} · {t('ov.projected')} —</div>
  </div>
  const vs = !p.prevUnpriced && p.prevMonth > 0 ? p.mtd / p.prevMonth - 1 : null
  const now = new Date()
  const left = new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate() - now.getDate()
  return (
    <div className="cb-panel">
      <div className="row"><span className="cb-sub">{t('ov.projected')}</span><span className="sp" /><span className="cb-sub">{t('estimated')}</span></div>
      <div className="cb-big">{usd(p.projected)}</div>
      <div className="cb-meter"><i style={{ width: `${p.projected > 0 ? Math.min(100, (p.mtd / p.projected) * 100) : 0}%` }} /></div>
      <div className="cb-stats">
        <div><span>{t('ov.mtd')}</span><b>{usd(p.mtd)}</b></div>
        <div><span>{t('cb.toGo')}</span><b>{usd(Math.max(0, p.projected - p.mtd))}</b><em>{t('cb.daysLeft', { n: left })}</em></div>
        <div><span>{t('ov.vsPrev')}</span><b>{vs == null ? '—' : `${vs >= 0 ? '+' : ''}${pct(vs)}`}</b><em>{p.prevUnpriced ? '—' : usd(p.prevMonth)}</em></div>
      </div>
    </div>
  )
}

export function Models({ u }: { u: U }) {
  const max = Math.max(...u.models.map(m => m.usd), 0.0001)
  return (
    <section className="cb-sec">
      <div className="cb-shead"><span className="cb-dot" />{t('nav.models')}<span className="sp" /><span className="cb-col">{t('cost')}</span><span className="cb-col n">{t('calls')}</span></div>
      {u.models.length === 0 && <div className="cb-empty">{t('none.period')}</div>}
      {u.models.map(m => (
        <div className="cb-li" key={m.key}>
          <div className="cb-bar"><i className={familyOf(m.key).cls} style={{ width: `${Math.max(3, (m.usd / max) * 100)}%` }} /></div>
          <div className="cb-x"><b>{modelLabel(m.key)}</b><span>{compact(m.input)} in · {compact(m.output)} out · {compact(m.cacheRead)} cache read</span></div>
          <b className="mono cb-v">{usageCost(m)}</b><span className="mono cb-n">{int(m.requests)}</span>
        </div>
      ))}
      <div className="cb-foot">{t('tokens')} {compact(u.tot.input)} in · {compact(u.tot.output)} out · {pct(cacheHitRate(u.tot))} {tl('cacheHit')}</div>
    </section>
  )
}

export function Projects({ u }: { u: U }) {
  const max = Math.max(...u.projects.map(m => m.usd), 0.0001)
  if (!u.projects.length) return null
  return (
    <section className="cb-sec">
      <div className="cb-shead"><span className="cb-dot" />{t('tu.projects')}<span className="sp" /><span className="cb-col">{t('cost')}</span></div>
      {u.projects.map(p => (
        <div className="cb-li" key={p.key}>
          <div className="cb-bar"><i style={{ width: `${Math.max(3, (p.usd / max) * 100)}%`, background: projectColor(p.key) }} /></div>
          <div className="cb-x"><b>{p.key}</b><span>{p.sessions} {tl('sessions')} · {compact(p.tokens)} tok</span></div>
          <b className="mono cb-v">{usageCost(p)}</b>
        </div>
      ))}
    </section>
  )
}

export function Tips({ u }: { u: U }) {
  const hit = cacheHitRate(u.tot)
  const good: string[] = []
  if (hit != null && hit >= 0.9) good.push(t('cb.tip.cache', { p: pct(hit) }))
  if (u.oneShot != null && u.oneShot >= 0.7) good.push(t('cb.tip.oneShot', { p: pct(u.oneShot) }))
  if (u.streak.current >= 3) good.push(t('cb.tip.streak', { n: u.streak.current }))
  const { delta } = u
  if (delta != null && delta < -0.1) good.push(t('cb.tip.down', { p: pct(-delta) }))
  const bad = u.waste.slice(0, 2)
  // Risks (CodeBurn): spend jump, cold cache, lots of iteration, a month running well ahead of last month.
  const risks: string[] = []
  if (delta != null && delta > 0.25) risks.push(t('cb.risk.up', { p: pct(delta) }))
  if (hit != null && hit > 0 && hit < 0.5) risks.push(t('cb.risk.cache', { p: pct(hit) }))
  if (u.oneShot != null && u.oneShot < 0.5) risks.push(t('cb.risk.oneShot', { p: pct(u.oneShot) }))
  const p = u.pace
  if (!p.current.unpriced && !p.prevUnpriced && p.prevMonth > 0 && p.mtd > p.prevMonth * 1.3) risks.push(t('cb.risk.pace', { p: pct(p.mtd / p.prevMonth - 1), v: usd(p.projected) }))
  const n = good.length + bad.length + risks.length
  if (!n) return null
  return (
    <section className="cb-tips">
      <div className="cb-tips-h">💡 {t('cb.tips')}<span className="sp" /><span className="cb-col">{n} {t('cb.signals')}</span></div>
      {good.length > 0 && <><div className="cb-tips-k ok">✓ {t('cb.working')}</div>{good.map(g => <div className="cb-tip" key={g}>{g}</div>)}</>}
      {bad.length > 0 && <><div className="cb-tips-k warn">! {t('cb.improve')}</div>
        {bad.map(w => <div className="cb-tip" key={w.id}>{wasteTitle(w.id, w.title)} · {w.sessions} {t('op.sessions')} · ~{compact(w.tokens)} tok</div>)}</>}
      {risks.length > 0 && <><div className="cb-tips-k risk">▲ {t('cb.risks')}</div>{risks.map(r => <div className="cb-tip risk" key={r}>{r}</div>)}</>}
    </section>
  )
}
