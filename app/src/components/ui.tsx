import logoWhite from '../assets/logo-white.png'
import logoBlack from '../assets/logo-black.png'
import { createContext, useCallback, useContext, useState, type ReactNode } from 'react'

export function Panel({ title, right, children, flush, className }: {
  title?: ReactNode; right?: ReactNode; children: ReactNode; flush?: boolean; className?: string
}) {
  return (
    <section className={'panel' + (className ? ' ' + className : '')}>
      {title != null && <div className="phead"><b>{title}</b>{right != null && <div className="r">{right}</div>}</div>}
      <div className={'pbody' + (flush ? ' flush' : '')}>{children}</div>
    </section>
  )
}

export function Stat({ label, value, sub }: { label: ReactNode; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="stat">
      <div className="lbl">{label}</div>
      <div className="v">{value}</div>
      {sub != null && <div className="d">{sub}</div>}
    </div>
  )
}

export function Seg<T extends string>({ value, options, onChange, label }: {
  value: T; options: { id: T; label: string; title?: string }[]; onChange: (v: T) => void; label?: string
}) {
  return (
    <div className="seg" role="radiogroup" aria-label={label}>
      {options.map(o => (
        <button key={o.id} role="radio" aria-checked={o.id === value} className={o.id === value ? 'on' : ''}
          title={o.title} onClick={() => onChange(o.id)}>{o.label}</button>
      ))}
    </div>
  )
}

export function Meter({ label, value, ratio, tone }: { label: ReactNode; value: ReactNode; ratio: number | null; tone?: string }) {
  const w = ratio == null ? 0 : Math.max(0, Math.min(1, ratio)) * 100
  return (
    <div className="meter">
      <div className="top"><span>{label}</span><b>{value}</b></div>
      <div className="track"><i className={tone} style={{ width: `${w}%` }} /></div>
    </div>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>
}

/* Tooltip: one floating element for the whole app, positioned at the pointer. */
interface TipState { x: number; y: number; content: ReactNode }
const TipCtx = createContext<{ show: (e: { clientX: number; clientY: number }, c: ReactNode) => void; hide: () => void }>({
  show: () => {}, hide: () => {},
})

export function TipHost({ children }: { children: ReactNode }) {
  const [tip, setTip] = useState<TipState | null>(null)
  const show = useCallback((e: { clientX: number; clientY: number }, content: ReactNode) => {
    const x = Math.min(e.clientX + 14, window.innerWidth - 290)
    const y = Math.min(e.clientY + 14, window.innerHeight - 120)
    setTip({ x, y, content })
  }, [])
  const hide = useCallback(() => setTip(null), [])
  return (
    <TipCtx.Provider value={{ show, hide }}>
      {children}
      {tip && <div className="tip" style={{ left: tip.x, top: tip.y }} role="tooltip">{tip.content}</div>}
    </TipCtx.Provider>
  )
}

export function useTip() { return useContext(TipCtx) }

export const Icon = {
  overview: <svg viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="9" rx="1" /><rect x="14" y="3" width="7" height="5" rx="1" /><rect x="14" y="12" width="7" height="9" rx="1" /><rect x="3" y="16" width="7" height="5" rx="1" /></svg>,
  sessions: <svg viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="4" rx="1" /><rect x="4" y="10" width="16" height="4" rx="1" /><rect x="4" y="16" width="16" height="4" rx="1" /></svg>,
  spend: <svg viewBox="0 0 24 24"><line x1="6" y1="20" x2="6" y2="13" /><line x1="12" y1="20" x2="12" y2="4" /><line x1="18" y1="20" x2="18" y2="9" /></svg>,
  optimize: <svg viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6" /><line x1="15" y1="15" x2="20" y2="20" /><path d="M8 10.5h5M10.5 8v5" /></svg>,
  models: <svg viewBox="0 0 24 24"><path d="M21 16V8a2 2 0 0 0-1-1.7l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.7l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z" /><path d="M3.3 7 12 12l8.7-5M12 22V12" /></svg>,
  compare: <svg viewBox="0 0 24 24"><path d="M8 3 4 7l4 4" /><path d="M4 7h16" /><path d="M16 21l4-4-4-4" /><path d="M20 17H4" /></svg>,
  plans: <svg viewBox="0 0 24 24"><rect x="2" y="5" width="20" height="14" rx="2" /><line x1="2" y1="10" x2="22" y2="10" /></svg>,
  subagents: <svg viewBox="0 0 24 24"><circle cx="6" cy="6" r="2.2" /><circle cx="18" cy="6" r="2.2" /><circle cx="12" cy="18" r="2.2" /><path d="M7.6 7.6 10.6 16M16.4 7.6 13.4 16M8.2 6h7.6" /></svg>,
  orkestra: <svg viewBox="0 0 24 24"><line x1="4" y1="6" x2="14" y2="6" /><line x1="8" y1="12" x2="20" y2="12" /><line x1="4" y1="18" x2="11" y2="18" /><circle cx="17" cy="6" r="1.5" /><circle cx="14" cy="18" r="1.5" /></svg>,
  settings: <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3" /><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1" /></svg>,
  refresh: <svg viewBox="0 0 24 24"><path d="M20 11a8 8 0 1 0-2.3 5.7" /><path d="M20 4v7h-7" /></svg>,
}

/** Brand mark: the white-ground logo in the light theme, the black-ground one in the dark theme (CSS picks). */
export function Logo() {
  return (
    <span className="logo" aria-hidden="true">
      <img className="logo-light" src={logoWhite} alt="" draggable={false} />
      <img className="logo-dark" src={logoBlack} alt="" draggable={false} />
    </span>
  )
}
