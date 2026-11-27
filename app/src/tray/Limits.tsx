// Menu-bar cards for the usage limit: conversations stopped on it (resume when it resets?) and, in "low" mode, the
// running ones while the 5-hour window runs low (resume them if they get stopped?).
import { useState } from 'react'
import { dateTime } from '../lib/format'
import { t } from '../lib/i18n'
import { resumeNow, setApproval, type ResumeSettings } from '../lib/resume'
import type { Limit, LiveSession } from '../lib/types'

// a weekly limit resets days later: the time alone read as "today" (06:00 for a reset 4 days away)
const hm = (ms: number) => new Date(ms).toDateString() === new Date().toDateString()
  ? new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : dateTime(ms)

/** One stopped conversation: when the limit resets, what will happen, and the buttons that change it. */
function Stopped({ s, local, setLocal }: { s: LiveSession; local: Record<string, boolean | null>; setLocal: (k: string, v: boolean | null) => void }) {
  const r = s.resume
  const key = s.tool + ':' + s.id
  const approved = key in local ? local[key] : r?.approved ?? null
  const mode = r?.mode ?? 'ask'
  const will = mode === 'always' || approved === true
  const reset = s.limit?.resetsMs ?? null
  const passed = reset != null && reset <= Date.now()
  const status = r?.status ?? 'waiting'
  const answer = (v: boolean | null) => { setLocal(key, v); void setApproval(s.tool, s.id, v) }
  let line: string
  if (status === 'running') line = t('rs.running')
  else if (status === 'done') line = t('rs.done')
  else if (status === 'skipped') line = t('rs.skipped')
  else if (status === 'auth') line = t('rs.auth', { tool: t('tool.' + s.tool) })
  else if (status === 'retry') line = t('rs.retry', { at: r?.dueMs ? hm(r.dueMs) : '?' })
  else if (status === 'failed') line = t('rs.failed') + (r?.detail ? ': ' + r.detail : '')
  else if (will) line = t(passed ? 'rs.soon' : 'rs.will', { at: r?.dueMs ? hm(r.dueMs) : reset ? hm(reset) : '?' })
  else if (approved === false) line = t('rs.wont')
  else line = t('rs.ask')
  const busy = status === 'running'
  return (
    <div className="lim-row">
      <div className="lim-t"><i className={'mdot t-' + s.tool} /><b>{s.title || t('se.untitled')}</b></div>
      <div className="lim-m">{t('rs.stopped')} {s.limit ? hm(s.limit.atMs) : ''} · {reset ? t(passed ? 'rs.wasReset' : 'rs.resets', { at: hm(reset) }) : t('rs.resetUnknown')}</div>
      <div className="lim-s">{line}</div>
      {!busy && status !== 'done' && (
        <div className="lim-b">
          {mode !== 'always' && approved !== true && <button className="lim-yes" onClick={() => answer(true)}>{t('rs.yes')}</button>}
          {mode !== 'always' && approved !== false && <button onClick={() => answer(false)}>{approved === true ? t('rs.cancel') : t('rs.no')}</button>}
          {(passed || reset == null) && <button onClick={() => void resumeNow(s.tool, s.id)}>{t('rs.now')}</button>}
        </div>
      )}
    </div>
  )
}

/** "low" mode: the 5-hour window of a tool is at least `threshold` % full and conversations of it are running. */
function LowPrompt({ limits, list, settings, local, setLocal }: { limits: Limit[]; list: LiveSession[]; settings: ResumeSettings
  local: Record<string, boolean | null>; setLocal: (k: string, v: boolean | null) => void }) {
  const cards = limits.flatMap(l => {
    const w = l.windows.find(x => x.id === '5h')
    if (!w || w.usedPercent == null || w.usedPercent < settings.threshold || w.usedPercent >= 100) return []
    if (w.resetsAt && w.resetsAt * 1000 < Date.now()) return []
    const running = list.filter(s => s.tool === l.tool && s.state === 'running' && !s.limit
      && !((s.tool + ':' + s.id) in local) && settings.approvals[s.tool + ':' + s.id] === undefined)
    return running.length ? [{ l, w, running }] : []
  })
  return <>{cards.map(({ l, w, running }) => {
    const all = (v: boolean) => { for (const s of running) { setLocal(s.tool + ':' + s.id, v); void setApproval(s.tool, s.id, v) } }
    return (
      <div className="lim-row low" key={l.tool}>
        <div className="lim-t"><i className={'mdot t-' + l.tool} /><b>{t('rs.lowTitle', { tool: t('tool.' + l.tool), p: Math.round(w.usedPercent ?? 0) })}</b>
          {l.estimated && <span className="dim"> · {t('pl.estimated')}</span>}</div>
        <div className="lim-s">{t('rs.lowAsk', { n: running.length })}</div>
        <div className="lim-m">{running.slice(0, 3).map(s => s.title || t('se.untitled')).join(' · ')}</div>
        <div className="lim-b">
          <button className="lim-yes" onClick={() => all(true)}>{t('rs.yes')}</button>
          <button onClick={() => all(false)}>{t('rs.no')}</button>
        </div>
      </div>
    )
  })}</>
}

export function LimitCards({ list, limits, settings }: { list: LiveSession[]; limits: Limit[]; settings: ResumeSettings }) {
  // answers show at once; the shell's own state follows within a scan (3 s)
  const [local, setLocalMap] = useState<Record<string, boolean | null>>({})
  const setLocal = (k: string, v: boolean | null) => setLocalMap(m => ({ ...m, [k]: v }))
  const stopped = list.filter(s => s.limit)
  const low = settings.mode === 'low'
  if (!stopped.length && !low) return null
  return (
    <div className="lim">
      {stopped.length > 0 && <div className="lim-h">{t('rs.title', { n: stopped.length })}</div>}
      {stopped.map(s => <Stopped key={s.tool + s.id} s={s} local={local} setLocal={setLocal} />)}
      {low && <LowPrompt limits={limits} list={list} settings={settings} local={local} setLocal={setLocal} />}
    </div>
  )
}
