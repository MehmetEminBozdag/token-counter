import { useMemo } from 'react'
import { useApp } from '../App'
import { Heatmap, RankList, StackedBars } from '../components/charts'
import { Meter, Panel, Stat } from '../components/ui'
import { MAX_DAILY, cacheHitRate, daily, hourly, groupBy, heatmap, modelEfficiency, monthPace, sessionsIn, streak, totals, wasteGroups } from '../lib/aggregate'
import { compact, int, pct, usageCost, usd } from '../lib/format'
import { t, tl } from '../lib/i18n'
import { familyOf, modelLabel, projectColor } from '../lib/models'
import { wasteTitle } from './Optimize'

export function Overview() {
  const { rows, all, range, tool, go, period, snap, includeCompressed } = useApp()
  const tot = useMemo(() => totals(rows), [rows])
  const toolRows = useMemo(() => (tool === 'all' ? all : all.filter(r => r.session.tool === tool)), [all, tool])
  const days = useMemo(() => daily(rows, range, m => familyOf(m).id), [rows, range])
  const hours = useMemo(() => (period === 'today' ? hourly(snap, tool, includeCompressed, m => familyOf(m).id) : null), [period, snap, tool, includeCompressed])
  const heat = useMemo(() => heatmap(toolRows, 18), [toolRows])
  const st = useMemo(() => streak(toolRows), [toolRows])
  const pace = useMemo(() => monthPace(toolRows), [toolRows])
  const byTool = useMemo(() => groupBy(rows, r => r.session.tool), [rows])
  const byModel = useMemo(() => groupBy(rows, r => r.model), [rows])
  const projects = useMemo(() => groupBy(rows, r => r.session.project || '—'), [rows])
  const ses = useMemo(() => sessionsIn(rows), [rows])
  const sessionList = useMemo(() => ses.map(s => s.session), [ses])
  const eff = useMemo(() => {
    let e = 0, o = 0
    for (const m of modelEfficiency(sessionList).values()) { e += m.editTurns; o += m.oneShotTurns }
    return e ? o / e : null
  }, [sessionList])
  const waste = useMemo(() => wasteGroups(sessionList), [sessionList])
  const hit = cacheHitRate(tot)
  const nonEmpty = days.filter(d => d.usd > 0)
  const peak = days.reduce((m, d) => (d.usd > m.usd ? d : m), days[0] ?? { usd: 0, ms: 0, day: '', byFamily: {}, tokens: 0 })
  const yesterday = days.length > 1 ? days[days.length - 2] : null
  const driver = byModel[0]?.usd ? byModel[0] : undefined
  const atLeast = (unpriced: number) => (unpriced ? '≥' : '') // some calls have no price: a lower bound, not a blank
  const byMonth = !hours && days.length > MAX_DAILY
  const daysIn = new Date().getDate()
  const vsPrev = !pace.current.unpriced && !pace.prevUnpriced && pace.prevMonth > 0 ? pace.mtd / pace.prevMonth - 1 : null

  return (
    <div className="body">
      <div className="grid-hero">
        <Panel>
          <div className="hero">
            <div className="row"><span className="lbl">{t(`p.${period}.long`)}</span>
              {st.current > 1 && <span className="pill accent" style={{ marginLeft: 'auto' }}>{st.current} {t('ov.streak')}</span>}</div>
            <div className="v" title={t('apiEq.note')}>{usageCost(tot)}</div>
            <div className="d">{int(tot.requests)} {tl('calls')} · {int(tot.sessions)} {tl('sessions')} · {compact(tot.tokens)} {tl('tokens')}</div>
            <div className="d">{t('apiEq')}{tot.estimatedShare > 0.01 && <> · {pct(tot.estimatedShare)} {t('estimated')}</>}{tot.unpriced > 0 && <> · {int(tot.unpriced)} {t('unpriced')}</>}</div>
          </div>
          {byTool.length > 0 && (
            <div style={{ marginTop: 12 }}>
              {byTool.map(g => (
                <Meter key={g.key} label={<span className="row"><i className={'mdot t-' + g.key} />{t('tool.' + g.key)}</span>}
                  value={usageCost(g)} ratio={tot.usd ? g.usd / tot.usd : 0} />
              ))}
            </div>
          )}
        </Panel>
        <Panel title={t('ov.activity')} right={<span>{st.longest > 0 && `${t('ov.longest')}: ${st.longest}`}</span>}>
          <div className="row" style={{ alignItems: 'flex-start', gap: 16, flexWrap: 'wrap' }}>
            <Heatmap cols={heat} />
            <div>
              <div className="stat" style={{ boxShadow: 'none', border: 0, padding: 0 }}>
                <div className="lbl">{t('ov.activeDays')}</div><div className="v">{tot.activeDays}</div>
                <div className="d">{t('active')}: {Math.round(tot.activeSec / 3600)} {t('perDay') === 'gün' ? 'sa' : 'h'}</div>
              </div>
            </div>
          </div>
        </Panel>
        <Panel title={t('ov.efficiency')}>
          <Meter label={t('cacheHit')} value={pct(hit)} ratio={hit} tone="ok" />
          <Meter label={<span title={t('ov.oneShot.note')}>{t('ov.oneShot')}</span>} value={pct(eff)} ratio={eff} />
          <Meter label={t('output')} value={compact(tot.output)} ratio={tot.tokens ? tot.output / Math.max(1, tot.input + tot.output) : 0} tone="warn" />
          <p className="note" style={{ marginTop: 10 }}>{t('ov.oneShot.note')}</p>
        </Panel>
      </div>

      <div className="stats">
        <Stat label={t('ov.mtd')} value={usageCost(pace.current)}
          sub={vsPrev == null ? '—' : `${vsPrev >= 0 ? '+' : ''}${pct(vsPrev)} · ${t('ov.vsPrev')} ${usd(pace.prevMonth)}`} />
        <Stat label={t('ov.projected')} value={<>{atLeast(pace.current.unpriced)}{usd(pace.projected)} <small>{t('estimated')}</small></>}
          sub={daysIn < 4 ? t('ov.fewDays', { n: daysIn }) : `${usd(Math.max(0, pace.projected - pace.mtd))} ${t('perDay') === 'gün' ? 'kaldı' : 'to go'}`} />
        <Stat label={t('avgDay')} value={atLeast(tot.unpriced) + usd(nonEmpty.length ? tot.usd / nonEmpty.length : 0)} sub={`${nonEmpty.length} ${t('ov.activeDays')}`} />
        <Stat label={t('ov.driver')} value={driver ? modelLabel(driver.key) : '—'}
          sub={driver ? `${usd(driver.usd)} · ${pct(tot.usd ? driver.usd / tot.usd : 0)}` : ''} />
      </div>

      <Panel title={t(hours ? 'ov.hourly' : byMonth ? 'ov.monthly' : 'ov.daily')} right={<span>{byMonth && <>{t('total')} {usageCost(tot)} · </>}{t('peak')}{byMonth && ` (${t('ov.day')})`} {usd(peak?.usd ?? 0)}{yesterday && <> · {t('yesterday')} {usd(yesterday.usd)}</>}</span>}>
        {rows.length ? <StackedBars days={hours ?? days} hours={!!hours} /> : <div className="empty">{t('none.period')}</div>}
      </Panel>

      <div className="grid2">
        <Panel title={t('ov.topSessions')} right={<button className="link" onClick={() => go('sessions')}>{t('nav.sessions')} →</button>}>
          <RankList max={6} onClick={id => go('sessions', id)}
            items={[...ses].sort((a, b) => b.usd - a.usd).map(s => ({ key: s.session.id, label: s.session.title || '—',
              sub: `${s.session.project} · ${t('tool.' + s.session.tool)} · ${compact(s.tokens)} tok`, value: s,
              dot: 't-' + s.session.tool }))} />
        </Panel>
        <Panel title={t('ov.topProjects')} right={<button className="link" onClick={() => go('spend')}>{t('nav.spend')} →</button>}>
          <RankList max={6} onClick={k => go('sessions', undefined, k)}
            items={projects.map(g => ({ key: g.key, label: g.key, color: projectColor(g.key), sub: `${g.sessions} ${tl('sessions')} · ${compact(g.tokens)} tok`, value: g }))} />
        </Panel>
      </div>

      {waste.length > 0 && (
        <Panel title={t('ov.waste')} right={<button className="link" onClick={() => go('optimize')}>{t('ov.review')} →</button>}>
          {waste.slice(0, 3).map(w => (
            <div className="li" key={w.id}>
              <span className={'pill ' + (w.level === 'yuksek' ? 'bad' : 'warn')}>{t('op.level.' + w.level)}</span>
              <div className="lx"><b>{wasteTitle(w.id, w.title)}</b><span>{w.sessions} {t('op.sessions')} · ~{compact(w.tokens)} {t('op.tokens')}</span></div>
            </div>
          ))}
        </Panel>
      )}
    </div>
  )
}
