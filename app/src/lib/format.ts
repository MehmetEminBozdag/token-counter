import { getLang } from './i18n'

const locale = () => (getLang() === 'tr' ? 'tr-TR' : 'en-US')
const currency = new Map<string, Intl.NumberFormat>()

export function usd(v: number | null | undefined, digits?: number): string {
  if (v == null || !Number.isFinite(v)) return '—'
  const d = digits ?? (Math.abs(v) >= 10000 ? 0 : 2)
  const key = locale() + d
  let fmt = currency.get(key)
  if (!fmt) {
    fmt = new Intl.NumberFormat(locale(), { style: 'currency', currency: 'USD', minimumFractionDigits: d, maximumFractionDigits: d })
    currency.set(key, fmt)
  }
  return fmt.format(v)
}

/** Ledger costs exclude calls without prices. Zero is meaningful only when the price is known. */
export function usageCost(cost: { usd: number; requests: number; unpriced: number } | undefined): string {
  if (!cost?.unpriced) return usd(cost?.usd ?? 0)
  if (cost.unpriced >= cost.requests && !cost.usd) return '—'
  return '≥' + usd(cost.usd)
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
  const minutes = Math.round(sec / 60)
  const h = Math.floor(minutes / 60)
  const m = minutes % 60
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

export function monthShort(ms: number): string {
  return new Date(ms).toLocaleDateString(locale(), { month: 'short' })
}

export function dateTime(ms: number): string {
  return new Date(ms).toLocaleString(locale(), { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

/** Running clock: "5:13", "1:02:09". */
export function clock(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60
  const p = (n: number) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${p(m)}:${p(r)}` : `${m}:${p(r)}`
}

/** How long a finished turn worked, in words: "1 saat 5 dakika", "5 dakika", "40 saniye". */
export function spanWords(sec: number): string {
  const s = Math.max(0, Math.round(sec))
  const tr = getLang() === 'tr'
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60)
  if (h > 0) return tr ? `${h} saat${m ? ` ${m} dakika` : ''}` : `${h} h${m ? ` ${m} min` : ''}`
  if (m > 0) return tr ? `${m} dakika` : `${m} min`
  return tr ? `${s} saniye` : `${s} s`
}

export function ago(ms: number, now = Date.now()): string {
  const s = Math.max(0, (now - ms) / 1000)
  const tr = getLang() === 'tr'
  if (s < 60) return tr ? 'az önce' : 'just now'
  if (s < 3600) return tr ? `${Math.round(s / 60)} dk önce` : `${Math.round(s / 60)}m ago`
  if (s < 86400) return tr ? `${Math.round(s / 3600)} sa önce` : `${Math.round(s / 3600)}h ago`
  return tr ? `${Math.round(s / 86400)} gün önce` : `${Math.round(s / 86400)}d ago`
}
