import { getLang } from './i18n'

const locale = () => (getLang() === 'tr' ? 'tr-TR' : 'en-US')

export function usd(v: number | null | undefined, digits?: number): string {
  if (v == null || !Number.isFinite(v)) return '—'
  const d = digits ?? (Math.abs(v) >= 10000 ? 0 : 2)
  return new Intl.NumberFormat(locale(), { style: 'currency', currency: 'USD', minimumFractionDigits: d,
    maximumFractionDigits: d }).format(v)
}

export function compact(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  const a = Math.abs(v)
  const f = (n: number, s: string) => `${n.toLocaleString(locale(), { maximumFractionDigits: n < 10 ? 1 : 0 })}${s}`
  if (a >= 1e9) return f(v / 1e9, 'B')
  if (a >= 1e6) return f(v / 1e6, 'M')
  if (a >= 1e3) return f(v / 1e3, 'K')
  return Math.round(v).toLocaleString(locale())
}

export function int(v: number | null | undefined): string {
  return v == null || !Number.isFinite(v) ? '—' : Math.round(v).toLocaleString(locale())
}

export function pct(v: number | null | undefined, digits = 0): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return `${(v * 100).toLocaleString(locale(), { maximumFractionDigits: digits })}%`
}

export function duration(sec: number | null | undefined): string {
  if (sec == null || !Number.isFinite(sec) || sec <= 0) return '—'
  const tr = getLang() === 'tr'
  const h = Math.floor(sec / 3600)
  const m = Math.round((sec % 3600) / 60)
  if (h >= 1) return tr ? `${h} sa ${m} dk` : `${h}h ${m}m`
  if (m >= 1) return tr ? `${m} dk` : `${m}m`
  return tr ? `${Math.round(sec)} sn` : `${Math.round(sec)}s`
}

/** Elapsed wall time for idle breaks: days and hours when long ("3 gün 4 sa"). */
export function elapsed(sec: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return '—'
  const tr = getLang() === 'tr'
  const d = Math.floor(sec / 86400)
  if (d >= 1) { const h = Math.floor((sec % 86400) / 3600); return tr ? `${d} gün${h ? ` ${h} sa` : ''}` : `${d}d${h ? ` ${h}h` : ''}` }
  return duration(sec)
}

export function hourLabel(ms: number): string {
  return String(new Date(ms).getHours()).padStart(2, '0') + ':00'
}

export function dateShort(ms: number): string {
  return new Date(ms).toLocaleDateString(locale(), { day: 'numeric', month: 'short' })
}

export function dateTime(ms: number): string {
  return new Date(ms).toLocaleString(locale(), { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export function ago(ms: number, now = Date.now()): string {
  const s = Math.max(0, (now - ms) / 1000)
  const tr = getLang() === 'tr'
  if (s < 60) return tr ? 'az önce' : 'just now'
  if (s < 3600) return tr ? `${Math.round(s / 60)} dk önce` : `${Math.round(s / 60)}m ago`
  if (s < 86400) return tr ? `${Math.round(s / 3600)} sa önce` : `${Math.round(s / 3600)}h ago`
  return tr ? `${Math.round(s / 86400)} gün önce` : `${Math.round(s / 86400)}d ago`
}
