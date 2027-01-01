import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { buildRows, filterRows, periodRange, type PeriodId, type Range, type Row, type ToolFilter } from './lib/aggregate'
import { useSnapshot } from './lib/data'
import { ago } from './lib/format'
import { getLang, setLang, t, tl, type Lang } from './lib/i18n'
import type { Session, Snapshot } from './lib/types'
import { Icon, Logo, Seg, TipHost } from './components/ui'
import { Overview } from './sections/Overview'
import { Sessions } from './sections/Sessions'
import { Spend } from './sections/Spend'
import { Optimize } from './sections/Optimize'
import { Models } from './sections/Models'
import { Compare } from './sections/Compare'
import { Plans } from './sections/Plans'
import { Orkestra } from './sections/Orkestra'
import { Subagents } from './sections/Subagents'
import { Settings } from './sections/Settings'

export type Section = 'overview' | 'sessions' | 'spend' | 'optimize' | 'models' | 'compare' | 'plans' | 'orkestra' | 'subagents' | 'settings'

const NAV: { id: Section; key?: string; addon?: boolean }[] = [
  { id: 'overview', key: '1' }, { id: 'sessions', key: '2' }, { id: 'spend', key: '3' }, { id: 'optimize', key: '4' },
  { id: 'models', key: '5' }, { id: 'compare', key: '6' }, { id: 'plans', key: '7' }, { id: 'orkestra', key: '8', addon: true },
  { id: 'subagents', key: '9', addon: true },
]

export interface Ctx {
  snap: Snapshot
  sessions: Map<string, Session>
  /** earlier id of a continued conversation → the id it is listed under */
  alias: Map<string, string>
  all: Row[]
  rows: Row[]
  range: Range
  period: PeriodId
  tool: ToolFilter
  go: (s: Section, focus?: string, project?: string) => void
  focus: string | null
  focusProject: string | null
  includeCompressed: boolean
  setIncludeCompressed: (v: boolean) => void
  refresh: (force?: boolean) => Promise<void> | void
  busy: boolean
  setLangAndRender: (l: Lang) => void
}

const AppCtx = createContext<Ctx | null>(null)
export function useApp(): Ctx {
  const c = useContext(AppCtx)
  if (!c) throw new Error('AppCtx missing')
  return c
}

function readPref<T extends string>(k: string, ok: readonly T[], d: T): T {
  try { const v = localStorage.getItem(k) as T | null; return v && ok.includes(v) ? v : d } catch { return d }
}
function writePref(k: string, v: string) { try { localStorage.setItem(k, v) } catch { /* ignore */ } }

const PERIODS = ['today', '7d', '30d', 'month', '6m', 'all'] as const
const TOOLS = ['all', 'claude', 'codex', 'antigravity'] as const

export function App() {
  const { snap, error, busy, loadedAt, refresh } = useSnapshot()
  const [section, setSection] = useState<Section>(() => readPref('tc.section', [...NAV.map(n => n.id), 'settings'] as Section[], 'overview'))
  const [period, setPeriod] = useState<PeriodId>(() => readPref('tc.period', PERIODS, '30d'))
  const [tool, setTool] = useState<ToolFilter>(() => readPref('tc.tool', TOOLS, 'all'))
  const [focus, setFocus] = useState<string | null>(null)
  const [focusProject, setFocusProject] = useState<string | null>(null)
  const [includeCompressed, setIncl] = useState<boolean>(() => readPref('tc.zst', ['on', 'off'] as const, 'on') === 'on')
  const [, setTick] = useState(0)
  const [lang, setLangState] = useState<Lang>(getLang())

  useEffect(() => { writePref('tc.section', section) }, [section])
  useEffect(() => { writePref('tc.period', period) }, [period])
  useEffect(() => { writePref('tc.tool', tool) }, [tool])
  useEffect(() => { writePref('tc.zst', includeCompressed ? 'on' : 'off') }, [includeCompressed])
  useEffect(() => {   // the menu-bar popover asks the main window to open a conversation
    if (!(window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__) return
    let off: (() => void) | null = null
    void import('@tauri-apps/api/event').then(({ listen }) => listen<string>('tc:focus-session', e => {
      setSection('sessions'); setFocus(e.payload); setFocusProject(null)
    })).then(f => { off = f })
    return () => { off?.() }
  }, [])
  useEffect(() => { const i = window.setInterval(() => setTick(x => x + 1), 30_000); return () => window.clearInterval(i) }, [])
  useEffect(() => {
    document.documentElement.lang = lang
    const p = navigator.userAgent.includes('Mac') ? 'macos' : navigator.userAgent.includes('Windows') ? 'windows' : 'linux'
    document.documentElement.dataset.platform = p
  }, [lang])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey) || e.altKey) return
      const n = NAV.find(x => x.key === e.key)
      if (n) { e.preventDefault(); setSection(n.id); setFocus(null); setFocusProject(null) }
      else if (e.key === ',') { e.preventDefault(); setSection('settings') }
      else if (e.key.toLowerCase() === 'r') { e.preventDefault(); void refresh(false) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [refresh])

  const built = useMemo(() => (snap ? buildRows(snap, { includeCompressed }) : null), [snap, includeCompressed])
  const all = useMemo(() => built?.rows ?? [], [built])
  const range = useMemo(() => periodRange(period), [period, loadedAt])
  const rows = useMemo(() => filterRows(all, range, tool), [all, range, tool])

  const ctx: Ctx | null = snap && built ? {
    // a session folded into the conversation that continues it opens that conversation
    snap, sessions: built.sessions, alias: built.alias, all, rows, range, period, tool, focus: focus && (built.alias.get(focus) ?? focus), focusProject, busy, refresh,
    includeCompressed, setIncludeCompressed: setIncl,
    go: (s, f, p) => { setSection(s); setFocus(f ?? null); setFocusProject(p ?? null) },
    setLangAndRender: l => { setLang(l); setLangState(l) },
  } : null

  const showBar = !['settings', 'orkestra', 'plans'].includes(section)
  return (
    <TipHost>
      <div className="drag" data-tauri-drag-region />
      <div className="win" key={lang}>
        <nav className="sb" data-tauri-drag-region>
          <div className="app"><Logo /><b>Token Counter</b></div>
          {NAV.map((n, i) => (
            <div key={n.id}>
              {n.addon && NAV[i - 1] && !NAV[i - 1].addon && <div className="nav-h">{t('nav.addons')}</div>}
              <button className={'ni' + (section === n.id ? ' on' : '')} onClick={() => { setSection(n.id); setFocus(null); setFocusProject(null) }}
                aria-current={section === n.id ? 'page' : undefined}>
                {Icon[n.id as keyof typeof Icon]}{t('nav.' + n.id)}<span className="k">{n.key ? `⌘${n.key}` : ''}</span>
              </button>
            </div>
          ))}
          <div className="push" />
          <button className={'ni' + (section === 'settings' ? ' on' : '')} onClick={() => setSection('settings')}>
            {Icon.settings}{t('nav.settings')}<span className="k">⌘,</span>
          </button>
          <div className="status">
            {built ? <>{built.sessions.size} {tl('sessions')} · <b>{ago(loadedAt)}</b></> : t('loading')}
          </div>
        </nav>
        <main className="ct">
          <header className="bar" data-tauri-drag-region>
            <span className="t">{t('nav.' + section)}</span>
            {showBar && <span className="scope">{t(`p.${period}.long`)} · {t('tool.' + tool)}</span>}
            <span className="sp" />
            {showBar && (
              <>
                <Seg value={period} onChange={setPeriod} label="period"
                  options={PERIODS.map(p => ({ id: p, label: t('p.' + p), title: t(`p.${p}.long`) }))} />
                <select className="pop" value={tool} onChange={e => setTool(e.target.value as ToolFilter)} aria-label={t('tool')}>
                  {TOOLS.map(x => <option key={x} value={x}>{t('tool.' + x)}</option>)}
                </select>
              </>
            )}
            <button className={'btn' + (busy ? ' spin' : '')} onClick={() => void refresh(false)} disabled={busy} title="⌘R">
              {Icon.refresh}{busy ? t('refreshing') : t('refresh')}
            </button>
          </header>
          <div className={'switch-line' + (busy && snap ? ' on' : '')} />
          {error && snap && <div style={{ padding: '8px 20px 0' }}><div className="banner">{t('err.stale')} <span className="dim">({error.message})</span></div></div>}
          {ctx ? (
            <AppCtx.Provider value={ctx}>
              <Body section={section} />
            </AppCtx.Provider>
          ) : error ? (
            <div className="center">
              <div className="big">{t('err.title')}</div>
              <div>{t('err.' + error.kind) !== 'err.' + error.kind ? t('err.' + error.kind) : error.message}</div>
              <button className="btn btn-p" onClick={() => void refresh(false)}>{t('err.retry')}</button>
            </div>
          ) : (
            <div className="center"><div className="big">{t('loading')}</div><div className="loader" /><div className="note">{t('loading.cold')}</div></div>
          )}
          <footer className="hint">
            <span><span className="k">⌘1–9</span>{getLang() === 'tr' ? 'Gezin' : 'Navigate'}</span>
            <span><span className="k">⌘R</span>{t('refresh')}</span>
            <span><span className="k">⌘,</span>{t('nav.settings')}</span>
            <span className="r">{snap ? `${t('apiEq')} · ${snap.pricing.verifiedAt}` : ''}</span>
          </footer>
        </main>
      </div>
    </TipHost>
  )
}

function Body({ section }: { section: Section }): ReactNode {
  switch (section) {
    case 'overview': return <Overview />
    case 'sessions': return <Sessions />
    case 'spend': return <Spend />
    case 'optimize': return <Optimize />
    case 'models': return <Models />
    case 'compare': return <Compare />
    case 'plans': return <Plans />
    case 'orkestra': return <Orkestra />
    case 'subagents': return <Subagents />
    case 'settings': return <Settings />
  }
}
