import { useEffect, useMemo, useRef, useState } from 'react'
import { useApp } from '../App'
import { Panel, useTip } from '../components/ui'
import { applyFilters, DataTable, setShowFilters, useShowFilters, type Col, type Filters } from '../components/table'
import { sessionsIn } from '../lib/aggregate'
import { compact, dateTime, duration, elapsed, int, usd } from '../lib/format'
import { layoutTasks } from '../lib/timeline'
import { familyActiveSec, runActiveSec, taskWork, type RunInfo, type TaskWork } from '../lib/taskwork'
import { has, t, tl } from '../lib/i18n'
import { useLiveSessions } from '../lib/live'
import { setApproval, useResumeSettings } from '../lib/resume'
import { AutoTag, LimitCards } from '../tray/Limits'
import { familyOf, modelLabel, projectColor } from '../lib/models'
import type { Session, Task } from '../lib/types'
import { wasteTitle } from './Optimize'
import { ContentSearch } from './ContentSearch'

interface Item { session: Session; usd: number; tokens: number; requests: number; lastTs: number; activeSec: number
  /** conversations forked from this one (Claude app), listed in its detail; the row shows the family total */
  forks: Item[]
  /** headless agent runs this conversation started from a command (lane, codex exec, claude -p, agy) */
  subs: Item[] }

export function ProjectName({ name }: { name: string }) {
  return <span className="cell"><i className="pdot" style={{ background: projectColor(name) }} /><span>{name || '—'}</span></span>
}

export function Sessions() {
  const { rows, sessions, focus, focusProject, snap } = useApp()
  const liveSessions = useLiveSessions()
  const [asked, setAsked] = useState(0)
  const [resumeSettings] = useResumeSettings(asked)
  // a conversation and the runs nested under it (a running sub-run also marks its parent running)
  const liveById = useMemo(() => new Map(
    // a conversation stopped on the usage limit shows as "limited" until it continues
    (liveSessions ?? []).flatMap(s => [[`${s.tool}:${s.id}`, s.limit ? (s.limit.kind === 'net' ? 'cut' : 'limited') : s.state] as const,
      ...(s.subs ?? []).map(c => [`${c.tool}:${c.id}`, c.state] as const)]),
  ), [liveSessions])
  const [q, setQ] = useState('')
  const [searched, setSearched] = useState('') // words looked up inside the conversations
  const search = () => { if (q.trim().length >= 2) setSearched(q.trim()) }
  const [filters, setFilters] = useState<Filters>(() => (focusProject ? { project: { kind: 'cat', values: [focusProject] } } : {}) as Filters)
  const [open, setOpen] = useState<string | null>(focus)
  const showFilters = useShowFilters()
  const ref = useRef<HTMLTableRowElement | null>(null)
  useEffect(() => { if (focusProject) setFilters(f => ({ ...f, project: { kind: 'cat', values: [focusProject] } })) }, [focusProject])

  const items = useMemo(() => {
    const m = new Map<string, Item>()
    for (const r of rows) {
      const e = m.get(r.session.id) ?? { session: r.session, usd: 0, tokens: 0, requests: 0, lastTs: 0, activeSec: r.session.activeMs / 1000, forks: [], subs: [] }
      e.usd += r.usd ?? 0; e.tokens += r.tokens; e.requests += r.requests
      m.set(r.session.id, e)
    }
    for (const e of m.values()) e.lastTs = Date.parse(e.session.end) || 0
    // forks and headless agent runs join the conversation they came from (followed up to the root); the row shows the
    // family total. A subagent's own runs nest under the same root.
    const up = (e: Item) => {
      const p = e.session.forkOf ?? e.session.parent
      return p && m.has(p) ? m.get(p)! : null
    }
    const root = (e: Item) => {
      let r = e
      for (let i = 0, p = up(r); i < 8 && p; i++, p = up(r)) r = p
      return r
    }
    const isSub = (e: Item, r: Item) => {
      for (let x: Item | null = e, i = 0; x && x !== r && i < 8; x = up(x), i++) if (!x.session.forkOf && x.session.parent) return true
      return false
    }
    const fams = new Map<string, Item>()
    for (const e of m.values()) {
      const r = root(e)
      const fam = fams.get(r.session.id) ?? { ...r, usd: 0, tokens: 0, requests: 0, lastTs: 0, activeSec: 0, forks: [], subs: [] }
      fam.usd += e.usd; fam.tokens += e.tokens; fam.requests += e.requests
      // a subagent's time ran inside its parent's command: count it once, under the conversation that waited for it
      if (e === r || !isSub(e, r)) fam.activeSec += e.activeSec
      fam.lastTs = Math.max(fam.lastTs, e.lastTs)
      // a run that never reached a model (only Claude Code's local <synthetic> error, e.g. a CLI without sign-in) did
      // no work: its counts stay in the family total (as in the ledger), it gets no row of its own
      const dud = e.tokens === 0 && e.session.models.length === 0
      if (e !== r && !(dud && isSub(e, r))) (isSub(e, r) ? fam.subs : fam.forks).push(e)
      fams.set(r.session.id, fam)
    }
    for (const f of fams.values()) {
      f.forks.sort((a, b) => b.lastTs - a.lastTs); f.subs.sort((a, b) => b.lastTs - a.lastTs)
      if (f.subs.length) {
        // a run's time joins the task that started it, merged with the conversation's own working time
        for (const x of f.subs) x.activeSec = runActiveSec(x)
        f.activeSec += familyActiveSec(f.session, f.subs) - (m.get(f.session.id)?.activeSec ?? 0)
      }
    }
    const list = [...fams.values()]
    if (focus && !m.has(focus)) {
      const s = sessions.get(focus)
      if (s) list.unshift({ session: s, usd: s.costUSD ?? 0, tokens: s.tokens?.total ?? 0, requests: s.requests, lastTs: Date.parse(s.end) || 0, activeSec: s.activeMs / 1000, forks: [], subs: [] })
    }
    const needle = q.trim().toLocaleLowerCase()
    return needle ? list.filter(x => (x.session.title + ' ' + x.session.project).toLocaleLowerCase().includes(needle)) : list
  }, [rows, sessions, focus, q])

  // approved in the modes that ask: stays on for later stops (in "always" mode everything continues, no badge)
  const autoOn = (s: Session) => resumeSettings.mode !== 'always' && resumeSettings.approvals[`${s.tool}:${s.id}`] === true

  const cols = useMemo<Col<Item>[]>(() => [
    { id: 'title', label: t('nav.sessions'), kind: 'text', filter: false, width: '30%', value: x => x.session.title, className: 'title',
      title: x => x.session.title,
      render: ({ session, forks, subs }) => {
        const state = [session, ...forks.map(f => f.session), ...subs.map(f => f.session)].map(s => liveById.get(`${s.tool}:${s.id}`))
          .reduce<string | undefined>((a, st) => (a === 'running' || a === 'waiting' ? a
          : st === 'running' || st === 'waiting' || st === 'limited' || st === 'cut' ? st : a), undefined)
        return <span className="cell">
          <i className={'mdot t-' + session.tool} title={t('tool.' + session.tool)} />
          <span className={session.title ? undefined : 'dim'}>{session.title || t('se.untitled')}</span>
          {forks.length > 0 && <span className="fork-n" title={t('se.forksHint')}>⑂ {forks.length}</span>}
          {subs.length > 0 && <span className="fork-n sub-n" title={t('se.subsHint')}>↳ {subs.length}</span>}
          <LiveTag state={state} />
          {autoOn(session) && <AutoTag onOff={() => void setApproval(session.tool, session.id, null).then(() => setAsked(n => n + 1))} />}
        </span>
      } },
    { id: 'project', label: t('project'), kind: 'cat', width: '14%', value: x => x.session.project || '—', className: 'title',
      render: x => <ProjectName name={x.session.project} />, catLabel: v => <ProjectName name={v} /> },
    { id: 'tool', label: t('tool'), kind: 'cat', width: '8%', value: x => t('tool.' + x.session.tool),
      catLabel: v => <span className="cell"><i className={'mdot t-' + (v === t('tool.codex') ? 'codex' : v === t('tool.antigravity') ? 'antigravity' : 'claude')} />{v}</span> },
    { id: 'model', label: t('model'), kind: 'cat', width: '11%', className: 'title', value: x => modelLabel(x.session.models[0] ?? '') ,
      render: x => <span className="cell">{x.session.models[0] && <i className={'mdot ' + familyOf(x.session.models[0]).cls} />}<span>{x.session.models.slice(0, 2).map(modelLabel).join(', ') || '—'}</span></span>,
      catLabel: v => v },
    { id: 'active', label: t('active'), kind: 'num', width: '7%', value: x => x.activeSec, render: x => duration(x.activeSec), fmt: v => duration(v) },
    { id: 'calls', label: t('se.calls'), kind: 'num', width: '7%', value: x => x.requests, render: x => int(x.requests), fmt: v => int(v) },
    { id: 'tokens', label: t('tokens'), kind: 'num', width: '8%', value: x => x.tokens, render: x => compact(x.tokens), fmt: v => compact(v) },
    { id: 'cost', label: t('cost'), kind: 'num', width: '8%', value: x => x.usd, render: x => usd(x.usd), fmt: v => usd(v) },
    { id: 'last', label: t('se.last'), kind: 'num', width: '10%', value: x => x.lastTs, render: x => <span className="dim">{dateTime(x.lastTs)}</span> },
  ], [liveById, resumeSettings])

  const projects = useMemo(() => [...new Set(sessionsIn(rows).map(x => x.session.project || '—'))].sort((a, b) => a.localeCompare(b)), [rows])
  const shown = useMemo(() => applyFilters(items, cols, filters), [items, cols, filters])
  const pf = filters.project
  const projectSel = pf && pf.kind === 'cat' && pf.values.length === 1 ? pf.values[0] : ''
  const nFilters = Object.keys(filters).length

  useEffect(() => { if (focus) { setOpen(focus); window.setTimeout(() => ref.current?.scrollIntoView({ block: 'center' }), 50) } }, [focus])

  return (
    <div className="body fill">
      <div className="row wrap toolbar">
        <input className="search" placeholder={t('se.search')} value={q} onChange={e => { setQ(e.target.value); if (!e.target.value) setSearched('') }}
          onKeyDown={e => { if (e.key === 'Enter') search() }} aria-label={t('se.search')} />
        <button className="btn" disabled={q.trim().length < 2} onClick={search}>{t('se.inside')} ↵</button>
        <select className="pop" value={projectSel} aria-label={t('project')} onChange={e => {
          const v = e.target.value
          setFilters(f => { const n = { ...f }; if (v) n.project = { kind: 'cat', values: [v] }; else delete n.project; return n })
        }}>
          <option value="">{t('se.allProjects')}</option>
          {projects.map(p => <option key={p} value={p}>{p}</option>)}
        </select>
        {projectSel && <span className="chip"><i className="pdot" style={{ background: projectColor(projectSel) }} />{projectSel}
          <button aria-label={t('tbl.reset')} onClick={() => setFilters(f => { const n = { ...f }; delete n.project; return n })}>×</button></span>}
        {nFilters > 0 && <button className="link" onClick={() => setFilters({})}>{t('tbl.clear')} ({nFilters})</button>}
        {!searched && <span className="note">{shown.length} {tl('sessions')} · {usd(shown.reduce((a, x) => a + x.usd, 0))}</span>}
        <span className="sp" />
        <label className="switch" title={t('tbl.filtersHint')}>
          <input type="checkbox" checked={showFilters} onChange={e => setShowFilters(e.target.checked)} />
          <span className="knob" aria-hidden="true" />{t('tbl.filters')}
        </label>
      </div>
      {liveSessions && liveSessions.some(s => s.limit) && (
        <div className="lim-main"><LimitCards list={liveSessions} limits={snap.limits} settings={resumeSettings} /></div>
      )}
      {searched ? <ContentSearch query={searched} onClose={() => { setSearched(''); setQ('') }} /> : <Panel flush>
        <div className="tbl-wrap">
          <DataTable rows={items} cols={cols} rowKey={x => x.session.id} fixed resizeKey="sessions" filters={filters} onFilters={setFilters}
            initialSort={{ id: 'last', dir: 'desc' }}
            onRowClick={x => setOpen(open === x.session.id ? null : x.session.id)} isOpen={x => open === x.session.id}
            renderOpen={x => <Family item={x} live={liveById} />}
            rowRef={x => (x.session.id === focus || [...x.forks, ...x.subs].some(f => f.session.id === focus) ? ref : undefined)} />
        </div>
      </Panel>}
    </div>
  )
}

function LiveTag({ state }: { state?: string }) {
  if (state === 'cut') return <span className="session-live limited">{t('rs.netTag')}</span>
  if (state === 'limited') return <span className="session-live limited">{t('rs.tag')}</span>
  if (state !== 'running' && state !== 'waiting') return null
  return (
    <span className={'session-live ' + state}>
      <i aria-hidden="true" className={'st ' + (state === 'running' ? 'st-run' : 'st-wait')} />
      {t(state === 'running' ? 'tr.running' : 'tr.waiting')}
    </span>
  )
}

/** Task tooltip: working time with its agents, then the conversation itself and each agent (time, tokens, cost). */
function TaskTip({ w }: { w: TaskWork }) {
  return (
    <div className="task-tip">
      <b>{dateTime((w.task.start as number) * 1000)}</b> · {duration(w.activeSec)}{w.agents.length > 0 && <span className="dim"> · {t('se.withAgents')}</span>}
      <div>{w.task.prompt.slice(0, 120)}</div>
      <div className="tr"><span>{t('tokens')}</span><span>{compact(w.tokens)}</span></div>
      <div className="tr"><span>{t('cost')}</span><span>{usd(w.costUSD)}</span></div>
      {w.agents.length > 0 && <>
        <div className="tt-h">{t('se.workBy')}</div>
        <div className="tr"><span>{t('se.self')}</span><span>{duration(w.ownActiveSec)}</span></div>
        {w.agents.map((a, i) => (
          <div className="tt-ag" key={i}>
            <span><i className={'mdot t-' + a.tool} />{a.kind === 'run' ? '↳ ' : ''}{a.name.slice(0, 80) || t('se.untitled')}</span>
            <span className="mono">{duration(a.activeSec)} · {compact(a.tokens)} · {usd(a.costUSD)}</span>
          </div>
        ))}
      </>}
    </div>
  )
}

/** A conversation's detail, plus the conversations forked from it and the agent runs it started (each opens its
 *  own detail). A fork's detail also shows the original's tasks up to the fork, without their time and cost. */
function Family({ item, live }: { item: Item; live: Map<string, string> }) {
  const { focus } = useApp()
  const [sel, setSel] = useState<string | null>(() => ([...item.forks, ...item.subs].some(f => f.session.id === focus) ? focus : null))
  const fork = item.forks.find(f => f.session.id === sel)
  const sub = item.subs.find(f => f.session.id === sel)
  const shown = (fork ?? sub)?.session ?? item.session
  let inherited: Task[] = []
  if (fork) {
    const own = fork.session.tasks.map(x => x.start).filter((x): x is number => x != null)
    const cut = own.length ? Math.min(...own) : (Date.parse(fork.session.start) || 0) / 1000
    inherited = item.session.tasks.filter(x => x.start != null && x.start < cut)
  }
  const row = (f: Item, mark: string) => (
    <button key={f.session.id} className={'fork-row' + (sel === f.session.id ? ' on' : '')} onClick={() => setSel(f.session.id)}>
      <span className="tray-sub-t">{mark} <i className={'mdot t-' + f.session.tool} /> {f.session.title || t('se.untitled')}</span>
      <LiveTag state={live.get(`${f.session.tool}:${f.session.id}`)} />
      <span className="mono">{duration(f.activeSec)} · {int(f.requests)} · {compact(f.tokens)} · {usd(f.usd)}</span>
    </button>
  )
  return (
    <div className="stack">
      {(item.forks.length > 0 || item.subs.length > 0) && (
        <div className="forks">
          <button className={'fork-row' + (sel == null ? ' on' : '')} onClick={() => setSel(null)}>
            <b>{t('se.original')}</b><span className="dim">{dateTime(Date.parse(item.session.end) || 0)}</span>
          </button>
          {item.forks.length > 0 && <div className="lbl dim fork-h">{t('se.forks')} · {item.forks.length}
            <span className="note"> · {t('se.forksNote')}</span></div>}
          {item.forks.map(f => row(f, '⑂'))}
          {item.subs.length > 0 && <div className="lbl dim fork-h">{t('se.subs')} · {item.subs.length}</div>}
          {item.subs.map(f => row(f, '↳'))}
        </div>
      )}
      <Detail s={shown} inherited={inherited} runs={shown === item.session ? item.subs : []} />
    </div>
  )
}

function Detail({ s, inherited = [], runs = [] }: { s: Session; inherited?: Task[]; runs?: RunInfo[] }) {
  const tip = useTip()
  const tasks = s.tasks.filter(x => x.start != null)
  const work = taskWork(s, runs).tasks
  // a bar is as long as the task worked (with its agents), not its first→last log line: a long pause inside a task
  // (or an old timestamp) must not stretch it
  // One track shows wall-clock work: an agent still working when the next task starts runs in parallel with it, so a
  // bar stops at the next task (the tooltip keeps the full time).
  const bars: (Task & { start: number; end: number; inh: boolean; work?: TaskWork })[] = [
    ...inherited.map(x => ({ ...x, start: x.start as number, end: (x.start as number) + x.activeSec, inh: true })),
    ...work.map(w => ({ ...w.task, start: w.task.start as number, end: (w.task.start as number) + w.activeSec, inh: false, work: w })),
  ].sort((a, b) => a.start - b.start)
  bars.forEach((b, i) => { if (bars[i + 1] && b.end > bars[i + 1].start) b.end = Math.max(b.start, bars[i + 1].start) })
  const segs = layoutTasks(bars)
  const breaks = segs.filter(g => g.kind === 'gap').length
  const parts = s.analysis?.context.parts.filter(p => p.tokens > 0) ?? []
  const pmax = Math.max(...parts.map(p => p.tokens), 1)
  const ptot = parts.reduce((a, p) => a + p.tokens, 0)
  const models = Object.entries(s.modelCosts).filter(([m, c]) => m !== '<synthetic>' || (c.usd ?? 0) > 0).sort((a, b) => (b[1].usd ?? 0) - (a[1].usd ?? 0))
  return (
    <div className="stack">
      <div className="row wrap" style={{ gap: 6 }}>
        <span className="pill">{t('tool.' + s.tool)}</span>
        {s.source === 'history' && <span className="pill warn">{t('se.history')}</span>}
        {s.forkTasks > 0 && <span className="pill">{s.forkTasks} {t('se.fork')}</span>}
        {s.efforts.length > 0 && <span className="pill">effort: {s.efforts.join(', ')}</span>}
        <span className="pill">{int(s.requests)} {tl('calls')}</span>
        {s.messages > 0 && <span className="pill">{t('se.nTasks', { n: int(s.messages) })}</span>}
        <span className="pill"><i className="pdot" style={{ background: projectColor(s.project) }} /> {s.project || '—'}</span>
        <span className="pill">{dateTime(Date.parse(s.start))} → {dateTime(Date.parse(s.end))}</span>
        {s.providerCostUSD != null && <span className="pill">{t('se.provider')}: {usd(s.providerCostUSD)}</span>}
        <span className="pill accent">{t('apiEq')}: {usd(s.costUSD)}</span>
      </div>
      {tasks.length + inherited.length > 0 && (
        <div>
          <div className="lbl dim" style={{ marginBottom: 6 }}>{t('se.tasks')} · {tasks.length}
            {inherited.length > 0 && <span className="note"> · {t('se.inherited', { n: inherited.length })}</span>}
            {breaks > 0 && <span className="note"> · {t('se.breaks', { n: breaks })}</span>}</div>
          <div className="tl" onMouseLeave={tip.hide}>
            {segs.map((g, i) => g.kind === 'gap' ? (
              <b key={i} className="tl-gap" style={{ left: `${g.left}%`, width: `${g.width}%` }}
                onMouseMove={e => tip.show(e, (
                  <div><b>{t('se.idle')} · {elapsed(g.to - g.from)}</b>
                    <div className="dim">{dateTime(g.from * 1000)} → {dateTime(g.to * 1000)}</div></div>
                ))} />
            ) : g.task.inh ? (
              <i key={i} className="inh" style={{ left: `${g.left}%`, width: `${Math.max(0.3, g.width)}%` }}
                onMouseMove={e => tip.show(e, (
                  <div><b>{dateTime(g.task.start * 1000)}</b> · {t('se.fromOriginal')}
                    <div>{g.task.prompt.slice(0, 120)}</div></div>
                ))} />
            ) : (
              <i key={i} className={(g.task.estimated ? 'est' : '') + (g.task.work?.agents.length ? ' ag' : '')}
                style={{ left: `${g.left}%`, width: `${Math.max(0.3, g.width)}%` }}
                onMouseMove={e => tip.show(e, <TaskTip w={g.task.work!} />)} />
            ))}
          </div>
        </div>
      )}
      <div className="grid2">
        <div>
          <div className="lbl dim" style={{ marginBottom: 6 }}>{t('se.models')}</div>
          {models.length === 0 && <span className="note">{s.models.map(modelLabel).join(', ') || '—'}</span>}
          {models.map(([m, c]) => (
            <div className="li" key={m}>
              <i className={'mdot ' + familyOf(m).cls} />
              <div className="lx"><b>{modelLabel(m)}</b><span>{int(c.requests)} {tl('calls')} · {compact(c.input + c.output + c.cacheRead + c.cacheWrite)} tok</span></div>
              <span className="val">{usd(c.usd)}</span>
            </div>
          ))}
        </div>
        <div>
          <div className="lbl dim" style={{ marginBottom: 6 }}>{t('se.context')} {ptot > 0 && <span className="mono">~{compact(ptot)}</span>}</div>
          {parts.length === 0 && <span className="note">—</span>}
          {parts.map(p => (
            <div className="ctx-row" key={p.id}>
              <span>{has('cx.' + p.id) ? t('cx.' + p.id) : p.label}</span>
              <div className="track"><i style={{ width: `${(p.tokens / pmax) * 100}%` }} /></div>
              <span className="mono" style={{ textAlign: 'right' }}>{compact(p.tokens)}</span>
              <span className="dim mono" style={{ textAlign: 'right' }}>{p.count}×</span>
            </div>
          ))}
          {parts.length > 0 && <p className="note" style={{ marginTop: 6 }}>{t('se.context.note')}</p>}
          {s.analysis && s.analysis.waste.length > 0 && (
            <div style={{ marginTop: 10 }}>
              {s.analysis.waste.map(w => (
                <div className="li" key={w.id}>
                  <span className={'pill ' + (w.level === 'yuksek' ? 'bad' : 'warn')}>{t('op.level.' + w.level)}</span>
                  <div className="lx"><b>{wasteTitle(w.id, w.title)}</b><span>~{compact(w.tokens)} tok</span></div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
