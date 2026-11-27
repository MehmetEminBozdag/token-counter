import { useEffect, useState } from 'react'
import type { LiveSession } from './types'

/** Both windows use the same initial scan and subsequent live events. */
export function useLiveSessions() {
  const [sessions, setSessions] = useState<LiveSession[] | null>(() =>
    (window as Window & { __TC_LIVE__?: LiveSession[] }).__TC_LIVE__ ?? null,
  )

  useEffect(() => {
    if (!(window as Window & { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__) return
    let disposed = false
    let receivedEvent = false
    let unlisten: (() => void) | undefined

    async function subscribe() {
      const [{ invoke }, { listen }] = await Promise.all([
        import('@tauri-apps/api/core'),
        import('@tauri-apps/api/event'),
      ])
      if (disposed) return
      unlisten = await listen<LiveSession[]>('tc:live', ({ payload }) => {
        if (disposed) return
        receivedEvent = true
        setSessions(payload)
      })
      if (disposed) {
        unlisten()
        return
      }
      const initial = await invoke<LiveSession[]>('live_sessions').catch(() => [])
      if (!disposed && !receivedEvent) setSessions(initial)
    }

    void subscribe().catch(() => { /* Keep the last known state if IPC is unavailable. */ })
    return () => {
      disposed = true
      unlisten?.()
    }
  }, [])

  return sessions
}
