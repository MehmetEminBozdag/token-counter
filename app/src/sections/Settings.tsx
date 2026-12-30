import { useState } from 'react'
import { useApp } from '../App'
import { Panel, Seg } from '../components/ui'
import { getLang, t, type Lang } from '../lib/i18n'
import { dateTime } from '../lib/format'
import { useResumeSettings, type ResumeMode } from '../lib/resume'
import type { BackupInfo } from '../lib/types'

/** "3 backups · 12.4 MB · last 30.12 14:05", and the turning points when records seem to have gone missing. */
function Backups({ b }: { b: BackupInfo }) {
  const mb = b.bytes / 1e6
  return <div>
    <span>{b.count ? t('st.bk.line', { n: b.count, size: mb < 0.1 ? '< 0.1 MB' : mb.toFixed(1) + ' MB', at: b.latestAt ? dateTime(Date.parse(b.latestAt)) : '—' }) : t('st.bk.none')}</span>
    {b.restored && <p className="note" style={{ margin: '4px 0 0' }}><span className="pill warn">{t('st.bk.restored')}</span></p>}
    {b.turningPoints.map(p => <p className="note" key={p.name} style={{ margin: '4px 0 0' }}>
      <span className="pill warn">{t('st.bk.turning', { n: p.missing, at: dateTime(Date.parse(p.at)) })}</span></p>)}
  </div>
}

type Theme = 'system' | 'light' | 'dark'

export function Settings() {
  const { snap, refresh, busy, setLangAndRender, includeCompressed, setIncludeCompressed } = useApp()
  const [theme, setTheme] = useState<Theme>(() => {
    try { const v = localStorage.getItem('tc.theme'); return v === 'light' || v === 'dark' ? v : 'system' } catch { return 'system' }
  })
  const [resume, saveResume, flip] = useResumeSettings()
  const applyTheme = (v: Theme) => {
    setTheme(v)
    try { if (v === 'system') localStorage.removeItem('tc.theme'); else localStorage.setItem('tc.theme', v) } catch { /* ignore */ }
    if (v === 'system') delete document.documentElement.dataset.theme
    else document.documentElement.dataset.theme = v
  }
  return (
    <div className="body">
      <Panel title={t('nav.settings')}>
        <div className="set-grid">
          <span className="k">{t('st.language')}</span>
          <Seg<Lang> value={getLang()} onChange={setLangAndRender} options={[{ id: 'tr', label: 'Türkçe' }, { id: 'en', label: 'English' }]} />
          <span className="k">{t('st.theme')}</span>
          <Seg<Theme> value={theme} onChange={applyTheme} options={[
            { id: 'system', label: t('st.theme.system') }, { id: 'light', label: t('st.theme.light') }, { id: 'dark', label: t('st.theme.dark') },
          ]} />
        </div>
      </Panel>
      <Panel title={t('st.resume')}>
        <div className="set-grid">
          <span className="k">{t('st.resume')}</span>
          <Seg<ResumeMode> value={resume.mode} onChange={m => saveResume(m, resume.threshold)} options={[
            { id: 'ask', label: t('st.resume.ask') }, { id: 'low', label: t('st.resume.low') }, { id: 'always', label: t('st.resume.always') },
          ]} />
          {resume.mode === 'low' && <>
            <span className="k">{t('st.resume.threshold')}</span>
            <Seg<string> value={String(resume.threshold)} onChange={v => saveResume('low', Number(v))}
              options={['70', '80', '90'].map(v => ({ id: v, label: '%' + v }))} />
          </>}
        </div>
        <p className="note" style={{ marginTop: 8 }}>{t('st.resume.' + resume.mode + 'Note')}</p>
        <p className="note">{t('st.resume.safety')}</p>
      </Panel>
      <Panel title={t('st.notify')}>
        <div className="set-grid">
          {(['waiting', 'done'] as const).map(k => [
            <span className="k" key={k}>{t('st.notify.' + k)}</span>,
            <Seg<'on' | 'off'> key={k + 's'} label={t('st.notify.' + k)} value={(k === 'waiting' ? resume.notifyWaiting : resume.notifyDone) ? 'on' : 'off'}
              onChange={v => flip(k, v === 'on')} options={[{ id: 'on', label: t('st.on') }, { id: 'off', label: t('st.off') }]} />,
          ])}
        </div>
        <p className="note" style={{ marginTop: 8 }}>{t('st.notify.note')}</p>
      </Panel>
      {!/Windows/.test(navigator.userAgent) && <Panel title={t('st.reopen')}>
        <div className="set-grid">
          <span className="k">{t('st.reopen.k')}</span>
          <Seg<'on' | 'off'> label={t('st.reopen.k')} value={resume.reopenClaude ? 'on' : 'off'} onChange={v => flip('reopen', v === 'on')}
            options={[{ id: 'on', label: t('st.on') }, { id: 'off', label: t('st.off') }]} />
        </div>
        <p className="note" style={{ marginTop: 8 }}>{t('st.reopen.note')}</p>
      </Panel>}
      <Panel title={t('st.data')}>
        <div className="set-grid">
          <span className="k">{t('st.config')}</span><code>{snap.config.configPath}</code>
          <span className="k">{t('st.projectsRoot')}</span><code>{snap.config.projectsRoot}</code>
          <span className="k">{t('st.pricing')}</span><code>{snap.pricing.method} · {snap.pricing.verifiedAt}</code>
          <span className="k">Core</span><code>{snap.schema} · v{snap.version}{snap.warmCache ? ' · cache' : ''}</code>
          {snap.backups && <>
            <span className="k">{t('st.bk.ledger')}</span><Backups b={snap.backups.ledger} />
            <span className="k">{t('st.bk.archive')}</span><Backups b={snap.backups.archive} />
            <span className="k" /><p className="note" style={{ margin: 0 }}>{t('st.bk.note')}</p>
          </>}
          <span className="k" />
          <div><button className="btn" disabled={busy} onClick={() => void refresh(true)}>{t('st.forceRefresh')}</button></div>
        </div>
      </Panel>
      <Panel title={t('st.method')}>
        <p className="note">{t('st.method.text')}</p>
        <div className="set-grid" style={{ marginTop: 10 }}>
          <span className="k">{t('st.zst')}</span>
          <Seg<'on' | 'off'> value={includeCompressed ? 'on' : 'off'} onChange={v => setIncludeCompressed(v === 'on')}
            options={[{ id: 'on', label: getLang() === 'tr' ? 'Say' : 'Count' }, { id: 'off', label: getLang() === 'tr' ? 'CodeBurn gibi' : 'Like CodeBurn' }]} />
          <span className="k" /><p className="note" style={{ margin: 0 }}>{t('st.zst.note')}</p>
          {snap.usage.zstUnreadable > 0 && <><span className="k" /><span className="pill warn">{t('st.zst.unreadable', { n: snap.usage.zstUnreadable })}</span></>}
          {snap.usage.unpricedModels.length > 0 && <><span className="k">{t('st.unpriced')}</span><code>{snap.usage.unpricedModels.join(', ')}</code></>}
          {snap.usage.imported && <><span className="k">{t('st.imported')}</span>
            <p className="note" style={{ margin: 0 }}>{t('st.imported.text', { source: snap.usage.imported.source, date: snap.usage.imported.importedAt.slice(0, 10) })}</p></>}
          <span className="k">Core</span><code>{snap.usage.method}</code>
        </div>
      </Panel>
      <Panel title={t('st.privacy')}><p className="note">{t('st.privacy.text')}</p></Panel>
      <Panel title={t('st.about')}>
        <p className="note">Token Counter v{snap.version} · MIT</p>
        <p className="note">{t('st.credit')}</p>
      </Panel>
    </div>
  )
}
