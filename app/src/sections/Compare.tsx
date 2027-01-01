import { useMemo, useState } from 'react'
import { useApp } from '../App'
import { Panel } from '../components/ui'
import { cacheHitRate, groupBy, modelEfficiency, sessionsIn } from '../lib/aggregate'
import { compact, int, pct, usd } from '../lib/format'
import { t } from '../lib/i18n'
import { familyOf, modelLabel } from '../lib/models'

interface Metric { label: string; a: number | null; b: number | null; fmt: (v: number | null) => string; better: 'low' | 'high' | null }

export function Compare() {
  const { rows } = useApp()
  const models = useMemo(() => groupBy(rows, r => r.model).filter(g => g.requests > 0), [rows])
  const eff = useMemo(() => modelEfficiency(sessionsIn(rows).map(s => s.session)), [rows])
  const [a, setA] = useState<string>('')
  const [b, setB] = useState<string>('')
  const ma = models.find(m => m.key === (a || models[0]?.key))
  const mb = models.find(m => m.key === (b || models[1]?.key))
  if (models.length < 2) return <div className="body"><Panel><div className="empty">{t('none.period')}</div></Panel></div>
  const ea = ma && eff.get(ma.key), eb = mb && eff.get(mb.key)
  const per = (g: typeof ma, f: (x: NonNullable<typeof ma>) => number) => (g && g.requests ? f(g) / g.requests : null)
  const metrics: Metric[] = [
    { label: t('cost'), a: ma?.usd ?? null, b: mb?.usd ?? null, fmt: v => usd(v), better: null },
    { label: t('calls'), a: ma?.requests ?? null, b: mb?.requests ?? null, fmt: int, better: null },
    { label: t('mo.costPerCall'), a: per(ma, g => g.usd), b: per(mb, g => g.usd), fmt: v => usd(v, 3), better: 'low' },
    { label: t('mo.outPerCall'), a: per(ma, g => g.output), b: per(mb, g => g.output), fmt: compact, better: null },
    { label: t('cacheHit'), a: ma ? cacheHitRate(ma) : null, b: mb ? cacheHitRate(mb) : null, fmt: v => pct(v), better: 'high' },
    { label: t('ov.oneShot'), a: ea && ea.editTurns ? ea.oneShotTurns / ea.editTurns : null,
      b: eb && eb.editTurns ? eb.oneShotTurns / eb.editTurns : null, fmt: v => pct(v), better: 'high' },
    { label: t('cmp.retries'), a: ea ? ea.retries : null, b: eb ? eb.retries : null, fmt: int, better: null }, // a raw count: it grows with use, so it has no winner
    { label: t('sessions'), a: ma?.sessions ?? null, b: mb?.sessions ?? null, fmt: int, better: null },
  ]
  const pick = (v: string, set: (x: string) => void, other?: string) => (
    <select className="pop" value={v} onChange={e => set(e.target.value)}>
      {models.filter(m => m.key !== other).map(m => <option key={m.key} value={m.key}>{modelLabel(m.key)} · {m.key}</option>)}
    </select>
  )
  const low = (ea?.editTurns ?? 0) < 20 || (eb?.editTurns ?? 0) < 20
  return (
    <div className="body">
      <Panel title={t('cmp.pick')} right={low ? <span className="pill warn">{t('cmp.lowSample')}</span> : null}>
        <div className="row wrap" style={{ gap: 12 }}>
          <i className={'mdot ' + familyOf(ma?.key ?? '').cls} />{pick(ma?.key ?? '', setA, mb?.key)}
          <span className="dim">vs</span>
          <i className={'mdot ' + familyOf(mb?.key ?? '').cls} />{pick(mb?.key ?? '', setB, ma?.key)}
        </div>
      </Panel>
      <Panel flush>
        <table>
          <thead><tr><th className="txt" /><th>{modelLabel(ma?.key ?? '')}</th><th>{modelLabel(mb?.key ?? '')}</th><th className="txt" style={{ width: '40%' }} /></tr></thead>
          <tbody>
            {metrics.map(m => {
              const hi = Math.max(m.a ?? 0, m.b ?? 0) || 1
              const win = m.better && m.a != null && m.b != null && m.fmt(m.a) !== m.fmt(m.b)
                ? ((m.better === 'low') === (m.a < m.b) ? 'a' : 'b') : null
              return (
                <tr key={m.label}>
                  <td>{m.label}</td>
                  <td className={win === 'a' ? 'pos' : ''} style={{ color: win === 'a' ? 'var(--ok)' : undefined }}>{m.fmt(m.a)}</td>
                  <td style={{ color: win === 'b' ? 'var(--ok)' : undefined }}>{m.fmt(m.b)}</td>
                  <td className="txt">
                    <div className="track" style={{ marginTop: 0 }}><i className={familyOf(ma?.key ?? '').cls} style={{ width: `${((m.a ?? 0) / hi) * 100}%` }} /></div>
                    <div className="track" style={{ marginTop: 3 }}><i className={familyOf(mb?.key ?? '').cls} style={{ width: `${((m.b ?? 0) / hi) * 100}%` }} /></div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </Panel>
      <p className="note">{t('ov.oneShot.note')} {t('apiEq.note')}</p>
    </div>
  )
}
