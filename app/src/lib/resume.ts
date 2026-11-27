// Auto-resume after the usage limit: settings and per-conversation answers live in the Rust shell (it resumes while
// the windows are closed); the renderer only reads and sets them.
import { useEffect, useState } from 'react'

export type ResumeMode = 'ask' | 'low' | 'always'
export interface ResumeSettings { mode: ResumeMode; threshold: number; approvals: Record<string, boolean> }

const DEFAULTS: ResumeSettings = { mode: 'ask', threshold: 80, approvals: {} }

async function invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> {
  if (!(window as Window & { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__) {
    // headless UI tests: settings from the test page, writes are no-ops
    const w = window as Window & { __TC_RESUME__?: ResumeSettings }
    return (cmd === 'resume_settings' ? (w.__TC_RESUME__ ?? DEFAULTS) : true) as T
  }
  const { invoke } = await import('@tauri-apps/api/core')
  return invoke<T>(cmd, args).catch(() => null)
}

/** `reload`: read again when it changes (the popover re-reads each time it opens; Settings may have changed it). */
export function useResumeSettings(reload = 0): [ResumeSettings, (mode: ResumeMode, threshold: number) => void] {
  const [s, setS] = useState<ResumeSettings>(DEFAULTS)
  useEffect(() => { void invoke<ResumeSettings>('resume_settings').then(v => { if (v) setS(v) }) }, [reload])
  const save = (mode: ResumeMode, threshold: number) => {
    setS(x => ({ ...x, mode, threshold }))
    void invoke('set_resume_settings', { mode, threshold })
  }
  return [s, save]
}

/** true = resume when the limit resets, false = don't, null = forget the answer */
export function setApproval(tool: string, id: string, approve: boolean | null) {
  return invoke<boolean>('set_resume_approval', { tool, id, approve })
}

export function resumeNow(tool: string, id: string) {
  return invoke<boolean>('resume_now', { tool, id })
}
