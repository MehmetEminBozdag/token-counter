import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { Tray } from './tray/Tray'
import './styles.css'

try {
  const theme = localStorage.getItem('tc.theme')
  if (theme === 'light' || theme === 'dark') document.documentElement.dataset.theme = theme
} catch { /* storage unavailable */ }

/** The menu-bar popover is a second window of the same bundle (label "tray"); `#tray` serves it in tests. */
function windowLabel(): string {
  if (location.hash === '#tray') return 'tray'
  const w = window as unknown as { __TAURI_INTERNALS__?: { metadata?: { currentWindow?: { label?: string } } } }
  return w.__TAURI_INTERNALS__?.metadata?.currentWindow?.label ?? 'main'
}

const tray = windowLabel() === 'tray'
document.documentElement.dataset.window = tray ? 'tray' : 'main'
createRoot(document.getElementById('root')!).render(<StrictMode>{tray ? <Tray /> : <App />}</StrictMode>)
