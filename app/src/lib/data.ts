import { useCallback, useEffect, useRef, useState } from 'react'
import type { Snapshot } from './types'

export interface CoreError { kind: string; message: string }

type Invoke = (cmd: string, args?: Record<string, unknown>) => Promise<unknown>

/** Tauri IPC when running inside the app; a test/demo hook (`window.__TC_SNAPSHOT__`) otherwise. */
async function getInvoke(): Promise<Invoke | null> {
  const w = window as unknown as { __TAURI_INTERNALS__?: unknown }
  if (!w.__TAURI_INTERNALS__) return null
  const { invoke } = await import('@tauri-apps/api/core')
  return invoke as Invoke
}

export async function loadSnapshot(force = false): Promise<Snapshot> {
  const demo = (window as unknown as { __TC_SNAPSHOT__?: Snapshot }).__TC_SNAPSHOT__
  const invoke = await getInvoke()
  if (!invoke) {
    if (demo) return demo
    throw { kind: 'notauri', message: 'not running inside Token Counter' } satisfies CoreError
  }
  const raw = await invoke('snapshot', { force })
  const snap = JSON.parse(String(raw)) as Snapshot
  if (!snap || !Array.isArray(snap.sessions) || !String(snap.schema).startsWith('token-counter/snapshot@')) {
    throw { kind: 'bad_output', message: 'unexpected core output' } satisfies CoreError
  }
  return snap
}

const AUTO_MS = 2 * 60_000

/** Loads once, refreshes on demand, when the window regains focus (≥ 60 s later) and every 2 min while visible. */
export function useSnapshot() {
  const [snap, setSnap] = useState<Snapshot | null>(null)
  const [error, setError] = useState<CoreError | null>(null)
  const [busy, setBusy] = useState(false)
  const [loadedAt, setLoadedAt] = useState(0)
  const inflight = useRef<Promise<void> | null>(null)
  const last = useRef(0)

  const refresh = useCallback((force = false) => {
    if (inflight.current) return inflight.current
    setBusy(true)
    const p = loadSnapshot(force)
      .then(s => { setSnap(s); setError(null); last.current = Date.now(); setLoadedAt(last.current) })
      .catch((e: unknown) => {
        const ce = e && typeof e === 'object' && 'kind' in e ? (e as CoreError) : { kind: 'core', message: String(e) }
        setError(ce)
      })
      .finally(() => { inflight.current = null; setBusy(false) })
    inflight.current = p
    return p
  }, [])

  useEffect(() => {
    void refresh(false)
    const onFocus = () => { if (Date.now() - last.current > 60_000) void refresh(false) }
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void refresh(false) }, AUTO_MS)
    window.addEventListener('focus', onFocus)
    return () => { window.clearInterval(timer); window.removeEventListener('focus', onFocus) }
  }, [refresh])

  return { snap, error, busy, loadedAt, refresh }
}
