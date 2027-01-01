import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { MAX_DAILY, dayKey, monthly, type DayBucket, type Flow, type Totals } from '../lib/aggregate'
import { compact, dateShort, hourLabel, monthShort, usageCost, usd } from '../lib/format'
import { t } from '../lib/i18n'
import { FAMILY_ORDER, familyById } from '../lib/models'
import { useTip } from './ui'

/** Daily stacked bars by model family (CodeBurn "Daily spend by model"). `mono` draws single-series bars. */
export function StackedBars({ days, mono, height = 170, hours }: { days: DayBucket[]; mono?: boolean; height?: number; hours?: boolean }) {
  const tip = useTip()
  const byMonth = !hours && days.length > MAX_DAILY
  const bars = useMemo(() => (byMonth ? monthly(days) : days), [days, byMonth])
  const max = Math.max(...bars.map(d => d.usd), 0.0001)
  const scale = byMonth ? 88 : 100 // room for the amount written above a month
  const today = hours ? 'H' + String(new Date().getHours()).padStart(2, '0') : byMonth ? dayKey(Date.now()).slice(0, 7) : dayKey(Date.now())
  const label = (ms: number) => (hours ? hourLabel(ms) : byMonth ? monthShort(ms) : dateShort(ms))
  const families = useMemo(() => {
    const seen = new Set<string>()
    for (const d of days) for (const k of Object.keys(d.byFamily)) if (d.byFamily[k] > 0) seen.add(k)
    return FAMILY_ORDER.filter(f => seen.has(f))
  }, [days])
  const labels = byMonth ? bars : hours ? days.filter((_, i) => i % 6 === 0).concat(days.slice(-1)) : days.length > 1 ? [days[0], days[Math.floor(days.length / 2)], days[days.length - 1]] : days
  return (
    <div>
      <div className={'sbars' + (bars.length <= 3 ? ' few' : bars.length > 45 ? ' many' : '')} style={{ height }} onMouseLeave={tip.hide}>
        {bars.map(d => (
          <div key={d.day} className={'c' + (d.day === today ? ' today' : '')}
            onMouseMove={e => tip.show(e, (
              <div>
                <b>{hours ? `${hourLabel(d.ms)}–${hourLabel(d.ms + 3_600_000)}` : label(d.ms)}</b> · {usd(d.usd)}
                {!mono && families.filter(f => (d.byFamily[f] ?? 0) > 0).map(f => (
                  <div key={f} className="tr"><span><i className={familyById(f).cls} />{familyById(f).label}</span><span>{usd(d.byFamily[f])}</span></div>
                ))}
              </div>
            ))}>
            {mono
              ? <div className="one" style={{ height: `${(d.usd / max) * scale}%` }} />
              : families.map(f => (d.byFamily[f] ?? 0) > 0 && (
                <div key={f} className={'s ' + familyById(f).cls} style={{ height: `${((d.byFamily[f] ?? 0) / max) * scale}%` }} />
              ))}
            {byMonth && d.usd > 0 && <small>${compact(d.usd)}</small>}
          </div>
        ))}
      </div>
      <div className={'xax' + (byMonth ? ' months' : '')}>{labels.map(d => <span key={d.day}>{label(d.ms)}</span>)}</div>
      {!mono && families.length > 0 && (
        <div className="legend">{families.map(f => <span key={f}><i className={familyById(f).cls} />{familyById(f).label}</span>)}</div>
      )}
    </div>
  )
}

export function Heatmap({ cols }: { cols: { day: string; ms: number; usd: number }[][] }) {
  const tip = useTip()
  const vals = cols.flat().map(c => c.usd).filter(v => v > 0).sort((a, b) => a - b)
  const q = (p: number) => vals.length ? vals[Math.min(vals.length - 1, Math.floor(p * vals.length))] : 0
  const [q1, q2, q3] = [q(0.25), q(0.5), q(0.8)]
  const today = dayKey(Date.now())
  const lvl = (v: number) => v <= 0 ? '' : v <= q1 ? ' l1' : v <= q2 ? ' l2' : v <= q3 ? ' l3' : ' l4'
  return (
    <div className="heat" onMouseLeave={tip.hide}>
      {cols.map((col, i) => (
        <div className="col" key={i}>
          {col.map(c => (
            <div key={c.day} className={'cell' + lvl(c.usd) + (c.day === today ? ' today' : '')}
              onMouseMove={e => tip.show(e, <span><b>{dateShort(c.ms)}</b> · {c.usd > 0.0001 ? usd(c.usd) : c.usd > 0 ? t('estimated') : '—'}</span>)} />
          ))}
        </div>
      ))}
    </div>
  )
}

/** Two-column Sankey with straight-forward layout (no dependency): node height ∝ cost. */
export function Sankey({ flows, fromLabel, toLabel, fromClass, toColor }: {
  flows: Flow[]; fromLabel: (k: string) => string; toLabel: (k: string) => string; fromClass: (k: string) => string
  toColor?: (k: string) => string
}) {
  const tip = useTip()
  // Drawn at the panel's real pixel width so text stays 11px and the links get every pixel the labels leave.
  const box = useRef<HTMLDivElement>(null)
  const [W, setW] = useState(900)
  useLayoutEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(([e]) => setW(Math.max(320, Math.round(e.contentRect.width))))
    ro.observe(el)
    return () => ro.disconnect()
  }, [flows.length > 0]) // the box only exists once there are flows to draw
  const PAD = 10, GAP = 8, NODE = 10, SLOT = 30 // SLOT: two label lines (name, amount) per node
  const lay = useMemo(() => {
    const sum = (key: 'from' | 'to') => {
      const m = new Map<string, number>()
      for (const f of flows) m.set(f[key], (m.get(f[key]) ?? 0) + f.usd)
      return [...m.entries()].sort((a, b) => (a[0] === '__other' ? 1 : b[0] === '__other' ? -1 : b[1] - a[1]))
    }
    const L = sum('from'), R = sum('to')
    const n = Math.max(L.length, R.length)
    const H = Math.max(200, n * 40)
    // Node height ∝ log(1 + usd), scaled per column, so small models/projects stay visible next to big ones.
    // A link's thickness at each end is its share of that node, so both ends always fill their node exactly.
    const place = (list: [string, number][]) => {
      const out = new Map<string, { y: number; h: number; used: number; v: number }>()
      const logs = list.map(([, v]) => Math.log1p(Math.max(0, v)))
      const scale = (H - PAD * 2 - GAP * (list.length - 1)) / (logs.reduce((a, x) => a + x, 0) || 1)
      const hs = logs.map(x => Math.max(3, x * scale))
      const used = hs.reduce((a, h) => a + Math.max(h + GAP, SLOT), 0) - GAP
      let y = PAD + Math.max(0, (H - PAD * 2 - used) / 2)
      list.forEach(([k, v], i) => { out.set(k, { y, h: hs[i], used: 0, v }); y += Math.max(hs[i] + GAP, SLOT) })
      return out
    }
    return { L: place(L), R: place(R), H: Math.max(H, ...[L, R].map(l => l.length * SLOT + PAD * 2)) }
  }, [flows])
  if (!flows.length) return null
  for (const n of lay.L.values()) n.used = 0 // link offsets are recomputed on every render
  for (const n of lay.R.values()) n.used = 0
  const label = (k: string, f: (k: string) => string) => (k === '__other' ? t('other') : f(k))
  // Name on top, amount below: a column is as wide as its longest line, capped so links keep at least half the width.
  const side = (m: Map<string, { v: number }>, f: (k: string) => string) =>
    Math.min(W * 0.25, 16 + Math.max(0, ...[...m.entries()].map(([k, n]) => Math.max(textWidth(label(k, f)), textWidth(usd(n.v), true)))))
  const x0 = Math.round(side(lay.L, fromLabel)), x1 = Math.round(W - NODE - side(lay.R, toLabel))
  return (
    <div ref={box}>
    <svg className="sankey" viewBox={`0 0 ${W} ${lay.H}`} width={W} height={lay.H} onMouseLeave={tip.hide} role="img" aria-label={t('sp.flow')}>
      {flows.map((f, i) => {
        const a = lay.L.get(f.from)!, b = lay.R.get(f.to)!
        const ha = a.h * (f.usd / (a.v || 1)), hb = b.h * (f.usd / (b.v || 1))
        const ya = a.y + a.used, yb = b.y + b.used
        a.used += ha; b.used += hb
        const xa = x0 + NODE, mx = (xa + x1) / 2
        return (
          <path key={i} className="lnk"
            d={`M${xa},${ya} C${mx},${ya} ${mx},${yb} ${x1},${yb} L${x1},${yb + hb} C${mx},${yb + hb} ${mx},${ya + ha} ${xa},${ya + ha} Z`}
            style={{ fill: `var(--${fromClass(f.from)})` }}
            onMouseMove={e => tip.show(e, <span>{label(f.from, fromLabel)} → {label(f.to, toLabel)} · <b>{usd(f.usd)}</b></span>)} />
        )
      })}
      {[...lay.L.entries()].map(([k, n]) => (
        <g key={'l' + k}>
          <rect x={x0} y={n.y} width={NODE} height={n.h} rx={2} style={{ fill: `var(--${fromClass(k)})` }} />
          <text x={x0 - 8} y={n.y + n.h / 2 - 2} textAnchor="end">{fit(label(k, fromLabel), x0 - 16)}<tspan className="v" x={x0 - 8} dy={13}>{usd(n.v)}</tspan><title>{label(k, fromLabel)}</title></text>
        </g>
      ))}
      {[...lay.R.entries()].map(([k, n]) => (
        <g key={'r' + k}>
          <rect x={x1} y={n.y} width={NODE} height={n.h} rx={2} style={{ fill: toColor && k !== '__other' ? toColor(k) : 'var(--bar-hi)' }} />
          <text x={x1 + NODE + 8} y={n.y + n.h / 2 - 2}>{fit(label(k, toLabel), W - x1 - NODE - 16)}<tspan className="v" x={x1 + NODE + 8} dy={13}>{usd(n.v)}</tspan><title>{label(k, toLabel)}</title></text>
        </g>
      ))}
    </svg>
    </div>
  )
}

let measureCtx: CanvasRenderingContext2D | null | undefined
/** Rendered width of a Sankey label (11px sans) or amount (10.5px mono); falls back to an estimate without canvas. */
function textWidth(s: string, mono = false): number {
  if (measureCtx === undefined) {
    try { measureCtx = document.createElement('canvas').getContext('2d') } catch { measureCtx = null }
  }
  if (!measureCtx) return s.length * (mono ? 6.4 : 6.2)
  measureCtx.font = mono ? '10.5px ui-monospace, SFMono-Regular, Menlo, monospace' : '11px -apple-system, BlinkMacSystemFont, system-ui, sans-serif'
  return measureCtx.measureText(s).width
}

/** Shortens a label with an ellipsis until it fits `max` px; the full text stays in the SVG <title>. */
function fit(s: string, max: number): string {
  if (textWidth(s) <= max) return s
  let n = s.length
  while (n > 1 && textWidth(s.slice(0, n) + '…') > max) n--
  return s.slice(0, n) + '…'
}

/** Ranked list with an inline share bar. */
export function RankList({ items, onClick, max = 8 }: {
  items: { key: string; label: string; sub?: string; value: Pick<Totals, 'usd' | 'requests' | 'unpriced'>; dot?: string; color?: string }[]; onClick?: (k: string) => void; max?: number
}) {
  const top = items.slice(0, max)
  const hi = Math.max(...top.map(i => i.value.usd), 0.0001)
  if (!top.length) return <div className="empty">{t('none.period')}</div>
  return (
    <div>
      {top.map((it, i) => (
        <div key={it.key} className={'li' + (onClick ? ' click' : '')} onClick={onClick ? () => onClick(it.key) : undefined}>
          <span className="no">{String(i + 1).padStart(2, '0')}</span>
          {it.dot && <i className={'mdot ' + it.dot} />}
          {it.color && <i className="pdot" style={{ background: it.color }} />}
          <div className="lx"><b title={it.label}>{it.label}</b>{it.sub && <span>{it.sub}</span>}</div>
          <div className="bar-in"><div className="track"><i style={{ width: `${(it.value.usd / hi) * 100}%` }} /></div></div>
          <span className="val">{usageCost(it.value)}</span>
        </div>
      ))}
    </div>
  )
}
