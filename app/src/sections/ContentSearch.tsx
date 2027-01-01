import { invoke } from '@tauri-apps/api/core'
import { useEffect, useState } from 'react'
import { useApp } from '../App'
import { Panel } from '../components/ui'
import { dateTime } from '../lib/format'
import { t } from '../lib/i18n'

export interface ChatHit { tool: 'claude' | 'codex' | 'antigravity'; id: string; folder: string; count: number; last: string
  snippets: { role: 'user' | 'assistant'; at: string; text: string }[] }
export interface ChatFound { hits: ChatHit[]; total: number; skipped: number }

const FOLD: Record<string, string> = { İ: 'i', ı: 'i', I: 'i', î: 'i', Î: 'i', ç: 'c', Ç: 'c', ğ: 'g', Ğ: 'g', ö: 'o', Ö: 'o',
  ş: 's', Ş: 's', ü: 'u', Ü: 'u', û: 'u', Û: 'u', â: 'a', Â: 'a' }
/** Same folding as the Rust search: one character in, one out, so positions match the original text. */
const fold = (s: string) => Array.from(s, c => FOLD[c] ?? Array.from(c.toLowerCase())[0]).join('')

function Marked({ text, words }: { text: string; words: string[] }) {
  const chars = Array.from(text)
  const folded = Array.from(fold(text))
  const on = new Array<boolean>(chars.length).fill(false)
  for (const w of words) {
    const n = Array.from(w)
    for (let i = 0; i + n.length <= folded.length; i++)
      if (n.every((c, k) => folded[i + k] === c)) on.fill(true, i, i + n.length)
  }
  const parts: { s: string; hit: boolean }[] = []
  chars.forEach((c, i) => {
    const last = parts[parts.length - 1]
    if (last && last.hit === on[i]) last.s += c
    else parts.push({ s: c, hit: on[i] })
  })
  return <>{parts.map((p, i) => (p.hit ? <mark key={i}>{p.s}</mark> : p.s))}</>
}

/** Where was this talked about: conversations of every tool, project and period that contain all the words. */
export function ContentSearch({ query, onClose }: { query: string; onClose: () => void }) {
  const { sessions, go } = useApp()
  const [found, setFound] = useState<ChatFound | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true
    setFound(null); setError('')
    invoke<ChatFound>('search_chats', { query })
      .then(f => { if (live) setFound(f) })
      .catch(e => { if (live) setError(String((e as { message?: string })?.message ?? e)) })
    return () => { live = false }
  }, [query])
  const words = query.split(/\s+/).filter(Boolean).map(fold)
  return (
    <Panel title={t('se.found', { q: query })} right={<span className="row">
      {found && <span>{t('se.foundN', { n: found.total })}{found.total > found.hits.length && ` · ${t('se.foundCut', { n: found.hits.length })}`}
        {found.skipped > 0 && ` · ${t('se.skipped', { n: found.skipped })}`}</span>}
      <button className="link" onClick={onClose}>{t('se.close')}</button></span>}>
      <div className="found">
        {error && <div className="empty">{error}</div>}
        {!found && !error && <div className="empty">{t('se.searching')}</div>}
        {found && found.hits.length === 0 && <div className="empty">{t('se.nothing')}</div>}
        {found?.hits.map(h => {
          const s = sessions.get(h.id)
          return (
            <div className="hit" key={h.tool + h.id}>
              <div className="row">
                <i className={'mdot t-' + h.tool} />
                <b className="hit-title">{s?.title || t('se.untitled')}</b>
                <span className="dim">{t('tool.' + h.tool)} · {s?.project || h.folder || '—'}{h.last && ` · ${dateTime(Date.parse(h.last))}`} · {t('se.matches', { n: h.count })}</span>
                <span className="sp" />
                {s && <button className="btn" onClick={() => { onClose(); go('sessions', h.id) }}>{t('se.show')}</button>}
                <button className="btn" onClick={e => {
                  const b = e.currentTarget
                  void invoke<boolean>('open_session', { tool: h.tool, id: h.id }).then(ok => { if (!ok) b.textContent = t('se.cantOpen') })
                }}>{t('se.openApp')}</button>
              </div>
              {h.snippets.map((x, i) => (
                <div className="snip" key={i}><span className="who">{t(x.role === 'user' ? 'se.you' : 'se.ai')}</span><span><Marked text={x.text} words={words} /></span></div>
              ))}
            </div>
          )
        })}
      </div>
    </Panel>
  )
}
