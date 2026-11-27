// Sortable, filterable data table used by every tabular view. Click a column name to sort (again to reverse);
// the funnel button left of the name filters the column: a checklist for categories, a two-handle range for numbers.
import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type Ref } from 'react'
import { createPortal } from 'react-dom'
import { t } from '../lib/i18n'

export type ColKind = 'text' | 'num' | 'cat'

// Filter buttons are hidden unless switched on (Sessions toolbar); a column with an active filter keeps its button.
const FILTERS_KEY = 'tc.filters'
export function getShowFilters(): boolean {
  try { return localStorage.getItem(FILTERS_KEY) === 'on' } catch { return false }
}
export function setShowFilters(v: boolean) {
  try { localStorage.setItem(FILTERS_KEY, v ? 'on' : 'off') } catch { /* ignore */ }
  window.dispatchEvent(new Event('tc-filters'))
}
export function useShowFilters(): boolean {
  const [v, setV] = useState(getShowFilters)
  useEffect(() => {
    const on = () => setV(getShowFilters())
    window.addEventListener('tc-filters', on)
    return () => window.removeEventListener('tc-filters', on)
  }, [])
  return v
}

/** Saved column widths (px) of a resizable table. */
function loadWidths(key?: string): Record<string, number> {
  if (!key) return {}
  try { return JSON.parse(localStorage.getItem('tc.cols.' + key) || '{}') as Record<string, number> } catch { return {} }
}
function saveWidths(key: string, w: Record<string, number>) {
  try { localStorage.setItem('tc.cols.' + key, JSON.stringify(w)) } catch { /* ignore */ }
}

export interface Col<T> {
  id: string
  label: ReactNode
  kind: ColKind
  /** Sort / filter value. Categories compare as strings, numbers numerically; null sorts last. */
  value: (r: T) => string | number | null
  render?: (r: T) => ReactNode
  /** How a category value is drawn in the filter list (e.g. with its colour dot). */
  catLabel?: (v: string) => ReactNode
  /** Number format for the range filter read-out. */
  fmt?: (v: number) => string
  filter?: boolean
  sort?: boolean
  width?: string
  className?: string
  title?: (r: T) => string | undefined
}

export type FilterVal = { kind: 'cat'; values: string[] } | { kind: 'range'; min: number; max: number }
export type Filters = Record<string, FilterVal>
export interface SortState { id: string; dir: 'asc' | 'desc' }

const catKey = (v: string | number | null) => (v == null || v === '' ? '—' : String(v))

export function applyFilters<T>(rows: T[], cols: Col<T>[], filters: Filters): T[] {
  const active = cols.filter(c => filters[c.id])
  if (!active.length) return rows
  return rows.filter(r => active.every(c => {
    const f = filters[c.id]
    const v = c.value(r)
    if (f.kind === 'cat') return f.values.includes(catKey(v))
    const n = typeof v === 'number' ? v : 0
    return n >= f.min && n <= f.max
  }))
}

export function sortRows<T>(rows: T[], cols: Col<T>[], sort: SortState | null): T[] {
  const c = sort && cols.find(x => x.id === sort.id)
  if (!c || !sort) return rows
  const dir = sort.dir === 'asc' ? 1 : -1
  return [...rows].sort((a, b) => {
    const va = c.value(a), vb = c.value(b)
    if (va == null && vb == null) return 0
    if (va == null) return 1
    if (vb == null) return -1
    if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * dir
    return String(va).localeCompare(String(vb), undefined, { numeric: true, sensitivity: 'base' }) * dir
  })
}

export function DataTable<T>({ rows, cols, rowKey, initialSort, filters, onFilters, onRowClick, isOpen, renderOpen,
  rowClass, rowRef, empty, fixed, sort: sortProp, onSort, resizeKey }: {
  rows: T[]
  cols: Col<T>[]
  rowKey: (r: T) => string
  initialSort?: SortState
  filters?: Filters
  onFilters?: (f: Filters) => void
  onRowClick?: (r: T) => void
  isOpen?: (r: T) => boolean
  renderOpen?: (r: T) => ReactNode
  rowClass?: (r: T) => string
  rowRef?: (r: T) => Ref<HTMLTableRowElement> | undefined
  empty?: ReactNode
  fixed?: boolean
  sort?: SortState | null
  onSort?: (s: SortState) => void
  /** columns can be resized by dragging the header edge; widths are remembered under this key.
   *  Double-click the edge: fit to content, double-click again: back to the width before. */
  resizeKey?: string
}) {
  const showFilters = useShowFilters()
  const tableRef = useRef<HTMLTableElement | null>(null)
  const [widths, setWidths] = useState<Record<string, number>>(() => loadWidths(resizeKey))
  const beforeFit = useRef<Record<string, number>>({})
  const resizable = !!resizeKey
  /** px widths of all columns as drawn now (so resizing one column leaves the others where they are) */
  const measured = (): Record<string, number> => {
    const out: Record<string, number> = {}
    tableRef.current?.querySelectorAll<HTMLTableCellElement>('thead th').forEach((th, i) => {
      const c = cols[i]
      if (c) out[c.id] = widths[c.id] ?? Math.round(th.getBoundingClientRect().width)
    })
    return out
  }
  const commit = (w: Record<string, number>) => { setWidths(w); if (resizeKey) saveWidths(resizeKey, w) }
  const startResize = (id: string, e: React.MouseEvent) => {
    e.preventDefault(); e.stopPropagation()
    const base = measured()
    const x0 = e.clientX, w0 = base[id] ?? 80
    let cur = base
    const move = (ev: MouseEvent) => { cur = { ...base, [id]: Math.max(48, Math.round(w0 + ev.clientX - x0)) }; setWidths(cur) }
    const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); commit(cur); document.body.classList.remove('col-resizing') }
    document.body.classList.add('col-resizing')
    window.addEventListener('mousemove', move)
    window.addEventListener('mouseup', up)
  }
  const autofit = (id: string, idx: number, e: React.MouseEvent) => {
    e.preventDefault(); e.stopPropagation()
    const base = measured()
    const tbl = tableRef.current
    if (!tbl) return
    let fit = 0
    const th = tbl.querySelectorAll<HTMLElement>('thead th')[idx]
    const thc = th?.querySelector<HTMLElement>('.thc')
    if (thc) fit = thc.scrollWidth + 28
    tbl.querySelectorAll<HTMLTableRowElement>('tbody tr:not(.detail)').forEach(tr => {
      const td = tr.children[idx] as HTMLElement | undefined
      if (!td) return
      let w = td.scrollWidth
      td.querySelectorAll<HTMLElement>('*').forEach(el => { w = Math.max(w, el.scrollWidth + (el.offsetLeft - td.offsetLeft)) })
      fit = Math.max(fit, w + 24)
    })
    fit = Math.min(Math.max(48, Math.ceil(fit)), 600)   // a very long title would push every other column away
    const now = base[id]
    if (Math.abs(now - fit) <= 2 && beforeFit.current[id] != null) {   // second double-click: back to the width before
      commit({ ...base, [id]: beforeFit.current[id] })
      delete beforeFit.current[id]
    } else {
      beforeFit.current[id] = now
      commit({ ...base, [id]: fit })
    }
  }
  // an opened row's detail stays as wide as the visible area when resized columns make the table scroll sideways
  useEffect(() => {
    const tbl = tableRef.current, box = tbl?.parentElement
    if (!tbl || !box) return
    const set = () => tbl.style.setProperty('--tbl-view', box.clientWidth + 'px')
    set()
    const ro = new ResizeObserver(set)
    ro.observe(box)
    return () => ro.disconnect()
  }, [])
  const custom = resizable && Object.keys(widths).length > 0
  const tableWidth = custom ? cols.reduce((a, c) => a + (widths[c.id] ?? 80), 0) : undefined
  const [ownFilters, setOwnFilters] = useState<Filters>({})
  const [ownSort, setOwnSort] = useState<SortState | null>(initialSort ?? null)
  const f = filters ?? ownFilters
  const setF = onFilters ?? setOwnFilters
  const sort = sortProp !== undefined ? sortProp : ownSort
  const setSort = onSort ?? setOwnSort
  const [pop, setPop] = useState<{ col: string; rect: DOMRect } | null>(null)
  const visible = useMemo(() => sortRows(applyFilters(rows, cols, f), cols, sort), [rows, cols, f, sort])
  const lastId = cols[cols.length - 1]?.id

  const clickSort = (c: Col<T>) => {
    if (c.sort === false) return
    if (sort?.id === c.id) setSort({ id: c.id, dir: sort.dir === 'asc' ? 'desc' : 'asc' })
    else setSort({ id: c.id, dir: c.kind === 'num' ? 'desc' : 'asc' })
  }
  const popCol = pop ? cols.find(c => c.id === pop.col) : undefined

  return (
    <>
      <table ref={tableRef} className={resizable ? 'resizable' : undefined}
        style={fixed || custom ? { tableLayout: 'fixed', ...(tableWidth ? { width: tableWidth, minWidth: '100%' } : {}) } : undefined}>
        {(cols.some(c => c.width) || custom) && <colgroup>{cols.map(c => {
          const w = custom ? widths[c.id] : undefined
          return <col key={c.id} style={w ? { width: w + 'px' } : c.width ? { width: c.width } : undefined} />
        })}</colgroup>}
        <thead><tr>
          {cols.map((c, idx) => {
            const on = !!f[c.id]
            const canFilter = c.filter !== false && c.id !== lastId && (showFilters || on)
            const sorted = sort?.id === c.id
            return (
              <th key={c.id} className={(c.kind === 'num' ? '' : 'txt') + (sorted ? ' sorted' : '')}
                aria-sort={sorted ? (sort!.dir === 'asc' ? 'ascending' : 'descending') : undefined}>
                <span className={'thc' + (c.kind === 'num' ? ' num' : '')}>
                  {canFilter && (
                    <button className={'fbtn' + (on ? ' on' : '')} aria-label={t('tbl.filter')} title={t('tbl.filter')}
                      onClick={e => {
                        e.stopPropagation()
                        const rect = e.currentTarget.getBoundingClientRect()   // read now: React clears currentTarget later
                        setPop(p => (p?.col === c.id ? null : { col: c.id, rect }))
                      }}>
                      <svg viewBox="0 0 16 16"><path d="M2.5 3.5h11l-4.2 5v4l-2.6 1.2V8.5z" /></svg>
                    </button>
                  )}
                  {c.sort === false ? <span className="thl">{c.label}</span> : (
                    <button className="thl" onClick={() => clickSort(c)}>
                      {c.label}<span className="arr">{sorted ? (sort!.dir === 'asc' ? '↑' : '↓') : '↕'}</span>
                    </button>
                  )}
                </span>
                {resizable && <span className="colrs" title={t('tbl.resize')} onClick={e => e.stopPropagation()}
                  onMouseDown={e => startResize(c.id, e)} onDoubleClick={e => autofit(c.id, idx, e)} />}
              </th>
            )
          })}
        </tr></thead>
        <tbody>
          {visible.map(r => {
            const k = rowKey(r)
            const open = isOpen?.(r) ?? false
            return (
              <Fragment key={k}>
                <tr className={(onRowClick ? 'click' : '') + (open ? ' open' : '') + (rowClass ? ' ' + rowClass(r) : '')}
                  ref={rowRef?.(r)} onClick={onRowClick ? () => onRowClick(r) : undefined}
                  aria-expanded={renderOpen ? open : undefined}>
                  {cols.map(c => (
                    <td key={c.id} className={(c.kind === 'num' ? '' : 'txt ') + (c.className ?? '')} title={c.title?.(r)}>
                      {c.render ? c.render(r) : catKey(c.value(r))}
                    </td>
                  ))}
                </tr>
                {open && renderOpen && <tr className="detail"><td colSpan={cols.length}>{renderOpen(r)}</td></tr>}
              </Fragment>
            )
          })}
        </tbody>
      </table>
      {visible.length === 0 && <div className="empty">{empty ?? t('none.period')}</div>}
      {pop && popCol && createPortal(
        <FilterPop col={popCol} rows={rows} rect={pop.rect} value={f[popCol.id]} onClose={() => setPop(null)}
          onChange={v => { const n = { ...f }; if (v) n[popCol.id] = v; else delete n[popCol.id]; setF(n) }} />,
        document.body,
      )}
    </>
  )
}

function FilterPop<T>({ col, rows, rect, value, onChange, onClose }: {
  col: Col<T>; rows: T[]; rect: DOMRect; value?: FilterVal; onChange: (v: FilterVal | null) => void; onClose: () => void
}) {
  const ref = useRef<HTMLDivElement | null>(null)
  const [pos, setPos] = useState({ left: rect.left, top: rect.bottom + 4 })
  useLayoutEffect(() => {
    const w = ref.current?.offsetWidth ?? 260
    const h = ref.current?.offsetHeight ?? 300
    setPos({ left: Math.max(8, Math.min(rect.left, window.innerWidth - w - 8)),
      top: rect.bottom + h + 8 > window.innerHeight ? Math.max(8, rect.top - h - 4) : rect.bottom + 4 })
  }, [rect])
  useEffect(() => {
    const down = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) onClose() }
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('mousedown', down)
    window.addEventListener('keydown', key)
    return () => { window.removeEventListener('mousedown', down); window.removeEventListener('keydown', key) }
  }, [onClose])
  return (
    <div className="fpop" ref={ref} style={{ left: pos.left, top: pos.top }} role="dialog" aria-label={t('tbl.filter')}>
      {col.kind === 'num'
        ? <RangeFilter col={col} rows={rows} value={value?.kind === 'range' ? value : undefined} onChange={onChange} />
        : <CatFilter col={col} rows={rows} value={value?.kind === 'cat' ? value : undefined} onChange={onChange} />}
    </div>
  )
}

function CatFilter<T>({ col, rows, value, onChange }: {
  col: Col<T>; rows: T[]; value?: { kind: 'cat'; values: string[] }; onChange: (v: FilterVal | null) => void
}) {
  const [q, setQ] = useState('')
  const opts = useMemo(() => {
    const m = new Map<string, number>()
    for (const r of rows) { const k = catKey(col.value(r)); m.set(k, (m.get(k) ?? 0) + 1) }
    return [...m.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
  }, [col, rows])
  const sel = new Set(value ? value.values : opts.map(o => o[0]))
  const needle = q.trim().toLocaleLowerCase()
  const shown = needle ? opts.filter(([k]) => k.toLocaleLowerCase().includes(needle)) : opts
  const set = (next: Set<string>) => onChange(next.size === opts.length ? null : { kind: 'cat', values: [...next] })
  return (
    <div className="fcat">
      {opts.length > 8 && <input className="search" autoFocus placeholder={t('tbl.search')} value={q} onChange={e => setQ(e.target.value)} />}
      <div className="row fact">
        <button className="link" onClick={() => onChange(null)}>{t('tbl.all')}</button>
        <button className="link" onClick={() => onChange({ kind: 'cat', values: [] })}>{t('tbl.none')}</button>
        {needle && <button className="link" onClick={() => set(new Set(shown.map(s => s[0])))}>{t('tbl.only')}</button>}
      </div>
      <div className="flist">
        {shown.map(([k, n]) => (
          <label key={k} className="fopt">
            <input type="checkbox" checked={sel.has(k)} onChange={e => {
              const next = new Set(sel)
              if (e.target.checked) next.add(k); else next.delete(k)
              set(next)
            }} />
            <span className="fl">{col.catLabel ? col.catLabel(k) : k}</span>
            <span className="dim mono">{n}</span>
          </label>
        ))}
      </div>
    </div>
  )
}

function RangeFilter<T>({ col, rows, value, onChange }: {
  col: Col<T>; rows: T[]; value?: { kind: 'range'; min: number; max: number }; onChange: (v: FilterVal | null) => void
}) {
  // Handles move over the sorted distinct values, so skewed data (a few huge sessions) stays easy to slice.
  const vals = useMemo(() => {
    const s = new Set<number>()
    for (const r of rows) { const v = col.value(r); s.add(typeof v === 'number' ? v : 0) }
    return [...s].sort((a, b) => a - b)
  }, [col, rows])
  const idx = (v: number, up: boolean) => {
    if (up) { let i = vals.length - 1; while (i > 0 && vals[i] > v) i--; return i }
    let i = 0; while (i < vals.length - 1 && vals[i] < v) i++; return i
  }
  const lo = value ? idx(value.min, false) : 0
  const hi = value ? idx(value.max, true) : vals.length - 1
  const fmt = col.fmt ?? ((v: number) => v.toLocaleString())
  const n = Math.max(0, vals.length - 1)
  const set = (a: number, b: number) => {
    const [x, y] = a <= b ? [a, b] : [b, a]
    onChange(x === 0 && y === n ? null : { kind: 'range', min: vals[x], max: vals[y] })
  }
  if (vals.length < 2) return <div className="note">{t('tbl.single')}</div>
  return (
    <div className="frange">
      <div className="row"><b className="mono">{fmt(vals[lo])}</b><span className="dim">–</span><b className="mono">{fmt(vals[hi])}</b>
        <span className="sp" /><button className="link" onClick={() => onChange(null)}>{t('tbl.reset')}</button></div>
      <div className="dual">
        <div className="dtrack"><i style={{ left: `${(lo / n) * 100}%`, right: `${100 - (hi / n) * 100}%` }} /></div>
        <input type="range" min={0} max={n} value={lo} aria-label="min" onChange={e => set(Math.min(Number(e.target.value), hi), hi)} />
        <input type="range" min={0} max={n} value={hi} aria-label="max" onChange={e => set(lo, Math.max(Number(e.target.value), lo))} />
      </div>
      <div className="row dim"><span>{fmt(vals[0])}</span><span className="sp" /><span>{fmt(vals[n])}</span></div>
    </div>
  )
}
