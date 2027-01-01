import { useMemo, useState } from 'react'
import { useApp } from '../App'
import { Meter, Panel } from '../components/ui'
import { monthPace } from '../lib/aggregate'
import { ago, dateTime, usageCost, usd } from '../lib/format'
import { getLang, t } from '../lib/i18n'
import { unusedWindows } from '../lib/signals'
import type { Tool as AnyTool } from '../lib/types'

/** "%30" in Turkish, "30%" in English */
const per = (v: number) => getLang() === 'tr' ? `%${Math.round(v)}` : `${Math.round(v)}%`

type Tool = Exclude<AnyTool, 'other' | 'antigravity'>

// List prices (USD / month) of common individual plans. User-editable choice, stored on this device only.
const PLANS: Record<Tool, { id: string; label: string; usd: number }[]> = {
  claude: [{ id: 'pro', label: 'Claude Pro', usd: 20 }, { id: 'max5', label: 'Claude Max 5×', usd: 100 },
    { id: 'max20', label: 'Claude Max 20×', usd: 200 }],
  codex: [{ id: 'plus', label: 'ChatGPT Plus', usd: 20 }, { id: 'pro', label: 'ChatGPT Pro', usd: 200 }],
}

function readPlan(tool: Tool, fallback?: string | null): string {
  try { return localStorage.getItem('tc.plan.' + tool) ?? fallback ?? '' } catch { return fallback ?? '' }
}

/** One card per tool, answering two questions: how much limit is left, and does the subscription pay for itself. */
export function Plans() {
  const { all, snap } = useApp()
  const codexPlan = snap.limits.find(l => l.tool === 'codex')?.plan
  const [plans, setPlans] = useState<Record<Tool, string>>(() => ({
    claude: readPlan('claude'), codex: readPlan('codex', codexPlan ?? null),
  }))
  const money = useMemo(() => {
    const now = new Date()
    const prev = new Date(now.getFullYear(), now.getMonth() - 1, 1).getTime()
    const start = new Date(now.getFullYear(), now.getMonth(), 1).getTime()
    const of = (tool: Tool) => {
      const rows = all.filter(r => r.session.tool === tool)
      return { month: monthPace(rows).current, last: rows.reduce((a, r) => (r.ts >= prev && r.ts < start ? a + (r.usd ?? 0) : a), 0) }
    }
    return { claude: of('claude'), codex: of('codex') }
  }, [all])
  const set = (tool: Tool, id: string) => {
    setPlans(p => ({ ...p, [tool]: id }))
    try { localStorage.setItem('tc.plan.' + tool, id) } catch { /* ignore */ }
  }
  return (
    <div className="body">
      <div className="grid2">
        {(['claude', 'codex'] as Tool[]).map(tool => {
          const limit = snap.limits.find(l => l.tool === tool)
          const plan = PLANS[tool].find(p => p.id === plans[tool])
          const m = money[tool]
          const times = (v: number) => (v / plan!.usd).toLocaleString(undefined, { maximumFractionDigits: 1 })
          return (
            <Panel key={tool} title={<span className="row"><i className={'mdot t-' + tool} />{t('tool.' + tool)}</span>}
              right={limit && !limit.estimated ? <span>{t('pl.recorded')} {ago(Date.parse(limit.recordedAt))}</span> : limit?.estimated ? <span>{t('pl.estimated')}</span> : null}>
              <h4 className="q">{t('pl.q.left')}</h4>
              {!limit && <div className="empty">{t('pl.noLimits')}</div>}
              {limit?.windows.map(w => {
                const reset = w.resetsAt ? w.resetsAt * 1000 : null
                // a reading older than its window's reset no longer holds: the window started over
                const passed = reset != null && reset < Date.now()
                const used = passed ? 0 : w.usedPercent
                const past = unusedWindows(snap.usage?.signals?.windows ?? [], tool, w.id === '5h' ? 300 : 10080)
                return (
                  <div className="lim-card" key={w.id}>
                    <div className="lbl dim">{t('pl.w.' + w.id)}</div>
                    <div className="big">{used == null ? '—' : per(Math.max(0, 100 - Math.round(used)))} <small>{t('pl.left')}</small></div>
                    <Meter label={passed ? t('pl.renewed') : reset ? t('pl.renews', { at: dateTime(reset) }) : t('pl.renewUnknown')}
                      value={used == null ? '—' : t('pl.used', { p: per(used) })} ratio={(used ?? 0) / 100}
                      tone={(used ?? 0) > 85 ? 'bad' : (used ?? 0) > 60 ? 'warn' : undefined} />
                    {past && <p className="note">{t('pl.pastUnused', { p: per(past.unused), n: past.list.length })}</p>}
                  </div>
                )
              })}
              {limit && <p className="note">{limit.estimated && limit.basis
                ? t('pl.estimatedNote', { n: limit.basis.stops, limit: usd(limit.basis.limitUSD), cur: usd(limit.basis.currentUSD) }) : tool === 'claude' ? t('pl.live') : t('pl.stale')}</p>}
              <h4 className="q">{t('pl.q.worth')}</h4>
              <select className="pop" value={plans[tool]} onChange={e => set(tool, e.target.value)} aria-label={t('pl.plan')}>
                <option value="">{t('pl.pick')}</option>
                {PLANS[tool].map(x => <option key={x.id} value={x.id}>{x.label} · {usd(x.usd, 0)}</option>)}
              </select>
              {plan && m.last > 0 && <p className="worth">{t('pl.worthLast', { paid: usd(plan.usd, 0), api: usd(m.last), x: times(m.last) })}</p>}
              <p className="note">{t('pl.worthNow', { api: usageCost(m.month) })}</p>
            </Panel>
          )
        })}
      </div>
      <p className="note">{t('pl.noAg')} {t('apiEq.note')}</p>
    </div>
  )
}
