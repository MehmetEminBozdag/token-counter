import { useMemo, useState } from 'react'
import { useApp } from '../App'
import { Meter, Panel } from '../components/ui'
import { monthPace } from '../lib/aggregate'
import { ago, dateTime, usageCost, usd } from '../lib/format'
import { getLang, t } from '../lib/i18n'

/** "%30" in Turkish, "30%" in English */
const per = (v: number) => getLang() === 'tr' ? `%${Math.round(v)}` : `${Math.round(v)}%`
import type { Tool as AnyTool } from '../lib/types'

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

export function Plans() {
  const { all, snap } = useApp()
  const codexLimit = snap.limits.find(l => l.tool === 'codex')
  const [plans, setPlans] = useState<Record<Tool, string>>(() => ({
    claude: readPlan('claude'), codex: readPlan('codex', codexLimit?.plan ?? null),
  }))
  const pace = useMemo(() => ({
    claude: monthPace(all.filter(r => r.session.tool === 'claude')),
    codex: monthPace(all.filter(r => r.session.tool === 'codex')),
  }), [all])
  const set = (tool: Tool, id: string) => {
    setPlans(p => ({ ...p, [tool]: id }))
    try { localStorage.setItem('tc.plan.' + tool, id) } catch { /* ignore */ }
  }
  return (
    <div className="body">
      <Panel title={t('pl.limits')} right={codexLimit && <span>Codex · {t('pl.recorded')} {ago(Date.parse(codexLimit.recordedAt))}</span>}>
        {snap.limits.length === 0 && <div className="empty">{t('pl.noLimits')}</div>}
        {snap.limits.map(l => (
          <div key={l.tool}>
            <div className="row"><i className={'mdot t-' + l.tool} /><b>{t('tool.' + l.tool)}</b>{l.plan && <span className="tag">{l.plan}</span>}
              {l.estimated && <span className="tag">{t('pl.estimated')}</span>}</div>
            {l.windows.map(w => {
              const reset = w.resetsAt ? w.resetsAt * 1000 : null
              // a reading older than its window's reset no longer holds: the window started over
              const passed = reset != null && reset < Date.now()
              const u = passed ? 0 : (w.usedPercent ?? 0) / 100
              return (
                <Meter key={w.id} tone={u > 0.85 ? 'bad' : u > 0.6 ? 'warn' : undefined}
                  label={<span>{t('pl.w.' + w.id)} <span className="dim">· {t('pl.resets')} {reset ? (passed ? t('pl.wasReset') : dateTime(reset)) : '—'}</span></span>}
                  value={passed ? t('pl.wasReset') : w.usedPercent == null ? '—'
                    : `${per(w.usedPercent)} · ${per(Math.max(0, 100 - Math.round(w.usedPercent)))} ${t('pl.left')}`} ratio={u} />
              )
            })}
            <p className="note" style={{ marginTop: 8 }}>{l.estimated && l.basis
              ? t('pl.estimatedNote', { n: l.basis.stops, limit: usd(l.basis.limitUSD), cur: usd(l.basis.currentUSD) }) : t('pl.stale')}</p>
          </div>
        ))}
      </Panel>
      <Panel title={t('pl.subscription')} right={<span>{t('ov.mtd')}</span>}>
        {(['claude', 'codex'] as Tool[]).map(tool => {
          const plan = PLANS[tool].find(p => p.id === plans[tool])
          const p = pace[tool]
          const mult = plan && !p.current.unpriced ? p.mtd / plan.usd : null
          return (
            <div className="li" key={tool} style={{ alignItems: 'flex-start' }}>
              <i className={'mdot t-' + tool} style={{ marginTop: 5 }} />
              <div className="lx">
                <b>{t('tool.' + tool)}</b>
                <span>{t('apiEq')}: {usageCost(p.current)} · {t('ov.projected')}: {p.current.unpriced ? '—' : usd(p.projected)}</span>
                {plan && <Meter label={plan.label} value={mult == null ? '—' : `${mult.toLocaleString(undefined, { maximumFractionDigits: 1 })}× ${t('pl.multiple')}`}
                  ratio={Math.min(1, (mult ?? 0) / 10)} tone={mult != null && mult >= 1 ? 'ok' : undefined} />}
              </div>
              <select className="pop" value={plans[tool]} onChange={e => set(tool, e.target.value)} aria-label={t('pl.plan')}>
                <option value="">{t('pl.none')}</option>
                {PLANS[tool].map(x => <option key={x.id} value={x.id}>{x.label} · {usd(x.usd, 0)}</option>)}
              </select>
            </div>
          )
        })}
        <p className="note" style={{ marginTop: 10 }}>{t('pl.subscription.note')} {t('apiEq.note')}</p>
      </Panel>
    </div>
  )
}
