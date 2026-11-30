import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import './style.css'

async function openDesktopSession() {
  const fragment = window.location.hash.match(/^#desktop-session=([A-Za-z0-9_-]{43})$/)
  if (window.location.hostname !== '127.0.0.1' || !fragment) return
  const token = fragment[1]
  window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search)
  const signal = AbortSignal.timeout(6500)
  const session = await fetch('/api/session', { signal })
  if (session.status === 401) {
    await fetch('/api/desktop/session', {
      method: 'POST', signal, headers: { 'X-Workspace-Request': 'web', 'X-Desktop-Launch': token },
    })
  }
}

const render = () => createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)
void openDesktopSession().then(render, render)
